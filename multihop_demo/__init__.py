"""Agentic multi-hop retrieval on top of LightRAG.

This package is a self-contained experiment, not part of the LightRAG package.
It exists to answer one question: does wrapping LightRAG in a query-decomposition
loop (plus explicit k-hop subgraph expansion) actually improve multi-hop question
answering over LightRAG's native single-pass `mix` retrieval?

Layout:
    config.py     -- LLM / embedding wiring from environment variables
    data.py       -- the test corpus and the multi-hop evaluation set
    retrieval.py  -- LightRAG-backed retriever + the k-hop graph expansion
    loop.py       -- the agentic loop itself (planner / hop / judge / answer)
    run.py        -- CLI: index, ask, eval, selftest
"""

__all__ = ["config", "data", "loop", "retrieval"]
