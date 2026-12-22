"""The agentic multi-hop loop.

Shape of one question:

    1. hop 1 retrieves with the question itself, letting LightRAG extract its own
       keywords (no pre-commitment to a decomposition we have not validated yet);
    2. the entities that hop returned seed an explicit k-hop subgraph expansion;
    3. a planner LLM decides: is the accumulated context enough to answer? If not,
       which single entity still needs looking up?
    4. hop 2 retrieves with that entity injected as `ll_keywords`, and so on;
    5. the answer is written once, from the accumulated context.

The planner is also the judge here, which is a known weakness -- a loop whose
stopping condition is LLM self-assessment can stop early or loop on a bad
decomposition. The evaluation is built to expose that rather than hide it: the
per-hop chain coverage diagnostics in run.py show retrieval failures separately
from answer failures.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .retrieval import Evidence, Retriever

try:  # base dependency of LightRAG; tolerate its absence rather than fail import
    from json_repair import loads as _repair_loads
except ImportError:  # pragma: no cover
    _repair_loads = None


PLAN_SYSTEM = (
    "You are a multi-hop retrieval planner for a graph-augmented RAG system. "
    "You decide whether the retrieved context already contains the full chain of "
    "entities needed to answer a question, and when it does not, which single "
    "entity must be looked up next. Reply with JSON only, never prose."
)

# The context block is deliberately last: the planner keys on entity names, and
# the offline RuleBasedLLM parses everything after the CONTEXT: marker.
PLAN_TEMPLATE = """STEP:PLAN

QUESTION: {question}

RETRIEVAL_HOPS_SO_FAR: {hop}

Decide whether the CONTEXT section below is already sufficient to answer the QUESTION.
A multi-hop question needs the whole chain of intermediate entities. If any link in
that chain is missing, the answer is NOT sufficient yet.
If it is not sufficient, pick the single most promising entity that the context
mentions or implies and that still needs to be looked up.
Reply with JSON only:
{{"sufficient": true|false, "next_query": "short search query for the next hop", "ll_keywords": ["specific entity names to look up"], "hl_keywords": ["broader themes to look up"], "reason": "one short sentence"}}

CONTEXT:
{context}"""

ANSWER_SYSTEM = (
    "You answer strictly from the provided context. If the context does not contain "
    "the answer, say so plainly instead of guessing. Name the entities you rely on."
)

ANSWER_TEMPLATE = """STEP:ANSWER

QUESTION: {question}

Answer the question using only the context below. Be concise.

CONTEXT:
{context}"""


@dataclass
class PlanDecision:
    sufficient: bool = False
    next_query: str = ""
    ll_keywords: list[str] = field(default_factory=list)
    hl_keywords: list[str] = field(default_factory=list)
    reason: str = ""
    parse_failed: bool = False


@dataclass
class HopRecord:
    hop: int
    query: str
    ll_keywords: list[str]
    hl_keywords: list[str]
    entity_names: list[str]
    relation_count: int
    chunk_count: int
    expanded_seeds: list[str] = field(default_factory=list)
    new_entities: int = 0


@dataclass
class MultiHopResult:
    question: str
    answer: str
    context: str
    hops: list[HopRecord] = field(default_factory=list)
    stopped_reason: str = ""
    llm_calls: int = 0
    # Final merged evidence size. Reported so a saturated run is visible: if the
    # retrieved entity count is a large fraction of the graph on every question,
    # no retrieval strategy can be told apart and the result means nothing.
    entities: int = 0
    relations: int = 0
    chunks: int = 0
    reached: set[str] = field(default_factory=set)

    @property
    def hop_count(self) -> int:
        return len(self.hops)


def _as_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [str(value)]


def _try_json(text: str):
    """json.loads that returns None instead of raising."""
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def parse_json_object(text: str) -> dict:
    """Parse a JSON object out of a model reply, tolerating fences and prose."""
    if not text:
        return {}

    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = re.sub(r"^```[a-zA-Z]*\s*", "", candidate)
        candidate = re.sub(r"```\s*$", "", candidate).strip()

    parsed = _try_json(candidate)
    if isinstance(parsed, dict):
        return parsed

    match = re.search(r"\{.*\}", candidate, flags=re.DOTALL)
    if match:
        block = match.group(0)
        parsed = _try_json(block)
        if isinstance(parsed, dict):
            return parsed
        if _repair_loads is not None:
            try:
                parsed = _repair_loads(block)
            except Exception:  # noqa: BLE001 - third-party repair parser
                parsed = None
            if isinstance(parsed, dict):
                return parsed

    return {}


class MultiHopAgent:
    """Decompose-and-iterate retrieval over a `Retriever`."""

    def __init__(
        self,
        retriever: Retriever,
        llm,
        *,
        max_hops: int = 3,
        mode: str = "mix",
        graph_expand: bool = True,
        expand_top_seeds: int = 2,
        expand_depth: int = 2,
        expand_max_nodes: int = 80,
        max_context_chars: int = 30000,
        verbose: bool = False,
    ) -> None:
        self.retriever = retriever
        self.llm = llm
        self.max_hops = max(1, max_hops)
        self.mode = mode
        self.graph_expand = graph_expand
        self.expand_top_seeds = max(0, expand_top_seeds)
        self.expand_depth = expand_depth
        self.expand_max_nodes = expand_max_nodes
        self.max_context_chars = max_context_chars
        self.verbose = verbose
        self.llm_calls = 0

    def _log(self, message: str) -> None:
        if self.verbose:
            print(f"[multihop] {message}")

    async def _plan(self, question: str, context: str, hop: int) -> PlanDecision:
        prompt = PLAN_TEMPLATE.format(question=question, hop=hop, context=context)
        reply = await self.llm(prompt, system_prompt=PLAN_SYSTEM)
        self.llm_calls += 1
        payload = parse_json_object(reply)
        if not payload:
            # A planner we cannot parse must not silently end the loop with a
            # confident "sufficient" -- it degrades to one more hop on the
            # question itself, and run.py reports the parse failure.
            self._log(f"planner reply was not JSON parsable: {reply[:120]!r}")
            return PlanDecision(parse_failed=True, next_query=question, reason="unparsable")
        return PlanDecision(
            sufficient=bool(payload.get("sufficient")),
            next_query=str(payload.get("next_query") or "").strip(),
            ll_keywords=_as_str_list(payload.get("ll_keywords")),
            hl_keywords=_as_str_list(payload.get("hl_keywords")),
            reason=str(payload.get("reason") or "").strip(),
        )

    async def answer(self, question: str, context: str) -> str:
        prompt = ANSWER_TEMPLATE.format(question=question, context=context)
        reply = await self.llm(prompt, system_prompt=ANSWER_SYSTEM)
        self.llm_calls += 1
        return (reply or "").strip()

    async def run(self, question: str) -> MultiHopResult:
        evidence = Evidence()
        hops: list[HopRecord] = []
        query = question
        ll_keywords: list[str] = []
        hl_keywords: list[str] = []
        stopped_reason = "max_hops_reached"

        for hop in range(1, self.max_hops + 1):
            hop_evidence = await self.retriever.retrieve(
                query, ll_keywords=ll_keywords, hl_keywords=hl_keywords, mode=self.mode
            )

            expanded_seeds: list[str] = []
            if self.graph_expand and self.expand_top_seeds:
                expanded_seeds = hop_evidence.entity_names()[: self.expand_top_seeds]
                if expanded_seeds:
                    expanded = await self.retriever.expand(
                        expanded_seeds,
                        max_depth=self.expand_depth,
                        max_nodes=self.expand_max_nodes,
                    )
                    hop_evidence = hop_evidence.merge(expanded)

            before = len(evidence.entities)
            evidence = evidence.merge(hop_evidence)
            record = HopRecord(
                hop=hop,
                query=query,
                ll_keywords=list(ll_keywords),
                hl_keywords=list(hl_keywords),
                entity_names=hop_evidence.entity_names(),
                relation_count=len(hop_evidence.relations),
                chunk_count=len(hop_evidence.chunks),
                expanded_seeds=expanded_seeds,
                new_entities=len(evidence.entities) - before,
            )
            hops.append(record)
            self._log(
                f"hop {hop}: query={query!r} -> {len(record.entity_names)} entities, "
                f"{record.relation_count} relations, expanded={expanded_seeds}"
            )

            context = evidence.as_context(self.max_context_chars)
            decision = await self._plan(question, context, hop)
            self._log(f"hop {hop}: sufficient={decision.sufficient} reason={decision.reason!r}")

            if decision.sufficient and not decision.parse_failed:
                stopped_reason = "planner_satisfied"
                break

            if hop == self.max_hops:
                break

            query = decision.next_query or question
            ll_keywords = decision.ll_keywords
            hl_keywords = decision.hl_keywords

        context = evidence.as_context(self.max_context_chars)
        answer = await self.answer(question, context)

        return MultiHopResult(
            question=question,
            answer=answer,
            context=context,
            hops=hops,
            stopped_reason=stopped_reason,
            llm_calls=self.llm_calls,
            entities=len(evidence.entities),
            relations=len(evidence.relations),
            chunks=len(evidence.chunks),
            reached=evidence.reached_names(),
        )
