"""Local embedding, for when no external embedding API is reachable.

Written the day the embedding provider ran out of credit and LightRAG's server
answered HTTP 200 with "No relevant context found for the query." -- the failure
was swallowed and the caller could not tell an exhausted account from a corpus
that genuinely lacks the answer. A local model removes that whole dependency.

It also has to reproduce the EXISTING index's vector space: `bge-m3` at 1024
dimensions is what the stored vectors were built with, and LightRAG pins an index
to its embedding model by name and dimension (`vector_space.py`). Running the same
weights locally keeps that contract instead of forcing a rebuild -- and
`run.py verify-embedding` is what proves it, by re-embedding stored chunks and
comparing.

The model is loaded lazily and always off the event loop: it is a multi-gigabyte
load on first use, and doing it inline would stall every other coroutine.
"""

from __future__ import annotations

import asyncio
import os
import threading

MODEL_NAME = os.getenv("LOCAL_EMBEDDING_MODEL", "BAAI/bge-m3")
MODEL_DIM = int(os.getenv("LOCAL_EMBEDDING_DIM", "1024"))
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_MODEL = None
_MODEL_LOCK = threading.Lock()


def configure_hf_cache() -> str:
    """Pin the HuggingFace cache inside the repo, and return the hub directory.

    Not a convenience. The default cache is `~/.cache/huggingface`, which is
    outside the workspace and therefore denied, and the failure surfaces only at
    model-load time -- deep inside a background task, as an opaque 500. It bit the
    uvicorn process specifically because uvicorn never loads `.env`, so relying on
    `HF_HOME` being set in the environment made the endpoint work from the CLI and
    fail as a server.

    Returning the hub directory also lets the caller pass `cache_folder`
    explicitly, which survives `huggingface_hub` having computed its paths at
    import time -- an env var set afterwards would not.
    """
    home = os.getenv("HF_HOME") or os.path.join(REPO_ROOT, ".hf-cache")
    os.environ["HF_HOME"] = home
    # huggingface.co is unreachable from this network; the mirror is not.
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    return os.path.join(home, "hub")


def _model():
    """Load once per process, single-flight. Blocking by design.

    The lock is load-bearing, not defensive. LightRAG runs the embedding function
    through a ThreadPoolExecutor (8 workers by default), and `lru_cache` does NOT
    deduplicate concurrent first calls -- every thread that arrives before the
    cache is populated starts its own load. Observed: four simultaneous 2.3GB
    loads, four MPS contexts, then SIGSEGV partway through indexing. The repo
    guards its own lazy executors with `threading.Lock` for the same reason.

    Device defaults to CPU: several MPS contexts are what turned a slow start into
    a crash, and one shared model on CPU is fast enough for indexing. Opt in with
    LOCAL_EMBEDDING_DEVICE=mps when a single caller is doing the work.
    """
    global _MODEL
    if _MODEL is None:
        with _MODEL_LOCK:
            if _MODEL is None:
                cache_folder = configure_hf_cache()
                from sentence_transformers import SentenceTransformer

                _MODEL = SentenceTransformer(
                    MODEL_NAME,
                    cache_folder=cache_folder,
                    device=os.getenv("LOCAL_EMBEDDING_DEVICE", "cpu"),
                )
    return _MODEL


def local_embedding_enabled() -> bool:
    return os.getenv("EMBEDDING_PROVIDER", "").strip().lower() in {"local", "cpu", "offline"}


def build_local_embedding_func():
    """An EmbeddingFunc backed by local sentence-transformers weights.

    `normalize_embeddings=True` matters: bge-m3's published usage normalises the
    dense vector, and an unnormalised vector would sit in a different space from
    the stored one -- cosine similarity would still "work", which is exactly why
    the mismatch would be quiet. `verify-embedding` catches it either way.
    """
    from lightrag.utils import EmbeddingFunc

    max_token_size = int(
        os.getenv("EMBEDDING_MAX_TOKENS")
        or os.getenv("EMBEDDING_TOKEN_LIMIT")
        or os.getenv("LOCAL_EMBEDDING_MAX_TOKENS")
        or "8192"
    )

    async def embed(texts: list[str], **kwargs) -> object:
        model = await asyncio.to_thread(_model)
        texts = list(texts)
        if not texts:
            import numpy as np

            return np.zeros((0, MODEL_DIM), dtype="float32")
        return await asyncio.to_thread(
            model.encode,
            texts,
            normalize_embeddings=True,
            batch_size=int(os.getenv("LOCAL_EMBEDDING_BATCH", "8")),
            show_progress_bar=False,
        )

    return EmbeddingFunc(embedding_dim=MODEL_DIM, max_token_size=max_token_size, func=embed)
