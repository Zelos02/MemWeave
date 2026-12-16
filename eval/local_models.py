"""Local BGE dense retrieval and cross-encoder scoring for the offline evaluator."""

import hashlib
import json
import sqlite3
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

import numpy as np

from eval.local_corpus import digest


def fingerprint(path: Path):
    files = {p.name: digest(p) for p in sorted(path.iterdir())
             if p.is_file() and p.suffix in {".json", ".model", ".safetensors", ".txt", ".bin"}}
    if not files:
        raise ValueError(f"Missing local weights: {path}")
    return files


class LocalModels:
    """A cache miss runs one of two local models. Neither adapter has a network fallback."""

    def __init__(self, encoder, reranker, *, cache, device, batch_size, max_length):
        import torch
        from transformers import AutoModel, AutoModelForSequenceClassification, AutoTokenizer

        self.torch = torch
        self.batch_size = batch_size
        self.device = device
        self.max_length = max_length
        if device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA unavailable. Select --device cpu to run on CPU.")
        dtype = torch.float16 if device == "cuda" else torch.float32
        self.protocol = {
            "encoder": fingerprint(encoder), "reranker": fingerprint(reranker),
            "torch": torch.__version__, "transformers": version("transformers"),
            "device": torch.cuda.get_device_name() if device == "cuda" else "cpu",
            "dtype": str(dtype), "max_length": max_length, "batch_size": batch_size,
            "implementation": digest(Path(__file__)), "pooling": "normalized CLS", "score": "sigmoid",
        }
        options = dict(local_files_only=True, trust_remote_code=False)
        self.tokenizers = [AutoTokenizer.from_pretrained(p, **options) for p in (encoder, reranker)]
        self.models = [
            cls.from_pretrained(p, dtype=dtype, **options).to(device).eval()
            for cls, p in ((AutoModel, encoder), (AutoModelForSequenceClassification, reranker))
        ]
        if self.models[1].config.num_labels != 1:
            raise ValueError("Expected a single-logit cross encoder")
        self.namespace = hashlib.sha256(json.dumps(self.protocol, sort_keys=True).encode()).digest()
        self.db = sqlite3.connect(cache)
        self.db.execute("CREATE TABLE IF NOT EXISTS results (key BLOB PRIMARY KEY, value BLOB NOT NULL)")
        self.stats = Counter()
        self.failed = False

    def close(self):
        self.db.close()

    def _infer(self, rows, pair):
        torch = self.torch
        tok, model = self.tokenizers[pair], self.models[pair]
        ordered = sorted(range(len(rows)), key=lambda i: len(rows[i][-1]))
        values = [None] * len(rows)
        with torch.inference_mode():
            for start in range(0, len(rows), self.batch_size):
                ids = ordered[start:start + self.batch_size]
                columns = [list(c) for c in zip(*(rows[i] for i in ids), strict=True)]
                inputs = tok(*columns, padding=True, truncation=True, max_length=self.max_length,
                             return_tensors="pt").to(self.device)
                output = model(**inputs)
                if pair:
                    batch = output.logits.float().sigmoid()
                else:
                    batch = torch.nn.functional.normalize(output.last_hidden_state[:, 0].float(), dim=-1)
                batch = batch.cpu().numpy()
                if not np.isfinite(batch).all():
                    raise ValueError("Non-finite local prediction")
                for index, value in zip(ids, batch, strict=True):
                    values[index] = value.tobytes()
        return values

    def _predict(self, rows, pair):
        kind = "rerank" if pair else "embed"
        keys = [hashlib.sha256(self.namespace + json.dumps(row, ensure_ascii=False).encode()).digest()
                for row in rows]
        found, missing = {}, {}
        for key, row in zip(keys, rows, strict=True):
            saved = self.db.execute("SELECT value FROM results WHERE key=?", (key,)).fetchone()
            if saved:
                found[key] = saved[0]
            else:
                missing[key] = row
        if missing:
            start = perf_counter()
            outputs = self._infer(list(missing.values()), pair)
            self.stats[kind + "_seconds"] += perf_counter() - start
            self.stats[kind + "_inferred"] += len(missing)
            additions = dict(zip(missing, outputs, strict=True))
            with self.db:
                self.db.executemany("INSERT INTO results VALUES (?, ?)", additions.items())
            found.update(additions)
        self.stats[kind + "_requested"] += len(rows)
        if self.device == "cuda":
            self.stats["peak_allocated_bytes"] = self.torch.cuda.max_memory_allocated()
            self.stats["peak_reserved_bytes"] = self.torch.cuda.max_memory_reserved()
        return [np.frombuffer(found[k], dtype=np.float32) for k in keys]

    async def embed(self, texts):
        try:
            return [v.tolist() for v in self._predict([(text,) for text in texts], False)]
        except Exception:
            self.failed = True
            raise

    async def rerank(self, query, documents):
        try:
            return [v.item() for v in self._predict([(query, text) for text in documents], True)]
        except Exception:
            self.failed = True
            raise
