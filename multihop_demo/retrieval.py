"""Retrieval layer: LightRAG queries plus explicit k-hop graph expansion.

Two capabilities are used, and it is worth being precise about which is which:

`retrieve()` is LightRAG's own single-pass search (`aquery_data`, which stops
before generation). It is one vector search over entities, one over relations and
one over chunks, then a one-hop edge sweep from the matched entities. It never
re-queries with what it found.

`expand()` is the piece LightRAG's query path does not call: the graph store's
`get_knowledge_graph(node_label, max_depth, ...)`, a genuine BFS k-hop subgraph.
That is what makes a real second and third hop available without forking the
package.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Protocol

from lightrag import QueryParam
from lightrag.types import KnowledgeGraph
from lightrag.utils import logger


def _relation_pair(rel: dict) -> tuple[str, str]:
    src = str(rel.get("src_id") or rel.get("source") or "")
    tgt = str(rel.get("tgt_id") or rel.get("target") or "")
    if not src and not tgt:
        return ("", "")
    return tuple(sorted((src, tgt)))  # type: ignore[return-value]


@dataclass
class Evidence:
    """Accumulated retrieval results across hops."""

    entities: list[dict] = field(default_factory=list)
    relations: list[dict] = field(default_factory=list)
    chunks: list[dict] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.entities or self.relations or self.chunks)

    def entity_names(self) -> list[str]:
        names: list[str] = []
        seen: set[str] = set()
        for entity in self.entities:
            name = entity.get("entity_name")
            if name and name not in seen:
                seen.add(name)
                names.append(str(name))
        return names

    def reached_names(self) -> set[str]:
        """Every entity name retrieval actually returned: nodes plus edge endpoints.

        Used instead of scanning the context text, which also picks up entities
        that are only *mentioned inside* another entity's description.
        """
        names = set(self.entity_names())
        for relation in self.relations:
            for key in ("src_id", "tgt_id"):
                value = relation.get(key)
                if value:
                    names.add(str(value))
        return names

    def merge(self, other: Evidence) -> Evidence:
        """Union of two evidence sets, deduplicated by name / endpoint pair / chunk id."""
        entities = list(self.entities)
        seen_entities = {e.get("entity_name") for e in entities if e.get("entity_name")}
        for entity in other.entities:
            name = entity.get("entity_name")
            if name and name not in seen_entities:
                seen_entities.add(name)
                entities.append(entity)

        relations = list(self.relations)
        seen_relations = {_relation_pair(r) for r in relations}
        seen_relations.discard(("", ""))
        for relation in other.relations:
            key = _relation_pair(relation)
            if key != ("", ""):
                if key in seen_relations:
                    continue
                seen_relations.add(key)
            relations.append(relation)

        chunks = list(self.chunks)
        seen_chunks = {c.get("chunk_id") for c in chunks if c.get("chunk_id")}
        for chunk in other.chunks:
            chunk_id = chunk.get("chunk_id")
            if chunk_id and chunk_id not in seen_chunks:
                seen_chunks.add(chunk_id)
                chunks.append(chunk)

        return Evidence(entities=entities, relations=relations, chunks=chunks)

    def as_context(self, max_chars: int | None = None) -> str:
        """Serialize to the text block the planner and the answerer both read.

        Entity names and relation endpoints are always included: they are what a
        multi-hop planner keys on when choosing the next entity to look up.
        """
        parts: list[str] = []

        if self.entities:
            parts.append("## Entities")
            for entity in self.entities:
                name = entity.get("entity_name", "")
                etype = entity.get("entity_type") or ""
                desc = (entity.get("description") or "").strip()
                parts.append(f"- {name} ({etype}): {desc}")

        if self.relations:
            parts.append("## Relations")
            for relation in self.relations:
                src = relation.get("src_id") or relation.get("source") or ""
                tgt = relation.get("tgt_id") or relation.get("target") or ""
                desc = (relation.get("description") or "").strip()
                keywords = relation.get("keywords") or ""
                suffix = f" [keywords: {keywords}]" if keywords else ""
                parts.append(f"- {src} -> {tgt}: {desc}{suffix}")

        if self.chunks:
            parts.append("## Text chunks")
            for chunk in self.chunks:
                content = (chunk.get("content") or "").strip()
                source = chunk.get("file_path") or chunk.get("chunk_id") or ""
                parts.append(f"- ({source}) {content}")

        text = "\n".join(parts)
        if max_chars is not None and len(text) > max_chars:
            text = text[:max_chars] + "\n...[context truncated]"
        return text


def kg_to_evidence(kg: KnowledgeGraph | None) -> Evidence:
    """Convert a `KnowledgeGraph` subgraph into `Evidence`.

    Pure function so the k-hop serialization can be checked offline, with no
    storage backend and no API key in play.
    """
    if kg is None:
        return Evidence()

    entities: list[dict] = []
    for node in kg.nodes or []:
        props: dict[str, Any] = node.properties or {}
        labels = node.labels or []
        entities.append(
            {
                "entity_name": node.id,
                "entity_type": props.get("entity_type") or (labels[0] if labels else None),
                "description": props.get("description") or "",
                "source": "graph_expand",
            }
        )

    relations: list[dict] = []
    for edge in kg.edges or []:
        props = edge.properties or {}
        relations.append(
            {
                "src_id": edge.source,
                "tgt_id": edge.target,
                "description": props.get("description") or "",
                "keywords": props.get("keywords") or "",
                "weight": props.get("weight"),
                "source": "graph_expand",
            }
        )

    return Evidence(entities=entities, relations=relations)


class Retriever(Protocol):
    """Seam that lets the loop run against LightRAG or against a fake."""

    async def retrieve(
        self,
        query: str,
        ll_keywords: list[str] | None = None,
        hl_keywords: list[str] | None = None,
        mode: str = "mix",
    ) -> Evidence: ...

    async def expand(
        self, seeds: list[str], max_depth: int = 2, max_nodes: int = 80
    ) -> Evidence: ...


def build_prune_spec() -> dict[str, Any]:
    """Width-pruning settings from the environment, or empty for no pruning.

    See prune.py for why the sweep is pruned at all. Active when either a per-seed
    cap or the widened-candidate test is requested:

        PRUNE_PER_SEED_CAP=8   keep at most N edges per matched entity
        PRUNE_REQUIRE_WIDE=1   drop edges whose far end never ranked for the query
        PRUNE_WIDE_K=60        how far to widen the candidate set for that test
        PRUNE_SCORE_K=400      how many relations to score as the ordering signal
    """
    cap_raw = os.getenv("PRUNE_PER_SEED_CAP", "").strip()
    require_wide = os.getenv("PRUNE_REQUIRE_WIDE", "").strip().lower() in {"1", "true", "yes"}
    if not cap_raw and not require_wide:
        return {}
    spec: dict[str, Any] = {"require_wide": require_wide}
    if cap_raw:
        spec["per_seed_cap"] = int(cap_raw)
    if os.getenv("PRUNE_WIDE_K", "").strip():
        spec["wide_k"] = int(os.environ["PRUNE_WIDE_K"])
    if os.getenv("PRUNE_SCORE_K", "").strip():
        spec["score_k"] = int(os.environ["PRUNE_SCORE_K"])
    return spec


class LightRAGRetriever:
    """LightRAG-backed retriever.

    `ll_keywords` / `hl_keywords` are the injection point that makes the loop work
    without touching the package: `get_keywords_from_query` returns pre-supplied
    keywords as-is and skips the keyword-extraction LLM call entirely.
    """

    def __init__(
        self,
        rag,
        *,
        mode: str = "mix",
        top_k: int | None = None,
        chunk_top_k: int | None = None,
        enable_rerank: bool | None = None,
    ) -> None:
        self.rag = rag
        self.mode = mode
        # Default to the DEPLOYED configuration instead of a hardcoded 40.
        # QueryParam reads the same two variables, so the harness and the server
        # move together; a harness that silently measured different settings would
        # report on a system nobody is running.
        self.top_k = top_k if top_k is not None else int(os.getenv("TOP_K", "40"))
        self.chunk_top_k = (
            chunk_top_k if chunk_top_k is not None else int(os.getenv("CHUNK_TOP_K", "20"))
        )
        # Width pruning is off unless asked for: it changes what the model sees, so
        # it stays opt-in and measurable rather than silently on.
        self.prune_spec = build_prune_spec()
        # None means "leave LightRAG's own default", which is True when
        # RERANK_BY_DEFAULT is unset. Passing it explicitly is what makes the
        # rerank A/B a real A/B rather than an accident of the environment.
        self.enable_rerank = enable_rerank

    async def retrieve(
        self,
        query: str,
        ll_keywords: list[str] | None = None,
        hl_keywords: list[str] | None = None,
        mode: str | None = None,
    ) -> Evidence:
        param_kwargs: dict[str, Any] = {
            "mode": mode or self.mode,
            "ll_keywords": list(ll_keywords or []),
            "hl_keywords": list(hl_keywords or []),
            "top_k": self.top_k,
            "chunk_top_k": self.chunk_top_k,
        }
        if self.enable_rerank is not None:
            param_kwargs["enable_rerank"] = self.enable_rerank
        param = QueryParam(**param_kwargs)

        if not self.prune_spec:
            result = await self.rag.aquery_data(query, param=param)
        else:
            # Instrument the vector stores for the duration of this call so the
            # prune sees the seed set retrieval actually used, rather than a
            # reconstruction of it (see prune.py).
            from .prune import (
                capture_vdb_calls,
                prune_evidence,
                relation_scores,
                wide_entity_set,
            )

            async with capture_vdb_calls(self.rag) as captured:
                result = await self.rag.aquery_data(query, param=param)

        if not result:
            return Evidence()

        data = result.get("data") or {}
        evidence = Evidence(
            entities=list(data.get("entities") or []),
            relations=list(data.get("relationships") or []),
            chunks=list(data.get("chunks") or []),
        )

        if not self.prune_spec:
            return evidence

        wide = await wide_entity_set(
            self.rag,
            captured.entity_query,
            int(self.prune_spec.get("wide_k", 3 * self.top_k)),
        )
        scores = await relation_scores(
            self.rag, captured.relation_query, int(self.prune_spec.get("score_k", 400))
        )
        return prune_evidence(
            evidence,
            seeds=set(captured.entity_hits),
            wide=wide,
            rel_seeds=set(captured.relation_hits),
            scores=scores,
            per_seed_cap=self.prune_spec.get("per_seed_cap"),
            require_wide=bool(self.prune_spec.get("require_wide", False)),
        )

    async def expand(
        self,
        seeds: list[str],
        max_depth: int = 2,
        max_nodes: int = 80,
    ) -> Evidence:
        """Pull a real k-hop subgraph around each seed entity."""
        merged = Evidence()
        for seed in seeds:
            try:
                kg = await self.rag.get_knowledge_graph(
                    seed, max_depth=max_depth, max_nodes=max_nodes
                )
            except Exception as exc:  # noqa: BLE001 - one bad seed must not kill the hop
                logger.warning(f"[multihop] graph expand failed for seed {seed!r}: {exc}")
                continue
            merged = merged.merge(kg_to_evidence(kg))
        return merged
