"""A minimal OpenAI-compatible /v1/embeddings server backed by local bge-m3.

Why this exists: LightRAG's server has no local embedding binding -- it speaks
OpenAI-compatible HTTP. When the external embedding account ran out of credit, the
server kept answering HTTP 200 with "No relevant context found for the query."
while its log said `Query failed: Error code: 402`, so every query returned
nothing and looked like an empty corpus. The fix therefore has to be an endpoint
the server can talk to, not a branch inside its config loader.

It is also the shape of the intranet deployment: point `EMBEDDING_BINDING_HOST` at
your own self-hosted embedding API and this file is unnecessary. Until then it
makes the local instance self-contained.

Run it as a managed background job, not detached:

    ./.venv/bin/python -m uvicorn multihop_demo.local_embedding_server:app \\
        --host 127.0.0.1 --port 8123

The weights and normalisation come from `local_embedding`, so this endpoint and the
in-process harness path produce the same vectors.
"""

from __future__ import annotations

import asyncio
import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .local_embedding import MODEL_DIM, MODEL_NAME

app = FastAPI(title="local-bge-m3", docs_url=None, redoc_url=None)


def _as_list(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v if isinstance(v, str) else str(v) for v in value]
    raise ValueError("`input` must be a string or a list of strings")


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "model": MODEL_NAME, "dim": MODEL_DIM}


@app.get("/v1/models")
async def models() -> dict:
    return {
        "object": "list",
        "data": [{"id": MODEL_NAME, "object": "model", "owned_by": "local"}],
    }


@app.post("/v1/embeddings")
async def embeddings(request: Request):
    """Encode with the same weights and normalisation as the harness path.

    Errors return the OpenAI error envelope with a non-200 status on purpose: the
    whole reason this file exists is that a swallowed embedding failure is
    indistinguishable from an empty corpus, and this endpoint must not repeat it.
    """
    from .local_embedding import _model

    payload = await request.json()
    try:
        texts = _as_list(payload.get("input"))
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={"error": {"message": str(exc), "type": "invalid_request_error"}},
        )
    if not texts:
        return JSONResponse(
            status_code=400,
            content={"error": {"message": "`input` was empty", "type": "invalid_request_error"}},
        )

    model = await asyncio.to_thread(_model)
    vectors = await asyncio.to_thread(
        model.encode,
        texts,
        normalize_embeddings=True,
        batch_size=int(os.getenv("LOCAL_EMBEDDING_BATCH", "8")),
        show_progress_bar=False,
    )
    return {
        "object": "list",
        "model": payload.get("model") or MODEL_NAME,
        "data": [
            {"object": "embedding", "index": i, "embedding": [float(x) for x in vector]}
            for i, vector in enumerate(vectors)
        ],
        "usage": {"prompt_tokens": sum(len(t) for t in texts), "total_tokens": sum(len(t) for t in texts)},
    }
