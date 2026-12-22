"""Offline assertions. No API key, no network, no LLM.

What this proves and what it does not:

  * It proves the loop mechanics work: hop sequencing, keyword injection,
    evidence merging, k-hop serialization, JSON parsing, stop conditions.
  * It demonstrates the structural claim on a hand-built mini graph -- one-hop
    retrieval cannot reach a three-hop answer, and the k-hop expansion plus
    iteration can.
  * It proves NOTHING about real retrieval quality with your provider. That is
    what `run eval` without --mock is for.
"""

from __future__ import annotations

import asyncio
import sys

from lightrag.types import KnowledgeGraph, KnowledgeGraphEdge, KnowledgeGraphNode

from . import data
from .fake import FakeRetriever, RuleBasedLLM
from .loop import MultiHopAgent, parse_json_object
from .retrieval import Evidence, kg_to_evidence

FAILURES: list[str] = []


def check(condition: bool, label: str) -> None:
    status = "ok" if condition else "FAIL"
    print(f"  [{status}] {label}")
    if not condition:
        FAILURES.append(label)


def test_scoring_helpers() -> None:
    print("\nscoring helpers")
    item = data.EVAL_SET[0]  # gold = 无锡
    check(data.score_answer("星曜半导体总部位于无锡。", item), "containment match works")
    check(not data.score_answer("总部在合肥。", item), "wrong city does not match")
    check(not data.score_answer("", item), "empty answer never passes")
    check(
        data.score_answer("总部位于 无 锡 市", item),
        "whitespace inside the gold string is ignored",
    )
    check(
        data.chain_coverage("华东智算中心 由 云枢科技 运营", data.EVAL_SET[2]) == 2 / 5,
        "chain coverage counts partial chains",
    )

    # The distinction that made a 58-entity corpus look easy: a chain link merely
    # *mentioned inside* another entity's description is real evidence, but it is
    # not a retrieved graph element, and only the second number says how far
    # retrieval actually walked.
    mentioned_only = "长鑫存储的HBM由星曜半导体供应"
    check(
        data.chain_coverage(mentioned_only, data.EVAL_SET[2]) == 2 / 5,
        "chain_coverage credits names that appear only in prose",
    )
    check(
        data.chain_reach({"星曜半导体"}, data.EVAL_SET[2]) == 1 / 5,
        "chain_reach credits only elements retrieval actually returned",
    )


def test_corpus_integrity() -> None:
    """The evaluation set must be answerable from the corpus, and stay that way.

    Catches the failure mode this demo is most exposed to: editing a document or
    a question and silently leaving the chain / gold strings unmatched.
    """
    print("\ncorpus and evaluation set consistency")
    corpus = data.normalize(" ".join(data.corpus_texts()))
    ids = set(data.corpus_ids())
    # Named explicitly rather than counted: the corpus grows, and a bare count
    # turns every addition into a failing assertion instead of checking anything.
    check(
        all(f"d{i}" in ids for i in range(1, 9)),
        "the eight chain documents are present",
    )
    check(
        all(f"d{i}" in ids for i in range(9, 14)),
        "the five indirect-reference documents are present",
    )
    check(
        all(len(text) > 40 for _, _, text in data.DOCUMENTS),
        "every document carries real text (the multi-line join did not truncate)",
    )
    check(
        len(set(data.corpus_ids())) == len(data.DOCUMENTS),
        "document ids are unique",
    )

    missing_chain = [
        (item.qid, name)
        for item in data.EVAL_SET
        for name in item.chain
        if data.normalize(name) not in corpus
    ]
    check(not missing_chain, f"every chain entity appears in the corpus (missing: {missing_chain})")

    missing_gold = [
        (item.qid, gold)
        for item in data.EVAL_SET
        for gold in item.gold
        if data.normalize(gold) not in corpus
    ]
    check(not missing_gold, f"every gold string appears in the corpus (missing: {missing_gold})")

    # The distractors exist to make a top-k cut selective. They must grow the graph
    # without contaminating the measurement, so two invariants are pinned here --
    # the fixture is where this experiment most easily goes quietly wrong.
    distractors = data.DOCUMENTS[len(data.CORE_DOCUMENTS) :]
    check(
        len(distractors) == data.DISTRACTOR_DOCS,
        f"{data.DISTRACTOR_DOCS} distractor documents were generated",
    )

    # Only the chain-bearing items. Their golds must be reachable ONLY from the
    # core corpus, or a distractor could answer them by luck. Thematic items are
    # the opposite case by design: they are answerable from the whole corpus,
    # distractors included, which is what makes them a graph-hygiene probe.
    chain_items = data.chain_items()
    core_tokens = {name for item in chain_items for name in item.chain} | {
        gold for item in chain_items for gold in item.gold
    }
    leaks = [
        (doc_id, token)
        for doc_id, _, text in distractors
        for token in core_tokens
        if token in text
    ]
    check(
        not leaks,
        f"no distractor mentions a chain entity or an entity-question gold (leaks: {leaks[:4]})",
    )

    cities = data._DISTRACTOR_CITIES
    serials = range(data.DISTRACTOR_DOCS * data._DISTRACTOR_COMPANIES_PER_DOC)
    names = {data._company_name(s, cities[s % len(cities)]) for s in serials}
    check(
        len(names) == len(serials),
        "every generated company name is unique (a collision would merge graph nodes "
        "and shrink the graph the distractors exist to grow)",
    )


def test_evidence_merge() -> None:
    print("\nevidence merging")
    left = Evidence(
        entities=[{"entity_name": "A"}],
        relations=[{"src_id": "A", "tgt_id": "B"}],
        chunks=[{"chunk_id": "c1", "content": "x"}],
    )
    right = Evidence(
        entities=[{"entity_name": "A"}, {"entity_name": "C"}],
        relations=[{"src_id": "B", "tgt_id": "A"}, {"src_id": "B", "tgt_id": "C"}],
        chunks=[{"chunk_id": "c1", "content": "x"}, {"chunk_id": "c2", "content": "y"}],
    )
    merged = left.merge(right)
    check(len(merged.entities) == 2, "entities deduplicated by name")
    check(len(merged.relations) == 2, "relations deduplicated ignoring direction")
    check(len(merged.chunks) == 2, "chunks deduplicated by chunk_id")
    check(merged.entity_names() == ["A", "C"], "entity_names preserves insertion order")


def test_kg_to_evidence() -> None:
    print("\nk-hop subgraph serialization")
    kg = KnowledgeGraph(
        nodes=[
            KnowledgeGraphNode(
                id="云枢科技",
                labels=["organization"],
                properties={"description": "总部合肥", "entity_type": "organization"},
            ),
            KnowledgeGraphNode(id="星曜半导体", labels=[], properties={}),
        ],
        edges=[
            KnowledgeGraphEdge(
                id="e1",
                type="采购",
                source="云枢科技",
                target="星曜半导体",
                properties={"description": "采购AI训练芯片", "keywords": "芯片,供应", "weight": 2},
            )
        ],
        is_truncated=False,
    )
    evidence = kg_to_evidence(kg)
    check(len(evidence.entities) == 2, "nodes become entities")
    check(
        evidence.entities[1]["entity_type"] is None and evidence.entities[1]["description"] == "",
        "missing node properties degrade to empty values instead of raising",
    )
    check(len(evidence.relations) == 1, "edges become relations")
    check(
        evidence.relations[0]["src_id"] == "云枢科技"
        and evidence.relations[0]["tgt_id"] == "星曜半导体",
        "edge endpoints map to src_id / tgt_id",
    )
    check(kg_to_evidence(None).entities == [], "None subgraph yields empty evidence")


def test_json_parsing() -> None:
    print("\nplanner JSON parsing")
    check(parse_json_object('{"sufficient": true}') == {"sufficient": True}, "plain JSON")
    check(
        parse_json_object('```json\n{"sufficient": false}\n```') == {"sufficient": False},
        "fenced JSON",
    )
    check(
        parse_json_object('Sure! {"sufficient": true, "reason": "ok"} hope that helps')
        == {"sufficient": True, "reason": "ok"},
        "JSON embedded in prose",
    )
    check(parse_json_object("not json at all") == {}, "unparsable input yields empty dict")
    check(parse_json_object("") == {}, "empty input yields empty dict")


async def test_loop_vs_single_pass() -> None:
    print("\nloop vs single pass on the three-hop question (offline mini graph)")
    item = next(i for i in data.EVAL_SET if i.qid == "Q3")
    retriever = FakeRetriever()
    llm = RuleBasedLLM(
        chains={i.question: i.chain for i in data.EVAL_SET},
        golds={i.question: i.gold for i in data.EVAL_SET},
    )
    agent = MultiHopAgent(retriever, llm, max_hops=3, graph_expand=True)

    single = await retriever.retrieve(item.question)
    single_coverage = data.chain_coverage(single.as_context(), item)

    result = await agent.run(item.question)
    loop_coverage = data.chain_coverage(result.context, item)

    print(f"    single-pass chain coverage = {single_coverage:.2f}")
    print(f"    loop chain coverage        = {loop_coverage:.2f} over {result.hop_count} hops")
    print(f"    loop answer                = {result.answer[:100]}")

    check(single_coverage < 1.0, "one-hop retrieval cannot cover the full chain")
    check(loop_coverage == 1.0, "the loop covers the full chain")
    check(result.hop_count >= 2, "the loop actually took more than one hop")
    check(
        data.score_answer(result.answer, item),
        "the answer derived from the accumulated context contains the gold terms",
    )
    check(result.stopped_reason == "planner_satisfied", "stopped because the planner was satisfied")


async def test_eval_survives_question_failure() -> None:
    """One question failing must not discard the questions already measured.

    Pins the defect a single DeepSeek 402 exposed: the whole sweep aborted and
    every result so far was lost.
    """
    print("\nevaluation survives a per-question failure")
    from .run import evaluate

    items = data.EVAL_SET[:2]
    inner = FakeRetriever()
    llm = RuleBasedLLM(
        chains={i.question: i.chain for i in data.EVAL_SET},
        golds={i.question: i.gold for i in data.EVAL_SET},
    )

    class Exploding:
        """Fails retrieval for the first question only."""

        async def retrieve(self, query, ll_keywords=None, hl_keywords=None, mode="mix"):
            if query == items[0].question:
                raise RuntimeError("simulated provider 402 Insufficient Balance")
            return await inner.retrieve(query, ll_keywords, hl_keywords, mode)

        async def expand(self, seeds, max_depth=2, max_nodes=80):
            return await inner.expand(seeds, max_depth, max_nodes)

    retriever = Exploding()
    outcomes = await evaluate(items, retriever, MultiHopAgent(retriever, llm), None)

    check(len(outcomes) == 2, "both questions produced an outcome")
    check(bool(outcomes[0].error), "the failing question records its error")
    check("402" in outcomes[0].error, "the recorded error keeps the provider's message")
    check(not outcomes[1].error, "the following question still ran to completion")


def test_local_embedding_loads_once() -> None:
    """The local embedder must load its weights exactly once, even under threads.

    This pins the defect that SIGSEGV'd the first HotpotQA index run: LightRAG calls
    the embedding function through a ThreadPoolExecutor (8 workers), and
    `lru_cache` does NOT deduplicate concurrent first calls, so every thread that
    arrived before the cache was populated started its own 2.3GB load -- four
    simultaneous loads and four MPS contexts, then a crash partway through.

    `sentence_transformers` is stubbed so the test stays offline and instant; what
    is under test is the single-flight guard, not the model.
    """
    print("\nlocal embedding single-flight")
    import sys
    import threading
    import types

    import multihop_demo.local_embedding as le

    loads: list[int] = []

    class FakeModel:
        def __init__(self, *args, **kwargs) -> None:
            loads.append(1)

    fake = types.ModuleType("sentence_transformers")
    fake.SentenceTransformer = FakeModel  # type: ignore[attr-defined]

    saved_module = sys.modules.get("sentence_transformers")
    saved_model = le._MODEL
    sys.modules["sentence_transformers"] = fake
    try:
        le._MODEL = None
        barrier = threading.Barrier(8)
        instances: list[int] = []

        def worker() -> None:
            barrier.wait()  # release all eight at once, as the pool does
            instances.append(id(le._model()))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        check(len(loads) == 1, f"weights load exactly once under 8 threads (loaded {len(loads)})")
        check(len(set(instances)) == 1, "all threads share one model instance")
    finally:
        le._MODEL = saved_model
        if saved_module is None:
            sys.modules.pop("sentence_transformers", None)
        else:
            sys.modules["sentence_transformers"] = saved_module


async def run_selftest() -> int:
    print("multihop_demo offline selftest (no API key, no network)")
    test_scoring_helpers()
    test_corpus_integrity()
    test_evidence_merge()
    test_kg_to_evidence()
    test_json_parsing()
    test_local_embedding_loads_once()
    await test_loop_vs_single_pass()
    await test_eval_survives_question_failure()

    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) FAILED:")
        for failure in FAILURES:
            print(f"  - {failure}")
        return 1
    print("\nAll checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run_selftest()))
