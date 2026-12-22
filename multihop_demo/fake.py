"""Offline stand-ins for LightRAG and the planner LLM.

These exist so the loop's mechanics can be exercised with no API key and no
network. They are a faithful simulation of LightRAG's *local* retrieval path --
entity match, then a one-hop edge sweep -- which is exactly the shape that cannot
reach a three-hop answer. That is what the offline selftest demonstrates.

Do not read the fake's numbers as a claim about real retrieval quality: real
LightRAG also does chunk vector search, which the fake does not model.
"""

from __future__ import annotations

import json
import re
from typing import Any

from . import data
from .retrieval import Evidence

# Mini knowledge graph: (src, tgt, relation description). Undirected for lookup
# purposes, which matches how LightRAG's edge sweep behaves.
MINI_EDGES: list[tuple[str, str, str]] = [
    ("华东智算中心", "云枢科技", "云枢科技负责运营华东智算中心"),
    ("云枢科技", "星曜半导体", "云枢科技采购星曜半导体的AI训练芯片"),
    ("星曜半导体", "中芯集成", "星曜半导体的曜光芯片由中芯集成代工"),
    ("星曜半导体", "长鑫存储", "星曜半导体的HBM由长鑫存储供应"),
    ("中芯集成", "5纳米良率爬坡", "中芯集成2024年遭遇5纳米良率爬坡问题"),
    ("长鑫存储", "合肥二厂", "长鑫存储扩建合肥二厂的HBM2E产线"),
    ("云枢科技", "合肥", "云枢科技总部位于合肥"),
    ("星曜半导体", "无锡", "星曜半导体总部位于无锡"),
    ("澄明医疗", "苏州", "澄明医疗总部位于苏州"),
]

MINI_DESCRIPTIONS: dict[str, str] = {
    "华东智算中心": "位于合肥高新区的智算中心，由云枢科技运营，一期3000 PFlops，2024年扩容推迟。",
    "云枢科技": "总部合肥，主营智算中心运营，2023年建成华东智算中心。",
    "星曜半导体": "总部无锡，曜光系列AI训练芯片，晶圆代工由中芯集成承担。",
    "中芯集成": "晶圆代工企业，2024年曜光芯片代工遭遇5纳米良率爬坡。",
    "长鑫存储": "存储芯片厂商，2024年扩建合肥二厂HBM2E产线。",
    "合肥二厂": "长鑫存储的HBM2E产线所在地。",
    "5纳米良率爬坡": "中芯集成2024年的制程良率问题，导致交付延迟。",
    # No far-chain entity names may appear here. An earlier version described 合肥
    # as "云枢科技总部所在城市，也是长鑫存储合肥二厂所在城市", which leaked 长鑫存储
    # and 合肥二厂 into a first-hop entity and made chain coverage read 1.00 after
    # one hop -- the fixture, not the loop, was doing the work.
    "合肥": "云枢科技总部所在城市。",
    "无锡": "星曜半导体总部所在城市。",
    "苏州": "澄明医疗总部所在城市。",
}


def _neighbors(graph: dict[str, list[tuple[str, str]]], name: str) -> list[tuple[str, str]]:
    return graph.get(name, [])


def _build_graph() -> dict[str, list[tuple[str, str]]]:
    graph: dict[str, list[tuple[str, str]]] = {}
    for src, tgt, desc in MINI_EDGES:
        graph.setdefault(src, []).append((tgt, desc))
        graph.setdefault(tgt, []).append((src, desc))
    return graph


class FakeRetriever:
    """Simulates LightRAG local retrieval over the mini graph."""

    def __init__(self) -> None:
        self.graph = _build_graph()
        # The text store comes from the REAL corpus rather than a hand-copied
        # excerpt of it. An earlier version duplicated six documents by hand,
        # which meant thematic questions -- whose evidence lives in the distractor
        # documents -- could never be answered offline, and the copy could drift
        # from data.py unnoticed.
        self.corpus: dict[str, str] = {path: text for _, path, text in data.DOCUMENTS}

    def _doc_for_entity(self, name: str) -> tuple[str, str] | None:
        """First corpus document mentioning this entity, as (path, text)."""
        for path, text in self.corpus.items():
            if name in text:
                return path, text
        return None

    def _match(self, *texts: str) -> list[str]:
        blob = " ".join(t for t in texts if t)
        return [name for name in self.graph if name in blob]

    def _seed_entities(self, query: str, keywords: list[str]) -> list[str]:
        seeds = self._match(query, " ".join(keywords))
        for keyword in keywords:
            if keyword in self.graph and keyword not in seeds:
                seeds.append(keyword)
        return seeds

    def _match_chunks(self, query: str, keywords: list[str], limit: int = 6) -> list[dict]:
        """Crude stand-in for the chunk-vector branch of `mix` mode.

        Real LightRAG's mix mode always adds naive chunk retrieval, and that branch
        is what answers a thematic question naming no entity. Without it the fake
        returns nothing for those questions, and the offline run would look like a
        scoring regression instead of a limitation of the fake.
        """
        blob = "".join(ch for ch in (query + "".join(keywords)) if ch.isalnum())
        grams = {blob[i : i + 2] for i in range(len(blob) - 1)} or {blob}
        scored: list[tuple[float, int, str]] = []
        for order, (path, text) in enumerate(self.corpus.items()):
            body = "".join(ch for ch in text if ch.isalnum())
            other = {body[i : i + 2] for i in range(len(body) - 1)}
            if not other:
                continue
            # Query coverage, NOT Jaccard. Jaccard divides by the union, so a
            # long document that matches one bigram scores far lower than a short
            # one matching the same bigram -- it ranks by LENGTH, not relevance.
            # Measured: every distractor shares exactly one bigram ("行业", from the
            # directory header) with "这批文档整体上涉及哪些行业？", so Jaccard put the
            # shortest documents on top and the retrieved chunks contained none of
            # the question's grading terms.
            coverage = len(grams & other) / len(grams)
            if coverage > 0:
                scored.append((coverage, order, path))
        # Ties break on corpus order, deliberately: an arbitrary tie-break decides
        # what the caller ever sees (the repo makes the same point about
        # `get_popular_labels`).
        scored.sort(key=lambda row: (-row[0], row[1]))
        return [
            {"chunk_id": f"chunk-{path}", "content": self.corpus[path], "file_path": path}
            for _, _, path in scored[:limit]
        ]

    async def retrieve(
        self,
        query: str,
        ll_keywords: list[str] | None = None,
        hl_keywords: list[str] | None = None,
        mode: str = "mix",
    ) -> Evidence:
        seeds = self._seed_entities(query, list(ll_keywords or []))
        entities: list[dict] = []
        relations: list[dict] = []
        chunks: list[dict] = []
        seen_edges: set[tuple[str, str]] = set()

        # No entity named: fall back to the chunk branch, as `mix` mode does.
        if not seeds:
            return Evidence(chunks=self._match_chunks(query, list(ll_keywords or [])))

        # One hop only: the matched entities plus their incident edges.
        for seed in seeds:
            entities.append(
                {
                    "entity_name": seed,
                    "entity_type": "entity",
                    "description": MINI_DESCRIPTIONS.get(seed, ""),
                    "source": "fake_local",
                }
            )
            for neighbor, desc in _neighbors(self.graph, seed):
                pair = tuple(sorted((seed, neighbor)))
                if pair in seen_edges:
                    continue
                seen_edges.add(pair)
                relations.append(
                    {
                        "src_id": seed,
                        "tgt_id": neighbor,
                        "description": desc,
                        "keywords": "",
                        "source": "fake_local",
                    }
                )

        for seed in seeds:
            found = self._doc_for_entity(seed)
            if found:
                path, content = found
                chunks.append(
                    {"chunk_id": f"chunk-{path}", "content": content, "file_path": path}
                )

        return Evidence(entities=entities, relations=relations, chunks=chunks)

    async def expand(self, seeds: list[str], max_depth: int = 2, max_nodes: int = 80) -> Evidence:
        """Real BFS k-hop expansion over the mini graph."""
        entities: dict[str, dict] = {}
        relations: list[dict] = []
        seen_edges: set[tuple[str, str]] = set()

        frontier = [s for s in seeds if s in self.graph]
        for seed in frontier:
            entities[seed] = {
                "entity_name": seed,
                "entity_type": "entity",
                "description": MINI_DESCRIPTIONS.get(seed, ""),
                "source": "fake_expand",
            }

        for _ in range(max(max_depth, 0)):
            next_frontier: list[str] = []
            for node in frontier:
                for neighbor, desc in _neighbors(self.graph, node):
                    pair = tuple(sorted((node, neighbor)))
                    if pair not in seen_edges:
                        seen_edges.add(pair)
                        relations.append(
                            {
                                "src_id": node,
                                "tgt_id": neighbor,
                                "description": desc,
                                "keywords": "",
                                "source": "fake_expand",
                            }
                        )
                    if neighbor not in entities:
                        entities[neighbor] = {
                            "entity_name": neighbor,
                            "entity_type": "entity",
                            "description": MINI_DESCRIPTIONS.get(neighbor, ""),
                            "source": "fake_expand",
                        }
                        next_frontier.append(neighbor)
            frontier = next_frontier
            if not frontier:
                break

        return Evidence(entities=list(entities.values()), relations=relations)


class RuleBasedLLM:
    """Deterministic planner/answerer for the offline selftest.

    Matches on the STEP markers the loop writes into its prompts, so the loop's
    real prompt-building and JSON-parsing paths are what get exercised.

    `terms` maps a question to the strings it is graded on -- the entity chain for
    a chain question, the gold terms for a thematic one. A thematic question has no
    chain to complete, so the planner declares the context sufficient immediately
    rather than hunting for entities that do not exist.
    """

    def __init__(
        self,
        chains: dict[str, list[str]],
        golds: dict[str, list[str]] | None = None,
    ) -> None:
        self.chains = chains
        # Grading terms for questions that have no chain. The planner must not hunt
        # for entities that do not exist, but the answerer still needs something to
        # select context lines by.
        self.golds = golds or {}
        self.calls = 0

    @staticmethod
    def _field(prompt: str, label: str) -> str:
        match = re.search(rf"^{label}:\s*(.+)$", prompt, flags=re.MULTILINE)
        return match.group(1).strip() if match else ""

    @staticmethod
    def _context(prompt: str) -> str:
        match = re.search(r"^CONTEXT:\s*$(.*)", prompt, flags=re.MULTILINE | re.DOTALL)
        return match.group(1) if match else ""

    async def __call__(
        self,
        prompt: str,
        system_prompt: str | None = None,
        history_messages: list[dict] | None = None,
        **kwargs: Any,
    ) -> str:
        self.calls += 1

        if "STEP:ANSWER" in prompt:
            question = self._field(prompt, "QUESTION")
            # Chain questions are graded on their chain; thematic ones on their gold
            # terms, which is all the answerer can select lines by.
            terms = self.chains.get(question) or self.golds.get(question, [])
            context = self._context(prompt)
            reachable = [term for term in terms if term in context]
            if not reachable:
                return "(scripted) 检索到的资料不足以回答该问题。"
            # Extractive reader: quote every context line that mentions any term
            # reached so far. Deterministic, and it fails exactly when retrieval
            # failed -- which is the point of the offline check.
            lines = [
                line.strip()
                for line in context.splitlines()
                if any(term in line for term in reachable)
            ]
            return "(scripted extractive answer) " + " ".join(lines[:6])

        if "STEP:PLAN" in prompt:
            question = self._field(prompt, "QUESTION")
            chain = self.chains.get(question, [])
            context = self._context(prompt)
            if not chain:
                # Thematic question: nothing to complete, so stop at hop 1.
                return json.dumps(
                    {
                        "sufficient": True,
                        "next_query": "",
                        "ll_keywords": [],
                        "hl_keywords": [],
                        "reason": "no entity chain to complete",
                    },
                    ensure_ascii=False,
                )
            missing = [name for name in chain if name not in context]
            if not missing:
                return json.dumps(
                    {
                        "sufficient": True,
                        "next_query": "",
                        "ll_keywords": [],
                        "hl_keywords": [],
                        "reason": "every entity in the chain is present",
                    },
                    ensure_ascii=False,
                )
            target = missing[0]
            covered = [name for name in chain if name in context]
            bridge = covered[-1] if covered else question
            return json.dumps(
                {
                    "sufficient": False,
                    "next_query": f"{bridge} 与 {target} 的关系",
                    "ll_keywords": [target],
                    "hl_keywords": [],
                    "reason": f"missing chain link: {target}",
                },
                ensure_ascii=False,
            )

        return "(scripted) no matching step marker"
