"""Local-only CPU inference. No Hub client, model download or remote code."""
import asyncio
import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from threading import RLock

DEFAULT_MODEL = "intfloat/multilingual-e5-small"
BGE_MODEL = "BAAI/bge-m3"
# Standalone Xenova export of BAAI/bge-m3. No model-specific Python code.
BGE_REVISION = "4de13258303883538bd53b696b452bf8099f0858"
BGE_WEIGHTS = "model_int8.onnx"
BGE_SHA256 = {
    BGE_WEIGHTS: "a206e10e995aa2a833924bcd725ba5dd6c3425cd34bac3cf2b5677cd2a1c51d6",
    "tokenizer.json": "6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790",
}
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
WEIGHTS = "model_qint8_avx512_vnni.onnx"
SHA256 = {
    WEIGHTS: "dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88",
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
}
_INSTALL = "Install memweave-ai[local-embed] to enable local hybrid search."
_lock = RLock()


def _libraries():
    try:
        import numpy as np
        import onnxruntime as ort
        import tokenizers
        import sqlite_vec  # noqa: F401
    except (ImportError, OSError) as exc:
        raise RuntimeError(_INSTALL) from exc
    return np, ort, tokenizers


@lru_cache(maxsize=2)
def _load_runtime(weights, tokenizer, fingerprint, threads):
    np, ort, tokenizers = _libraries()
    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = ort.InferenceSession(str(weights), sess_options=options, providers=["CPUExecutionProvider"])
    session.disable_fallback()
    if session.get_providers() != ["CPUExecutionProvider"]:
        raise RuntimeError("CPUExecutionProvider is required")
    tok = tokenizers.Tokenizer.from_file(str(tokenizer))
    tok.enable_truncation(max_length=512)
    return session, tok


class LocalONNXEmbedding:
    def __init__(self, model=DEFAULT_MODEL, cache_dir=None, *, offline=True, threads=2):
        _libraries()
        if not re.fullmatch(r"[\w-][\w.-]*(?:/[\w-][\w.-]*)?", model):
            raise ValueError("Use a local model ID, not a path or URL")
        if not 1 <= threads <= 8:
            raise ValueError("MEMWEAVE_LOCAL_EMBED_THREADS must be between 1 and 8")
        self.threads = threads
        self.model = model
        # Both settings are cache-only. Provisioning is a separate explicit operation.
        self.offline = True
        root = Path(cache_dir or "~/.cache/memweave").expanduser().resolve()
        folder = (root / model).resolve()
        if not folder.is_relative_to(root):
            raise ValueError("Model is outside the cache")
        standard = model == DEFAULT_MODEL
        self.bge = model == BGE_MODEL
        expected = BGE_SHA256 if self.bge else SHA256 if standard else {}
        self.weights = folder / (BGE_WEIGHTS if self.bge else WEIGHTS if standard else "model.onnx")
        self.tokenizer = folder / "tokenizer.json"
        spec = {"model": model, "pool": "mask-mean+l2", "prefix": "e5" if "e5" in model.lower() else "none"}
        if self.bge:
            spec["pool"] = "cls+l2"
        for p in (self.weights, self.tokenizer):
            if not p.is_file() or not p.resolve().is_relative_to(folder):
                raise FileNotFoundError(f"Missing offline cache file {p}. Prepare the model first. No download attempted.")
            with p.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            if expected and digest != expected[p.name]:
                raise ValueError(f"Corrupt offline cache: SHA-256 mismatch for {p.name}")
            spec[p.name] = digest
        self.e5 = spec["prefix"] == "e5"
        self.fingerprint = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
        self.dimension = 384 if standard else 1024 if self.bge else self.runtime[0].get_outputs()[0].shape[-1]
        if not isinstance(self.dimension, int) or self.dimension <= 0:
            raise ValueError("The model needs a fixed output dimension")

    @property
    def runtime(self):
        with _lock:
            return _load_runtime(self.weights, self.tokenizer, self.fingerprint, self.threads)

    def encode(self, texts, *, is_query=False):
        if not texts:
            return []
        import numpy as np

        session, tokenizer = self.runtime
        prefix = ("query: " if is_query else "passage: ") if self.e5 else ""
        output = []
        for offset in range(0, len(texts), 16):
            encoded = [tokenizer.encode(prefix + t) for t in texts[offset:offset + 16]]
            shape = len(encoded), max(len(item.ids) for item in encoded)
            ids = np.full(shape, tokenizer.token_to_id("<pad>") or 0, dtype=np.int64)
            mask = np.zeros(shape, dtype=np.int64)
            for i, item in enumerate(encoded):
                ids[i, :len(item.ids)] = item.ids
                mask[i, :len(item.ids)] = item.attention_mask
            feeds = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
            y = session.run(None, {f.name: feeds[f.name] for f in session.get_inputs()})[0].astype(np.float32)
            if self.bge:
                if y.ndim != 3:
                    raise ValueError("Expected BGE-M3 token embeddings")
                y = y[:, 0, :]
            elif y.ndim == 3:
                m = mask[..., None].astype(np.float32)
                y = (y * m).sum(axis=1) / m.sum(axis=1).clip(min=1)
            if y.shape != (len(encoded), self.dimension):
                raise ValueError("Unexpected embedding output shape")
            norm = np.linalg.norm(y, axis=1, keepdims=True)
            if not (np.isfinite(norm) & (norm > 0)).all():
                raise ValueError("Non-finite or empty embedding")
            output.extend((y / norm).tolist())
        return output

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await asyncio.to_thread(self.encode, texts)

    async def embed_query(self, text: str) -> list[float]:
        return (await asyncio.to_thread(self.encode, [text], is_query=True))[0]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await self.embed_documents(texts)
