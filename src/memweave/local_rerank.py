"""Offline pair scoring for a bounded list of already authorized documents."""
import asyncio
import hashlib
import re
from functools import lru_cache
from pathlib import Path

from memweave.local_embed import WEIGHTS, _libraries, _load_runtime, _lock

DEFAULT_MODEL = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
REVISION = "1427fd652930e4ba29e8149678df786c240d8825"
SHA256 = {
    WEIGHTS: "1825907d6c1a9001ff78124780bbde20a614a8c3df3b63409cf3c72c6fe5c8b4",
    "tokenizer.json": "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626",
}


@lru_cache(maxsize=1)
def _pair_runtime(weights, tokenizer, fingerprint, threads):
    session, tok = _load_runtime(weights, tokenizer, fingerprint, threads)
    tok.enable_truncation(max_length=192, strategy="longest_first")
    pad = tok.token_to_id("<pad>")
    tok.enable_padding(pad_id=pad or 0, pad_token="<pad>" if pad is not None else "[PAD]")
    return session, tok


class LocalONNXReranker:
    """Implements Reranker. Provision custom single-logit model.onnx files separately."""

    def __init__(self, model=DEFAULT_MODEL, cache_dir=None, *, offline=True, threads=2):
        _libraries()
        if not re.fullmatch(r"[\w-][\w.-]*(?:/[\w-][\w.-]*)?", model):
            raise ValueError("Use a local reranker model ID")
        if not 1 <= threads <= 8:
            raise ValueError("Invalid CPU thread count")
        self.threads = threads
        self.offline = True  # No setting enables network access.
        root = Path(cache_dir or "~/.cache/memweave").expanduser().resolve()
        folder = (root / model).resolve()
        if not folder.is_relative_to(root):
            raise ValueError("Reranker is outside the cache")
        self.weights = folder / (WEIGHTS if model == DEFAULT_MODEL else "model.onnx")
        self.tokenizer = folder / "tokenizer.json"
        hashes = []
        for path in (self.weights, self.tokenizer):
            if not path.is_file() or not path.resolve().is_relative_to(folder):
                raise FileNotFoundError(f"Missing offline reranker file {path}. No download attempted.")
            with path.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            if model == DEFAULT_MODEL and digest != SHA256[path.name]:
                raise ValueError(f"Reranker SHA-256 mismatch for {path.name}")
            hashes.append(digest)
        self.fingerprint = "pairs:" + "".join(hashes)

    @property
    def runtime(self):
        with _lock:
            return _pair_runtime(self.weights, self.tokenizer, self.fingerprint, self.threads)

    def score(self, query, documents):
        import numpy as np

        if not documents:
            return []
        if len(documents) > 12:
            raise ValueError("At most 12 rerank pairs are allowed")
        session, tokenizer = self.runtime
        batch = tokenizer.encode_batch([(query, text) for text in documents])
        fields = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}
        feeds = {f.name: np.asarray([getattr(row, fields[f.name]) for row in batch], dtype=np.int64)
                 for f in session.get_inputs()}
        y = session.run(None, feeds)[0]
        if y.shape not in {(len(batch),), (len(batch), 1)} or not np.isfinite(y).all():
            raise ValueError("Expected one finite reranker logit per document")
        logits = y.reshape(-1).astype(np.float64)
        return np.exp(-np.logaddexp(0, -logits)).tolist()

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        return await asyncio.to_thread(self.score, query, documents)
