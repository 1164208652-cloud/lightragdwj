"""Width pruning for the one-hop edge sweep, measured without patching LightRAG.

Why this exists
---------------
`_find_most_related_edges_from_entities` (operate.py:6260) takes EVERY incident
edge of every vector-matched entity -- no threshold, no cap, only a final sort and
the token truncation that happens after everything is assembled. The depth is one
hop, but the width is unbounded, so a degree-54 boilerplate hub contributes 54
edges unconditionally. `QueryParam` exposes no field that controls it (only the
token budgets, which cut the assembled result).

The prune is applied here, to the Evidence LightRAG returns, so the effect can be
MEASURED before anything upstream is proposed. Two consequences, both deliberate:

* **It is a lower bound on the benefit.** LightRAG truncates by tokens before this
  runs, so a pruned set is a subset of an already-truncated set. Pruning upstream,
  before truncation, would additionally let surviving relations take the space the
  dropped ones occupied.
* **It saves context, not retrieval work.** An upstream version would also skip
  fetching and embedding the edges it discards.

The relevance signal is the relation index itself: among the 48 edges of a hub,
the ones worth keeping are the ones the high-level keywords matched. Note what is
deliberately NOT used to order them: `(rank, weight)`. `rank` is the edge's degree
-- popularity -- so ordering by it would prefer exactly the boilerplate edges this
is meant to remove.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field

from .retrieval import Evidence


def _pair(relation: dict) -> tuple[str, str]:
    return tuple(sorted((relation.get("src_id") or "", relation.get("tgt_id") or "")))


@dataclass
class VdbCapture:
    """What LightRAG actually asked its vector stores on the last query."""

    entity_query: str = ""
    entity_hits: list[str] = field(default_factory=list)
    relation_query: str = ""
    relation_hits: list[tuple[str, str]] = field(default_factory=list)


def _make_recorder(original_query, capture: VdbCapture, kind: str):
    """Wrap one store's `query` so the call it receives is recorded.

    Defined at module level rather than inside the loop: a closure built in a loop
    over a loop variable is the shape ruff's B023 flags, and rightly -- the version
    that captures late is a silent bug.
    """

    async def recorded(query, *args, **kwargs):
        results = await original_query(query, *args, **kwargs)
        text = query if isinstance(query, str) else ", ".join(query or [])
        rows = list(results or [])
        if kind == "entity":
            capture.entity_query = text
            capture.entity_hits = [row.get("entity_name") for row in rows]
        else:
            capture.relation_query = text
            capture.relation_hits = [_pair(row) for row in rows]
        return results

    return recorded


@contextlib.asynccontextmanager
async def capture_vdb_calls(rag):
    """Record the vector-store arguments instead of reconstructing them.

    The entity store is queried with the joined LOW-level keywords and the relation
    store with the HIGH-level ones (`_perform_kg_search`, operate.py:5313), and both
    strings are built inside the query path. Rebuilding them here would risk
    measuring a different seed set than the one retrieval actually used, and the
    whole comparison rests on the seed set being the real one.
    """
    capture = VdbCapture()
    patched: list[tuple[object, object]] = []

    for kind, attribute in (("entity", "entities_vdb"), ("relation", "relationships_vdb")):
        store = getattr(rag, attribute, None)
        if store is None or not hasattr(store, "query"):
            continue
        original = store.query
        store.query = _make_recorder(original, capture, kind)
        patched.append((store, original))

    try:
        yield capture
    finally:
        for store, original in patched:
            store.query = original


async def wide_entity_set(rag, query: str, top_k: int) -> set[str]:
    """Entities that rank for the query when the cutoff is relaxed."""
    if not query:
        return set()
    hits = await rag.entities_vdb.query(query, top_k=top_k)
    return {row.get("entity_name") for row in (hits or []) if row.get("entity_name")}


async def relation_scores(rag, query: str, top_k: int) -> dict[tuple[str, str], float]:
    """Similarity per relation, as a score where LARGER is closer.

    NanoVectorDB reports cosine distance, so the value is negated to give an
    ordering key that reads naturally (best first).
    """
    if not query:
        return {}
    hits = await rag.relationships_vdb.query(query, top_k=top_k)
    scores: dict[tuple[str, str], float] = {}
    for row in hits or []:
        distance = row.get("distance", row.get("__metrics__", 1.0))
        scores[_pair(row)] = -float(distance)
    return scores


def prune_evidence(
    evidence: Evidence,
    *,
    seeds: set[str],
    wide: set[str],
    rel_seeds: set[tuple[str, str]],
    scores: dict[tuple[str, str], float],
    per_seed_cap: int | None = None,
    require_wide: bool = False,
) -> Evidence:
    """Drop the over-fetched edges. Returns a new Evidence; the input is untouched.

    Rules, in order:

    1. A relation the relation-vector search matched **directly** is kept. That
       match is the relevance evidence -- it is not an expansion, so it is not
       subject to the expansion's rules.
    2. An **expanded** relation (one attached to a matched entity, which is all the
       local branch produces) survives `require_wide` only if its far endpoint also
       ranked for the query. This is the rule that stops a hub: the neighbours of a
       boilerplate phrase never rank for a question about something else.
    3. `per_seed_cap` then bounds any single entity's contribution, best-scoring
       first.

    Entities are recomputed as seeds plus the endpoints of surviving relations, so
    the resulting size is what pruning would actually send rather than the size of
    a set that still names relations that were dropped.
    """
    kept: list[dict] = []
    for relation in evidence.relations:
        pair = _pair(relation)
        if pair in rel_seeds:
            kept.append(relation)
            continue

        first, second = pair
        attaches = first in seeds or second in seeds
        if not attaches:
            # No seed explains it and the relation index did not match it either.
            # Keeping it is the conservative choice; dropping it would be pruning
            # something this function cannot attribute.
            kept.append(relation)
            continue

        if require_wide:
            far = second if first in seeds else first
            if far not in wide and far not in seeds:
                continue
        kept.append(relation)

    if per_seed_cap is not None:
        # Ordering uses the relation index's own similarity; relations it did not
        # return sort last rather than being dropped, so the cap stays a cap and
        # not a second, implicit threshold.
        by_seed: dict[str, list[dict]] = {}
        for relation in kept:
            for name in _pair(relation):
                if name in seeds:
                    by_seed.setdefault(name, []).append(relation)

        budget: set[int] = set()
        for relations in by_seed.values():
            relations.sort(key=lambda r: scores.get(_pair(r), float("-inf")), reverse=True)
            budget.update(id(r) for r in relations[:per_seed_cap])

        kept = [
            relation
            for relation in kept
            if id(relation) in budget or not any(name in seeds for name in _pair(relation))
        ]

    keep_names = set(seeds)
    for relation in kept:
        keep_names.update(_pair(relation))
    entities = [e for e in evidence.entities if (e.get("entity_name") or "") in keep_names]

    return Evidence(entities=entities, relations=kept, chunks=list(evidence.chunks))
