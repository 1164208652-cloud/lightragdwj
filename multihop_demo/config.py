"""LLM and embedding wiring for the demo, driven entirely by environment variables.

The demo targets any OpenAI-compatible endpoint (OpenAI, DeepSeek, Moonshot,
Qwen, vLLM, ...). Embedding settings fall back to the LLM settings, so a provider
that serves both needs only one set of variables.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from functools import partial

from lightrag import LightRAG
from lightrag.llm.openai import openai_complete_if_cache, openai_embed
from lightrag.utils import EmbeddingFunc

# Signature LightRAG expects for `llm_model_func`, and the one the loop reuses for
# its own planner / judge / answer calls.
ChatFn = Callable[..., Awaitable[str]]


class ConfigError(RuntimeError):
    """Raised when a required environment variable is missing."""


def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    if value is None:
        return default
    value = value.strip()
    return value or default


def _first_env(names: list[str], default: str | None = None) -> str | None:
    for name in names:
        value = _env(name)
        if value:
            return value
    return default


def _require(name: str) -> str:
    value = _env(name)
    if not value:
        raise ConfigError(
            f"{name} is not set. Copy multihop_demo/env.example to .env, fill in your "
            "OpenAI-compatible endpoint, then re-run. Use --mock to run without any API."
        )
    return value


def _require_any(names: list[str], what: str) -> str:
    """First non-empty value among `names`, or raise naming every place looked.

    The deployment server and this library code read different variable names for
    the same endpoint (`LLM_BINDING_API_KEY` vs `LLM_API_KEY`). Accepting both
    means the portable bundle's recipient fills ONE set of keys and both the
    server and the verification CLIs work.
    """
    value = _first_env(names)
    if not value:
        raise ConfigError(f"{what} is not set (looked for: {', '.join(names)}).")
    return value


def build_llm() -> ChatFn:
    """Return an async chat function bound to the configured endpoint.

    The returned callable matches LightRAG's `llm_model_func` contract, so the same
    object is used both for indexing/retrieval inside LightRAG and for the demo's
    own planner and answer steps.
    """
    model = _require("LLM_MODEL")
    api_key = _require_any(["LLM_API_KEY", "LLM_BINDING_API_KEY"], "an LLM API key")
    base_url = _first_env(["LLM_BASE_URL", "LLM_BINDING_HOST"])
    timeout = float(_env("LLM_TIMEOUT", "180") or 180)

    async def llm_model_func(
        prompt: str,
        system_prompt: str | None = None,
        history_messages: list[dict] | None = None,
        **kwargs,
    ) -> str:
        return await openai_complete_if_cache(
            model,
            prompt,
            system_prompt=system_prompt,
            history_messages=history_messages or [],
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            **kwargs,
        )

    return llm_model_func


def build_embedding_func() -> EmbeddingFunc:
    """Return an EmbeddingFunc bound to the configured endpoint.

    `send_dimensions` stays False on purpose: it injects an OpenAI `dimensions`
    argument that many third-party compatible endpoints reject outright.

    `EMBEDDING_PROVIDER=local` switches to local weights (see local_embedding.py).
    It exists because an exhausted embedding account does not announce itself:
    LightRAG's server swallows the 402 and answers "No relevant context found",
    so the whole system looks like it is working while every query returns
    nothing. A local model removes the dependency; it must be the SAME model and
    dimension as the stored index, which the vector-space check enforces.
    """
    from .local_embedding import build_local_embedding_func, local_embedding_enabled

    if local_embedding_enabled():
        return build_local_embedding_func()

    model = _require("EMBEDDING_MODEL")
    api_key = _require_any(
        [
            "EMBEDDING_API_KEY",
            "EMBEDDING_BINDING_API_KEY",
            "LLM_API_KEY",
            "LLM_BINDING_API_KEY",
        ],
        "an embedding API key",
    )
    base_url = _first_env(
        ["EMBEDDING_BASE_URL", "EMBEDDING_BINDING_HOST", "LLM_BASE_URL", "LLM_BINDING_HOST"]
    )
    embedding_dim = int(_require("EMBEDDING_DIM"))
    # EMBEDDING_TOKEN_LIMIT is the server-side spelling of the same limit.
    max_token_size = int(
        _first_env(["EMBEDDING_MAX_TOKENS", "EMBEDDING_TOKEN_LIMIT"]) or "8192"
    )

    return EmbeddingFunc(
        embedding_dim=embedding_dim,
        max_token_size=max_token_size,
        model_name=model,
        # `.func` unwraps the decorator: wrapping the decorated EmbeddingFunc again
        # would let the inner wrapper's attributes override these settings.
        func=partial(openai_embed.func, model=model, api_key=api_key, base_url=base_url),
    )


def build_rerank_func():
    """Build the rerank callable that the library path does NOT derive from env.

    `lightrag_server.py` constructs this from RERANK_BINDING, but
    `LightRAG.rerank_model_func` defaults to None and nothing in the library reads
    RERANK_BINDING. So a library user who sets RERANK_BINDING and expects reranking
    gets a warning and NO reranking -- which would have made the rerank A/B read as
    "rerank changes nothing", a test artifact rather than a finding.

    Returns None when the binding is null, so callers can pass it unconditionally.
    """
    binding = (_env("RERANK_BINDING", "null") or "null").strip().lower()
    if binding in ("null", "none", ""):
        return None

    model = _require("RERANK_MODEL")
    host = _require("RERANK_BINDING_HOST")
    api_key = _env("RERANK_BINDING_API_KEY")

    # Signature LightRAG calls: rerank_func(query=, documents=, top_n=) ->
    # [{"index": int, "relevance_score": float}]  (utils.py:6969)
    if binding == "jina":
        from lightrag.rerank import jina_rerank

        return partial(jina_rerank, model=model, base_url=host, api_key=api_key)
    if binding == "cohere":
        from lightrag.rerank import cohere_rerank

        return partial(cohere_rerank, model=model, base_url=host, api_key=api_key)
    if binding == "aliyun":
        from lightrag.rerank import ali_rerank

        return partial(ali_rerank, model=model, base_url=host, api_key=api_key)
    raise ConfigError(
        f"Unsupported RERANK_BINDING {binding!r}; expected null, cohere, jina or aliyun."
    )


def build_rag(working_dir: str, **overrides) -> LightRAG:
    """Construct a LightRAG instance. Caller must await initialize_storages()."""
    kwargs = {
        "working_dir": working_dir,
        "llm_model_func": build_llm(),
        "embedding_func": build_embedding_func(),
        "rerank_model_func": build_rerank_func(),
        "min_rerank_score": float(_env("MIN_RERANK_SCORE", "0.0") or 0.0),
        # Extraction is the expensive part. Fewer, larger chunks means fewer LLM
        # calls per document; the corpus here is short enough that this is safe.
        # CHUNK_SIZE is the server-facing name (env.example:811); CHUNK_F_SIZE is
        # the legacy F chunker's own override. CHUNK_TOKEN_SIZE was this
        # harness's invention and LightRAG reads it nowhere.
        "chunk_token_size": int(
            _env("CHUNK_SIZE") or _env("CHUNK_F_SIZE") or _env("CHUNK_TOKEN_SIZE") or "1200"
        ),
        # MAX_GLEANING is the name LightRAG itself reads (lightrag.py:764); the
        # EXTRACT_ prefix was this harness's own invention and the server ignored
        # it. Accept both so a value copied from either place takes effect.
        "entity_extract_max_gleaning": int(
            _env("MAX_GLEANING") or _env("EXTRACT_MAX_GLEANING") or "1"
        ),
        # Ingestion is LLM-bound and serial by default (3), which is the whole
        # wall-clock cost of a first index. The client is async and the provider
        # tolerates it; raise it per-run rather than globally, because a higher
        # value against a slower or rate-limited endpoint turns into retries.
        "max_parallel_insert": int(_env("MAX_PARALLEL_INSERT", "3") or 3),
    }
    kwargs.update(overrides)
    return LightRAG(**kwargs)
