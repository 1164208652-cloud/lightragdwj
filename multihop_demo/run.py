"""CLI: index the corpus, ask a single question, or run the three-arm evaluation.

The evaluation deliberately has three arms, because "the loop helps" is not a
useful finding on its own -- the loop bundles two changes and they should be
attributed separately:

    A  native single pass      LightRAG `mix` retrieval, one shot, no expansion
    B  single pass + k-hop     same query, plus `get_knowledge_graph(max_depth)`
    C  full loop               decomposition + iteration + k-hop expansion

If C beats A but B equals C, the win is graph expansion, not decomposition. If
B equals A and C beats both, the win is genuinely the iteration.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field

from . import data
from .config import ConfigError
from .loop import MultiHopAgent
from .retrieval import LightRAGRetriever, Retriever

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Honours WORKING_DIR when set, so the same CLI works inside the deployment
# container (which sets WORKING_DIR=/app/data/rag_storage) and natively against
# the repo's own index. Without this the container would look for
# /app/rag_storage_multihop, which does not exist.
WORKING_DIR = os.getenv("WORKING_DIR") or os.path.join(REPO_ROOT, "rag_storage_multihop")
RESULTS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results.json")


class CountingLLM:
    """Proxy that counts every LLM call, including LightRAG's internal ones.

    LightRAG calls the model itself for keyword extraction and entity extraction,
    so counting only the loop's own calls would understate the baseline badly.
    """

    def __init__(self, func) -> None:
        self.func = func
        self.calls = 0

    def reset(self) -> None:
        self.calls = 0

    async def __call__(
        self,
        prompt: str,
        system_prompt: str | None = None,
        history_messages: list[dict] | None = None,
        **kwargs,
    ) -> str:
        self.calls += 1
        return await self.func(
            prompt,
            system_prompt=system_prompt,
            history_messages=history_messages or [],
            **kwargs,
        )


@dataclass
class Outcome:
    qid: str
    kind: str
    hops_needed: int
    question: str
    a_ok: bool
    b_ok: bool
    c_ok: bool
    a_coverage: float
    b_coverage: float
    c_coverage: float
    a_calls: int
    b_calls: int
    c_calls: int
    a_chars: int
    b_chars: int
    c_chars: int
    a_entities: int
    b_entities: int
    c_entities: int
    a_chunks: int
    b_chunks: int
    c_chunks: int
    a_reach: float
    b_reach: float
    c_reach: float
    c_hops: int
    c_stopped_reason: str
    error: str = ""
    a_answer: str = ""
    b_answer: str = ""
    c_answer: str = ""


@dataclass
class Arm:
    answer: str
    context: str
    calls: int = 0
    chars: int = 0
    hops: int = 0
    stopped_reason: str = ""
    entities: int = 0
    relations: int = 0
    chunks: int = 0
    reached: set[str] = field(default_factory=set)


async def _answer_only(agent: MultiHopAgent, question: str, context: str) -> str:
    return await agent.answer(question, context)


async def arm_a(retriever: Retriever, agent: MultiHopAgent, question: str) -> Arm:
    """Native single pass: exactly what `aquery(mode="mix")` retrieves."""
    evidence = await retriever.retrieve(question)
    context = evidence.as_context(agent.max_context_chars)
    answer = await _answer_only(agent, question, context)
    return Arm(
        answer=answer,
        context=context,
        chars=len(context),
        entities=len(evidence.entities),
        relations=len(evidence.relations),
        chunks=len(evidence.chunks),
        reached=evidence.reached_names(),
    )


async def arm_b(retriever: Retriever, agent: MultiHopAgent, question: str) -> Arm:
    """Single pass plus explicit k-hop subgraph expansion."""
    evidence = await retriever.retrieve(question)
    seeds = evidence.entity_names()[: agent.expand_top_seeds]
    if seeds:
        expanded = await retriever.expand(
            seeds, max_depth=agent.expand_depth, max_nodes=agent.expand_max_nodes
        )
        evidence = evidence.merge(expanded)
    context = evidence.as_context(agent.max_context_chars)
    answer = await _answer_only(agent, question, context)
    return Arm(
        answer=answer,
        context=context,
        chars=len(context),
        entities=len(evidence.entities),
        relations=len(evidence.relations),
        chunks=len(evidence.chunks),
        reached=evidence.reached_names(),
    )


async def arm_c(retriever: Retriever, agent: MultiHopAgent, question: str) -> Arm:
    """The full agentic loop."""
    result = await agent.run(question)
    return Arm(
        answer=result.answer,
        context=result.context,
        chars=len(result.context),
        hops=result.hop_count,
        stopped_reason=result.stopped_reason,
        entities=result.entities,
        relations=result.relations,
        chunks=result.chunks,
        reached=result.reached,
    )


def _reset_calls(counter: CountingLLM | None, agent: MultiHopAgent) -> None:
    if counter is not None:
        counter.reset()
    agent.llm_calls = 0


def _snapshot_calls(counter: CountingLLM | None, agent: MultiHopAgent) -> int:
    return counter.calls if counter is not None else agent.llm_calls


async def run_question(
    item: data.EvalItem,
    retriever: Retriever,
    agent: MultiHopAgent,
    counter: CountingLLM | None,
) -> Outcome:
    """Run all three arms for one question."""
    _reset_calls(counter, agent)
    a = await arm_a(retriever, agent, item.question)
    a.calls = _snapshot_calls(counter, agent)

    _reset_calls(counter, agent)
    b = await arm_b(retriever, agent, item.question)
    b.calls = _snapshot_calls(counter, agent)

    _reset_calls(counter, agent)
    c = await arm_c(retriever, agent, item.question)
    c.calls = _snapshot_calls(counter, agent)

    return Outcome(
        qid=item.qid,
        kind=item.kind,
        hops_needed=item.hops,
        question=item.question,
        a_ok=data.score_answer(a.answer, item),
        b_ok=data.score_answer(b.answer, item),
        c_ok=data.score_answer(c.answer, item),
        a_coverage=data.chain_coverage(a.context, item),
        b_coverage=data.chain_coverage(b.context, item),
        c_coverage=data.chain_coverage(c.context, item),
        a_calls=a.calls,
        b_calls=b.calls,
        c_calls=c.calls,
        a_chars=a.chars,
        b_chars=b.chars,
        c_chars=c.chars,
        a_entities=a.entities,
        b_entities=b.entities,
        c_entities=c.entities,
        a_chunks=a.chunks,
        b_chunks=b.chunks,
        c_chunks=c.chunks,
        a_reach=data.chain_reach(a.reached, item),
        b_reach=data.chain_reach(b.reached, item),
        c_reach=data.chain_reach(c.reached, item),
        c_hops=c.hops,
        c_stopped_reason=c.stopped_reason,
        a_answer=a.answer,
        b_answer=b.answer,
        c_answer=c.answer,
    )


async def evaluate(
    items: list[data.EvalItem],
    retriever: Retriever,
    agent: MultiHopAgent,
    counter: CountingLLM | None,
) -> list[Outcome]:
    """Run every question, surviving a per-question failure.

    A quota error, a timeout or an unparsable planner reply used to abort the run
    and discard the questions already measured -- which is exactly what a single
    402 did to a full sweep. The failure is recorded on the outcome and printed:
    not swallowed, just not allowed to take the rest of the run down with it.
    """
    outcomes: list[Outcome] = []
    for item in items:
        try:
            outcome = await run_question(item, retriever, agent, counter)
        except Exception as exc:  # noqa: BLE001 - recorded below, not swallowed
            outcome = Outcome(
                qid=item.qid,
                kind=item.kind,
                hops_needed=item.hops,
                question=item.question,
                a_ok=False,
                b_ok=False,
                c_ok=False,
                a_coverage=0.0,
                b_coverage=0.0,
                c_coverage=0.0,
                a_calls=0,
                b_calls=0,
                c_calls=0,
                a_chars=0,
                b_chars=0,
                c_chars=0,
                a_entities=0,
                b_entities=0,
                c_entities=0,
                a_chunks=0,
                b_chunks=0,
                c_chunks=0,
                a_reach=0.0,
                b_reach=0.0,
                c_reach=0.0,
                c_hops=0,
                c_stopped_reason="error",
                error=f"{type(exc).__name__}: {str(exc)[:300]}",
            )
        outcomes.append(outcome)
        print(
            f"  {item.qid} hops={item.hops} A={_mark(outcome.a_ok)} "
            f"B={_mark(outcome.b_ok)} C={_mark(outcome.c_ok)} "
            f"(ent {outcome.a_entities}/{outcome.b_entities}/{outcome.c_entities}, "
            f"calls {outcome.a_calls}/{outcome.b_calls}/{outcome.c_calls})"
            + (f"  ERROR: {outcome.error}" if outcome.error else ""),
            flush=True,
        )
    return outcomes


def _write_results(outcomes: list[Outcome]) -> None:
    """Blocking file write, kept off the event loop on purpose."""
    with open(RESULTS_PATH, "w", encoding="utf-8") as handle:
        json.dump([asdict(o) for o in outcomes], handle, ensure_ascii=False, indent=2)


def _mark(flag: bool) -> str:
    return "pass" if flag else "MISS"


def print_report(outcomes: list[Outcome], title: str) -> None:
    print(f"\n## {title}\n")
    header = (
        "| qid | kind | hops | A native | B +k-hop | C loop | ctx cov A/B/C | reach A/B/C | ent A/B/C | chk A/B/C | calls A/B/C | C hops |"
    )
    print(header)
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for o in outcomes:
        # A thematic item has no chain, so chain_reach/chain_coverage are 1.0 by
        # construction. Printing that as a number would read as "perfect
        # retrieval" when the metric does not apply at all.
        chain = o.hops_needed > 0
        coverage = (
            f"{o.a_coverage:.2f}/{o.b_coverage:.2f}/{o.c_coverage:.2f}" if chain else "-"
        )
        reach = f"{o.a_reach:.2f}/{o.b_reach:.2f}/{o.c_reach:.2f}" if chain else "-"
        print(
            f"| {o.qid} | {o.kind} | {o.hops_needed} | {_mark(o.a_ok)} | {_mark(o.b_ok)} | "
            f"{_mark(o.c_ok)} | {coverage} | {reach} | "
            f"{o.a_entities}/{o.b_entities}/{o.c_entities} | "
            f"{o.a_chunks}/{o.b_chunks}/{o.c_chunks} | "
            f"{o.a_calls}/{o.b_calls}/{o.c_calls} | {o.c_hops} ({o.c_stopped_reason}) |"
        )

    def summarize(subset: list[Outcome], label: str, chain_metrics: bool = True) -> None:
        if not subset:
            return

        def rate(key: str) -> float:
            return sum(1 for o in subset if getattr(o, key)) / len(subset)

        def mean(key: str) -> float:
            return sum(getattr(o, key) for o in subset) / len(subset)

        print(
            f"\n{label} (n={len(subset)}): "
            f"accuracy A={rate('a_ok'):.0%} B={rate('b_ok'):.0%} C={rate('c_ok'):.0%} | "
            + (
                f"mean chain coverage A={mean('a_coverage'):.2f} B={mean('b_coverage'):.2f} "
                f"C={mean('c_coverage'):.2f} | "
                f"mean graph reach A={mean('a_reach'):.2f} B={mean('b_reach'):.2f} "
                f"C={mean('c_reach'):.2f} | "
                if chain_metrics
                else ""
            )
            + f"mean entities A={mean('a_entities'):.1f} B={mean('b_entities'):.1f} "
            f"C={mean('c_entities'):.1f} | "
            f"mean chunks A={mean('a_chunks'):.1f} B={mean('b_chunks'):.1f} "
            f"C={mean('c_chunks'):.1f} | "
            f"mean ctx chars A={mean('a_chars'):.0f} B={mean('b_chars'):.0f} "
            f"C={mean('c_chars'):.0f} | "
            f"mean LLM calls A={mean('a_calls'):.1f} B={mean('b_calls'):.1f} "
            f"C={mean('c_calls'):.1f}"
        )

    summarize(outcomes, "All questions")
    summarize([o for o in outcomes if o.hops_needed >= 2], "Multi-hop questions only (hops>=2)")
    summarize(
        [o for o in outcomes if o.hops_needed == 0],
        "Thematic questions only (nothing named)",
        chain_metrics=False,
    )

    errored = [o for o in outcomes if o.error]
    if errored:
        print(
            f"\n{len(errored)} question(s) ERRORED. They are counted as failures in the "
            "numbers above; the cause is printed here so it is never mistaken for a miss:"
        )
        for outcome in errored:
            print(f"  {outcome.qid}: {outcome.error}")


def index_present(path: str) -> bool:
    if not os.path.isdir(path):
        return False
    for _root, _dirs, files in os.walk(path):
        if any(f.endswith((".graphml", ".json")) for f in files):
            return True
    return False


def build_lightrag_stack(
    verbose: bool,
    *,
    top_k: int | None = None,
    chunk_top_k: int | None = None,
    no_cache: bool = False,
    enable_rerank: bool | None = None,
    mode: str | None = None,
):
    from .config import build_llm, build_rag

    counter = CountingLLM(build_llm())
    overrides = {}
    if no_cache:
        # The query-path cache makes per-arm call counts incomparable: without
        # this, arm B's keyword extraction is served from arm A's cache entry and
        # costs nothing, so B looks cheaper than it is.
        overrides["enable_llm_cache"] = False
    rag = build_rag(WORKING_DIR, llm_model_func=counter, **overrides)

    retriever_kwargs = {}
    if top_k is not None:
        retriever_kwargs["top_k"] = top_k
    if chunk_top_k is not None:
        retriever_kwargs["chunk_top_k"] = chunk_top_k
    if enable_rerank is not None:
        retriever_kwargs["enable_rerank"] = enable_rerank
    if mode is not None:
        retriever_kwargs["mode"] = mode
    retriever = LightRAGRetriever(rag, **retriever_kwargs)
    agent = MultiHopAgent(retriever, counter, verbose=verbose)
    return rag, retriever, agent, counter


def build_mock_stack(verbose: bool):
    from .fake import FakeRetriever, RuleBasedLLM

    retriever = FakeRetriever()
    counter = CountingLLM(
        RuleBasedLLM(
            chains={item.question: item.chain for item in data.EVAL_SET},
            golds={item.question: item.gold for item in data.EVAL_SET},
        )
    )
    agent = MultiHopAgent(retriever, counter, verbose=verbose)
    return retriever, agent, counter


async def indexed_document_ids(rag, doc_ids: list[str]) -> set[str]:
    """Which of these documents have a completed extraction anchor.

    Deliberately NOT "does a doc_status row exist". That check lies in two ways:

    * **A crash leaves the rows behind.** A SIGSEGV partway through a 120-document
      index left 3 documents chunked and all 120 rows marked processed. The next
      run reported "all 120 paragraphs already indexed", skipped indexing, and
      evaluated against a 10-node graph -- every question scored MISS, with no
      error anywhere. `full_entities` is written only after extraction and merge
      complete, so it is evidence that the work happened rather than that it was
      scheduled.
    * **A FAILED row is present but is not an index.** LightRAG records rejected
      duplicates as status=FAILED (`pipeline.py:1476`), which is how the corpus
      accumulated 122 "failed documents" in the first place.

    Accepted residue: a document that legitimately extracts zero entities would
    have no anchor and be re-submitted, which LightRAG would then record as a
    duplicate FAILED row. Nothing in either corpus does that, and the alternative
    -- trusting doc_status -- is the failure this function exists to prevent.
    """
    rows = await rag.full_entities.get_by_ids(doc_ids)
    return {doc_id for doc_id, row in zip(doc_ids, rows) if row}


async def missing_document_indexes(rag, doc_ids: list[str]) -> list[int]:
    """Indexes of corpus documents whose extraction did not actually complete.

    LightRAG does NOT silently skip a re-submitted document. It writes a
    status=FAILED row with ``metadata.is_duplicate=true`` for every rejected
    duplicate (`pipeline.py:1476`), which the WebUI then reports as a failed
    upload. Submitting the whole corpus on every run is therefore a defect, not a
    harmless idempotent call: three A/B runs produced 114 such rows, which is the
    "122 failed" a user sees. Only submit what is missing.

    Doc ids are passed through explicitly, so this also depends on LightRAG's
    order-preserving ``get_by_ids`` contract (None for a missing id).
    """
    indexed = await indexed_document_ids(rag, doc_ids)
    return [index for index, doc_id in enumerate(doc_ids) if doc_id not in indexed]


async def submit_missing_documents(rag, *, label: str) -> int:
    """Insert only the corpus documents that are absent. Returns how many."""
    missing = await missing_document_indexes(rag, data.corpus_ids())
    total = len(data.DOCUMENTS)
    if not missing:
        print(f"{label}: all {total} documents are already indexed; nothing submitted.")
        return 0
    print(
        f"{label}: submitting {len(missing)} of {total} document(s); already-present "
        "ones are skipped instead of being re-submitted as duplicates ...",
        flush=True,
    )
    await rag.ainsert(
        [data.corpus_texts()[i] for i in missing],
        ids=[data.corpus_ids()[i] for i in missing],
        file_paths=[data.corpus_paths()[i] for i in missing],
    )
    return len(missing)


async def cmd_index(args) -> int:
    if args.mock:
        print("--mock has nothing to index; the mock retriever reads data.py directly.")
        return 0
    from .config import build_rag  # noqa: F401  (import error surfaces here)

    rag, _retriever, _agent, _counter = build_lightrag_stack(args.verbose)
    await rag.initialize_storages()
    try:
        # Only the missing documents are submitted -- see
        # missing_document_indexes() for why re-submitting the rest is harmful
        # rather than merely wasteful.
        #
        # Note what this gives up: LightRAG's duplicate detection also covers
        # content changes (a known filename whose content differs is rejected as
        # duplicate_kind="filename"). Since a re-submission cannot update a
        # document, editing a document's text means deleting it first, then
        # indexing again -- there is no in-place update path through insert.
        await submit_missing_documents(rag, label="index")
    finally:
        await rag.finalize_storages()
    return 0


async def cmd_ask(args) -> int:
    question = args.question
    item = next((i for i in data.EVAL_SET if i.question == question), None)

    if args.mock:
        retriever, agent, counter = build_mock_stack(args.verbose)
        rag = None
    else:
        rag, retriever, agent, counter = build_lightrag_stack(
            args.verbose,
            top_k=args.top_k,
            chunk_top_k=args.chunk_top_k,
            no_cache=args.no_cache,
            enable_rerank=args.rerank,
            mode=args.mode,
        )
        await rag.initialize_storages()
        if not index_present(WORKING_DIR):
            print("No index found. Run `python -m multihop_demo.run index` first.")
            await rag.finalize_storages()
            return 1

    try:
        counter.reset()
        a = await arm_a(retriever, agent, question)
        counter.reset()
        b = await arm_b(retriever, agent, question)
        counter.reset()
        c = await arm_c(retriever, agent, question)

        print(f"\nQuestion: {question}\n")
        for label, arm in (("A native single pass", a), ("B single pass + k-hop", b), ("C agentic loop", c)):
            print(f"--- {label} ---")
            print(arm.answer or "(empty)")
            if item is not None:
                print(
                    f"  [ok={data.score_answer(arm.answer, item)} "
                    f"chain_coverage={data.chain_coverage(arm.context, item):.2f}]"
                )
            print()
        if c.hops:
            print(f"C used {c.hops} hop(s), stopped_reason={c.stopped_reason}")
    finally:
        if rag is not None:
            await rag.finalize_storages()
    return 0


async def cmd_eval(args) -> int:
    if args.mock:
        retriever, agent, counter = build_mock_stack(args.verbose)
        rag = None
        title = "Offline mock (no API): FakeRetriever + RuleBasedLLM"
    else:
        rag, retriever, agent, counter = build_lightrag_stack(
            args.verbose,
            top_k=args.top_k,
            chunk_top_k=args.chunk_top_k,
            no_cache=args.no_cache,
            enable_rerank=args.rerank,
            mode=args.mode,
        )
        await rag.initialize_storages()
        # Only the missing documents are submitted; see missing_document_indexes().
        await submit_missing_documents(rag, label="eval")
        graph_entities = len(await rag.get_graph_labels())
        title = (
            f"LightRAG {WORKING_DIR} (mode=mix, top_k={retriever.top_k}, "
            f"chunk_top_k={retriever.chunk_top_k}, rerank={retriever.enable_rerank}, "
            f"graph entities={graph_entities})"
        )

    try:
        print(f"\nRunning {len(data.EVAL_SET)} questions x 3 arms ...")
        outcomes = await evaluate(data.EVAL_SET, retriever, agent, counter)
    finally:
        if rag is not None:
            await rag.finalize_storages()

    print_report(outcomes, title)
    await asyncio.to_thread(_write_results, outcomes)
    print(f"\nRaw results written to {RESULTS_PATH}")
    return 0


def _mask_secret(value: str) -> str:
    """Show that a key is present without printing it."""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-4:]} (len={len(value)})"


# Values a run cannot proceed without. EMBEDDING_API_KEY / EMBEDDING_BASE_URL are
# absent from this set on purpose: both fall back to the LLM values.
REQUIRED_SETTINGS = (
    "LLM_MODEL",
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "EMBEDDING_MODEL",
    "EMBEDDING_DIM",
)


def _describe_config() -> list[str]:
    """Print the resolved settings (keys masked) and return the blocking problems."""
    shown = REQUIRED_SETTINGS + (
        "LLM_TIMEOUT",
        "EMBEDDING_BASE_URL",
        "EMBEDDING_API_KEY",
        "EMBEDDING_MAX_TOKENS",
        "EMBEDDING_BATCH_NUM",
    )
    problems: list[str] = []
    for name in shown:
        value = os.getenv(name)
        if value:
            display = _mask_secret(value) if "KEY" in name else value
        else:
            required = name in REQUIRED_SETTINGS
            if required:
                problems.append(f"{name} is not set")
            display = "(not set)" + ("" if required else "  [optional, falls back to LLM_*]")
        print(f"  {name:<22} {display}")

    # The key fallback is only sound when both endpoints are the same provider.
    # With a chat-only provider plus a separate embedding provider it would send
    # the chat key to the embedding host, which answers 401.
    llm_base = (os.getenv("LLM_BASE_URL") or "").rstrip("/")
    embedding_base = (os.getenv("EMBEDDING_BASE_URL") or llm_base).rstrip("/")
    if not os.getenv("EMBEDDING_API_KEY") and embedding_base != llm_base:
        problems.append(
            "EMBEDDING_API_KEY is not set, but embeddings go to a different provider "
            f"({embedding_base}) than chat ({llm_base}), so the LLM_API_KEY fallback "
            "would be sent to the wrong host and rejected"
        )
    return problems


async def cmd_check(args) -> int:
    """Preflight the two endpoints before paying for an index run.

    A wrong key, a retired model name or a dimension mismatch otherwise surfaces
    halfway through ingestion, after the extraction calls have already been billed.
    """
    from .config import build_embedding_func, build_llm

    print("Resolved configuration (from .env at the repository root):\n")
    problems = _describe_config()
    if problems:
        print(f"\n{len(problems)} blocking configuration problem(s):")
        for problem in problems:
            print(f"  - {problem}")
        print("\nEdit .env and re-run `check`. Keys are never needed in chat.")
        return 1

    llm = build_llm()
    embedding_func = build_embedding_func()

    # This command exists to turn bad configuration into a readable message, so a
    # broad catch is the point rather than a shortcut.
    try:
        print("\n[1/2] chat endpoint ...")
        started = time.monotonic()
        reply = await llm("Reply with exactly: OK", system_prompt="You are a connectivity test.")
        print(f"  answered in {time.monotonic() - started:.1f}s: {str(reply).strip()[:80]!r}")
    except Exception as exc:  # noqa: BLE001 - preflight reports, it does not raise
        print(f"  FAILED: {type(exc).__name__}: {exc}")
        print("\n  Check LLM_MODEL / LLM_BASE_URL / LLM_API_KEY. Note that DeepSeek's")
        print("  current model names are `deepseek-flash` and `deepseek-v4-pro`;")
        print("  `deepseek-chat` is no longer listed in the docs.")
        return 1

    try:
        print("\n[2/2] embedding endpoint ...")
        started = time.monotonic()
        vectors = await embedding_func(["连通性测试 connectivity test"])
        elapsed = time.monotonic() - started
        shape = getattr(vectors, "shape", None)
        print(f"  answered in {elapsed:.1f}s: shape={shape}")
        expected = embedding_func.embedding_dim
        if shape is None or shape[-1] != expected:
            print(f"  MISMATCH: EMBEDDING_DIM={expected} but the endpoint returned {shape}.")
            print("  Set EMBEDDING_DIM to the model's real output dimension.")
            return 1
    except Exception as exc:  # noqa: BLE001 - preflight reports, it does not raise
        print(f"  FAILED: {type(exc).__name__}: {exc}")
        print("\n  Check EMBEDDING_MODEL / EMBEDDING_BASE_URL / EMBEDDING_API_KEY / EMBEDDING_DIM.")
        print("  Remember a chat-only provider exposes no embeddings endpoint at all.")
        return 1

    print("\nBoth endpoints answered. Safe to run: index")
    return 0


async def cmd_probe(args) -> int:
    """Measure whether the questions require more than one retrieval step at all.

    Queries the entity vector index with each question directly, before any graph
    traversal, and reports how much of the intended chain is already matched. This
    is the measurement that explains three saturated fixtures in a row: when the
    question's own wording retrieves the chain, no loop can help, and a high
    direct-hit ratio means the question cannot test multi-hop retrieval.
    """
    if args.mock:
        print("--mock has no vector index to probe; the fake retriever matches names literally.")
        return 1

    rag, retriever, _agent, _counter = build_lightrag_stack(
        args.verbose,
        top_k=args.top_k,
        chunk_top_k=args.chunk_top_k,
        enable_rerank=args.rerank,
    )
    await rag.initialize_storages()
    try:
        top_k = retriever.top_k
        graph_entities = len(await rag.get_graph_labels())
        print(
            f"Direct entity-vector hits per question (top_k={top_k} of {graph_entities} graph "
            "entities, before the one-hop sweep).\n"
        )
        ratios: list[float] = []
        for item in data.EVAL_SET:
            if not item.chain:
                print(
                    f"  {item.qid} ({item.kind}): no entity chain -- this probe measures\n"
                    "      chain reach, which does not apply. Use `tune`, whose table has a\n"
                    "      thematic-context column, or ask it in the WebUI."
                )
                continue
            hits = await rag.entities_vdb.query(item.question, top_k=top_k)
            names = [hit.get("entity_name") for hit in hits]
            direct = 0
            lines: list[str] = []
            for name in item.chain:
                rank = names.index(name) + 1 if name in names else None
                direct += 1 if rank else 0
                lines.append(f"      {name:<16} {'rank ' + str(rank) if rank else 'NOT a direct hit'}")
            ratio = direct / len(item.chain) if item.chain else 1.0
            ratios.append(ratio)
            print(f"  {item.qid} (labelled depth {item.hops}): {direct}/{len(item.chain)} chain entities are direct hits")
            print("\n".join(lines))

        mean_ratio = sum(ratios) / len(ratios) if ratios else 0.0
        print(
            f"\nMean direct-hit ratio: {mean_ratio:.2f}\n"
            "Read it as: how much of the chain the question retrieves by itself. A question\n"
            "can only exercise multi-hop retrieval where this is LOW. Where it is high, the\n"
            "native single pass already has the evidence, and the loop adds only cost."
        )
    finally:
        await rag.finalize_storages()
    return 0


async def cmd_prune(args) -> int:
    """Delete duplicate-rejection records left behind by repeated insertion.

    LightRAG files every rejected duplicate as status=FAILED with
    ``metadata.is_duplicate=true``. Those rows carry no graph or vector
    attribution: ``chunks_list`` is empty and they were never enqueued into
    ``full_docs`` -- which is also exactly why the pipeline's manual retry skips
    them and logs "reset 0 FAILED document(s)" instead of retrying. Deleting the
    doc_status row is therefore safe and loses nothing, and it stops the WebUI
    reporting a wall of failures that are really one repeated submission.
    """
    from lightrag.base import DocStatus

    rag, _retriever, _agent, _counter = build_lightrag_stack(args.verbose)
    await rag.initialize_storages()
    try:
        failed = await rag.doc_status.get_docs_by_statuses([DocStatus.FAILED]) or {}
        duplicates: list[str] = []
        others: list[str] = []
        for doc_id, record in failed.items():
            metadata = getattr(record, "metadata", None)
            if metadata is None and isinstance(record, dict):
                metadata = record.get("metadata")
            if isinstance(metadata, dict) and metadata.get("is_duplicate"):
                duplicates.append(doc_id)
            else:
                others.append(doc_id)

        print(
            f"FAILED records: {len(failed)} "
            f"(duplicate rejections: {len(duplicates)}, other: {len(others)})"
        )
        if others:
            print(f"  leaving {len(others)} non-duplicate failure(s) untouched: {others[:5]}")
        if not duplicates:
            print("Nothing to prune.")
            return 0
        if args.dry_run:
            print(f"--dry-run: would delete {len(duplicates)} record(s).")
            return 0

        await rag.doc_status.delete(duplicates)
        # Required, and easy to miss: `delete` is deferred-commit by design
        # (json_doc_status_impl.py:557 -- "Persistence happens at the next
        # index_done_callback"), and finalize_storages() does not flush
        # doc_status. Without this line the command reports success having
        # changed nothing on disk, and the records return on the next restart.
        await rag.doc_status.index_done_callback()
        remaining = await rag.doc_status.get_docs_by_statuses([DocStatus.FAILED]) or {}
        print(f"Deleted {len(duplicates)} duplicate record(s); FAILED remaining: {len(remaining)}")
        if remaining:
            print(f"  remaining FAILED ids: {list(remaining)[:5]}")
    finally:
        await rag.finalize_storages()
    return 0


async def cmd_verify_embedding(args) -> int:
    """Compare the configured embedding endpoint against the vectors on disk.

    LightRAG refuses to attach to a vector container whose recorded model or
    dimension differs (``kg/vector_space.py``), which catches a *renamed* model
    loudly. It cannot catch the case an intranet migration actually runs into: a
    local server exposing the SAME model name with different weights, different
    pooling, or a quantized precision. That passes the name check and degrades
    retrieval with no error anywhere.

    This re-embeds each record's own stored ``content`` and compares the result
    against the vector stored beside it, so it needs nothing but the index file
    and the embedding endpoint -- no LLM, and no access to whoever built the
    index. It is the offline check for "can we keep the shipped index?".
    """
    import base64
    import zlib

    import numpy as np

    from .config import build_embedding_func

    vdb_path = os.path.join(WORKING_DIR, "vdb_entities.json")
    if not os.path.exists(vdb_path):
        print(f"no vector store at {vdb_path}; nothing to verify")
        return 1

    with await asyncio.to_thread(open, vdb_path, encoding="utf-8") as handle:
        payload = json.loads(await asyncio.to_thread(handle.read))
    marker = payload.get("additional_data") or {}
    stored_model = marker.get("lightrag_embedding_model")
    stored_dim = marker.get("lightrag_embedding_dim")

    embedding_func = build_embedding_func()
    print("Embedding-space check")
    print(f"  recorded in index : model={stored_model!r} dim={stored_dim}")
    print(
        f"  configured now    : model={embedding_func.model_name!r} "
        f"dim={embedding_func.embedding_dim}"
    )
    if (
        stored_model
        and embedding_func.model_name
        and stored_model != embedding_func.model_name
    ):
        print(
            "\n  NOTE: the names differ, so LightRAG will refuse to attach and raise\n"
            "  VectorSpaceMismatchError. Serve the local model under the identical name,\n"
            "  or rewrite the marker in vdb_*.json (see README-OFFLINE.md). A name-only\n"
            "  difference is not itself proof of incompatibility -- that is what the\n"
            "  numbers below measure."
        )

    records = [
        record
        for record in payload.get("data", [])
        if record.get("content") and record.get("vector")
    ]
    if not records:
        print("  no records carry both content and vector; cannot compare")
        return 1

    step = max(1, len(records) // max(1, args.sample))
    sample = records[::step][: args.sample]

    stored = np.array(
        [
            np.frombuffer(
                zlib.decompress(base64.b64decode(record["vector"])), dtype=np.float16
            ).astype(np.float32)
            for record in sample
        ]
    )
    texts = [record["content"] for record in sample]

    batch = max(1, int(os.getenv("EMBEDDING_BATCH_NUM", "10") or 10))
    chunks = []
    for start in range(0, len(texts), batch):
        chunks.append(np.asarray(await embedding_func(texts[start : start + batch])))
    fresh = np.vstack(chunks) if len(chunks) > 1 else chunks[0]

    if fresh.shape != stored.shape:
        print(
            f"\n  MISMATCH: index holds {stored.shape}, the endpoint returned "
            f"{fresh.shape}. Set EMBEDDING_DIM to the model's real width."
        )
        return 1

    cosine = (stored * fresh).sum(axis=1) / (
        np.linalg.norm(stored, axis=1) * np.linalg.norm(fresh, axis=1)
    )
    mean = float(cosine.mean())
    print(f"\n  compared {len(sample)} record(s) of {len(records)} on identical input text")
    print(
        f"  cosine  mean={mean:.5f}  min={cosine.min():.5f}  max={cosine.max():.5f}  "
        f">=0.99: {int((cosine >= 0.99).sum())}/{len(cosine)}"
    )

    if mean >= 0.99:
        print("\n  VERDICT: same embedding space. The existing index is reusable.")
        return 0
    if mean >= 0.95:
        print(
            "\n  VERDICT: same space, but not identical -- a different runtime or a\n"
            "  quantized build. Usually workable; confirm with `probe`, which checks\n"
            "  whether the chain entities are still retrieved."
        )
        return 0
    print(
        "\n  VERDICT: incompatible. These vectors are not in the index's space, so the\n"
        "  index must be rebuilt with this model."
    )
    return 1


# Retrieval configurations to compare. Every one of these is reachable from the
# server's environment variables (TOP_K / CHUNK_TOP_K / MAX_ENTITY_TOKENS /
# MAX_RELATION_TOKENS / COSINE_THRESHOLD), which is what makes the sweep
# actionable rather than academic.
#
# The first entry mirrors the current server defaults, so it doubles as the
# baseline the others must not lose retrieval completeness against.
TUNE_GRID: list[tuple[str, dict]] = [
    ("mix k40 cos0.20 (pre-tuning)", {"mode": "mix", "top_k": 40, "chunk_top_k": 20, "cosine": 0.20}),
    ("mix k20 cos0.20", {"mode": "mix", "top_k": 20, "chunk_top_k": 20, "cosine": 0.20}),
    ("mix k10 cos0.20 (deployed)", {"mode": "mix", "top_k": 10, "chunk_top_k": 10, "cosine": 0.20}),
    ("mix k10 cos0.40", {"mode": "mix", "top_k": 10, "chunk_top_k": 10, "cosine": 0.40}),
    ("mix k10 cos0.55", {"mode": "mix", "top_k": 10, "chunk_top_k": 10, "cosine": 0.55}),
    (
        "mix k10 + token caps",
        {
            "mode": "mix",
            "top_k": 10,
            "chunk_top_k": 10,
            "cosine": 0.20,
            "max_entity_tokens": 1500,
            "max_relation_tokens": 2000,
        },
    ),
    ("local k10", {"mode": "local", "top_k": 10, "chunk_top_k": 10, "cosine": 0.20}),
    ("hybrid k10", {"mode": "hybrid", "top_k": 10, "chunk_top_k": 10, "cosine": 0.20}),
    ("global k10", {"mode": "global", "top_k": 10, "chunk_top_k": 10, "cosine": 0.20}),
    ("mix k5 cos0.20", {"mode": "mix", "top_k": 5, "chunk_top_k": 5, "cosine": 0.20}),
    # --- width pruning (see prune.py) -----------------------------------------
    # The question these answer: the one-hop sweep takes every incident edge with
    # no cap, so a boilerplate hub contributes dozens of irrelevant edges. Does
    # pruning them keep `reach` while cutting context -- and if so, does it make a
    # LARGE top_k affordable again? That second question is the interesting one:
    # top_k=40 currently costs 5x the context of top_k=10 for no accuracy gain, but
    # it also retrieves more of the chain. Pruning is what could separate those.
    (
        "mix k10 + cap5",
        {"mode": "mix", "top_k": 10, "chunk_top_k": 10, "cosine": 0.20,
         "prune": {"per_seed_cap": 5}},
    ),
    (
        "mix k10 + wide30",
        {"mode": "mix", "top_k": 10, "chunk_top_k": 10, "cosine": 0.20,
         "prune": {"require_wide": True, "wide_k": 30}},
    ),
    (
        "mix k10 + cap5 + wide30",
        {"mode": "mix", "top_k": 10, "chunk_top_k": 10, "cosine": 0.20,
         "prune": {"require_wide": True, "wide_k": 30, "per_seed_cap": 5}},
    ),
    (
        "mix k40 + cap5 + wide120",
        {"mode": "mix", "top_k": 40, "chunk_top_k": 20, "cosine": 0.20,
         "prune": {"require_wide": True, "wide_k": 120, "per_seed_cap": 5}},
    ),
    (
        "mix k40 + cap12 + wide120",
        {"mode": "mix", "top_k": 40, "chunk_top_k": 20, "cosine": 0.20,
         "prune": {"require_wide": True, "wide_k": 120, "per_seed_cap": 12}},
    ),
    # k20 is the frontier winner on reach-per-char, so the prune has to be measured
    # ON it rather than only on the two extremes. The composed row also carries the
    # token caps, because the three width levers are independent and stack.
    (
        "mix k20 + cap5 + wide60",
        {"mode": "mix", "top_k": 20, "chunk_top_k": 20, "cosine": 0.20,
         "prune": {"require_wide": True, "wide_k": 60, "per_seed_cap": 5}},
    ),
    (
        "mix k20 + cap8 + wide60",
        {"mode": "mix", "top_k": 20, "chunk_top_k": 20, "cosine": 0.20,
         "prune": {"require_wide": True, "wide_k": 60, "per_seed_cap": 8}},
    ),
    (
        "mix k20 + cap8 + wide60 + tok",
        {"mode": "mix", "top_k": 20, "chunk_top_k": 20, "cosine": 0.20,
         "max_entity_tokens": 3000, "max_relation_tokens": 4000,
         "prune": {"require_wide": True, "wide_k": 60, "per_seed_cap": 8}},
    ),
    # The rows above hold chunk_top_k at 20 while the deployed configuration uses
    # 10, which confounds the comparison: chunks are ~1000 chars each and rerank is
    # off, so doubling chunk_top_k adds ~10 000 chars on its own. These two isolate
    # the entity-side gain, which is the part of the k20 reach that pruning makes
    # affordable.
    (
        "mix k20 + chk10 + cap8 + wide60",
        {"mode": "mix", "top_k": 20, "chunk_top_k": 10, "cosine": 0.20,
         "prune": {"require_wide": True, "wide_k": 60, "per_seed_cap": 8}},
    ),
    (
        "mix k20 + chk10 + cap8 + wide60 + tok",
        {"mode": "mix", "top_k": 20, "chunk_top_k": 10, "cosine": 0.20,
         "max_entity_tokens": 3000, "max_relation_tokens": 4000,
         "prune": {"require_wide": True, "wide_k": 60, "per_seed_cap": 8}},
    ),
    # The two rows below are the same configuration WITHOUT pruning. They are what
    # separates "reachable by editing .env" from "requires a code change": the
    # server can be given top_k / chunk_top_k / token caps today, but the prune
    # lives in the caller's retrieval path, not in LightRAG's query flow.
    (
        "mix k20 + chk10 (no prune)",
        {"mode": "mix", "top_k": 20, "chunk_top_k": 10, "cosine": 0.20},
    ),
    (
        "mix k20 + chk10 + tok (no prune)",
        {"mode": "mix", "top_k": 20, "chunk_top_k": 10, "cosine": 0.20,
         "max_entity_tokens": 3000, "max_relation_tokens": 4000},
    ),
]

# Set on the vector storages, not on QueryParam: the similarity cut is a storage
# property, so the sweep pokes it directly and restores it afterwards.
_COSINE_STORES = ("entities_vdb", "relationships_vdb", "chunks_vdb")


async def cmd_tune(args) -> int:
    """Sweep retrieval configurations and report the cost/quality trade-off.

    Costs no generation tokens by construction: `aquery_data` stops before the
    answering model is called, and the query keywords are extracted ONCE per
    question and then injected into every configuration, so the keyword-extraction
    call is not repeated either. What remains is embedding the query, which is
    cents.

    The metric that matters is `reach` -- the fraction of each question's intended
    entity chain that retrieval actually returned as a graph element. Accuracy is
    a poor discriminator here (the corpus saturates at 100% for every
    configuration, as measured earlier), so the question this answers is: which
    configuration holds reach at the baseline's level while shrinking context and
    fan-out the most.
    """
    from lightrag import QueryParam

    from .prune import (
        capture_vdb_calls,
        prune_evidence,
        relation_scores,
        wide_entity_set,
    )
    from .retrieval import Evidence

    rag, _retriever, _agent, _counter = build_lightrag_stack(
        args.verbose, top_k=args.top_k, chunk_top_k=args.chunk_top_k
    )
    await rag.initialize_storages()

    original_cosine = {
        name: getattr(getattr(rag, name, None), "cosine_better_than_threshold", None)
        for name in _COSINE_STORES
    }
    try:
        graph_entities = len(await rag.get_graph_labels())
        print(f"Sweeping {len(TUNE_GRID)} configurations over {len(data.EVAL_SET)} questions")
        print(f"graph entities={graph_entities}; generation model is never called\n")

        print("Extracting query keywords once (1 LLM call per question) ...")
        keywords: dict[str, tuple[list[str], list[str]]] = {}
        for item in data.EVAL_SET:
            result = await rag.aquery_data(item.question, param=QueryParam(mode="mix"))
            payload = ((result or {}).get("metadata") or {}).get("keywords") or {}
            keywords[item.qid] = (
                list(payload.get("low_level") or []),
                list(payload.get("high_level") or []),
            )
        print(f"  {sum(len(k[0]) + len(k[1]) for k in keywords.values())} keywords cached\n")

        rows: list[dict] = []
        for label, config in TUNE_GRID:
            for store_name in _COSINE_STORES:
                store = getattr(rag, store_name, None)
                if store is not None and hasattr(store, "cosine_better_than_threshold"):
                    store.cosine_better_than_threshold = config["cosine"]

            totals = {
                "entities": 0,
                "relations": 0,
                "chunks": 0,
                "chars": 0,
                "thematic_chars": 0,
                "reach": 0.0,
            }
            chain_count = 0
            seconds = 0.0
            for item in data.EVAL_SET:
                low, high = keywords[item.qid]
                param = QueryParam(
                    mode=config["mode"],
                    ll_keywords=low,
                    hl_keywords=high,
                    top_k=config["top_k"],
                    chunk_top_k=config["chunk_top_k"],
                    max_entity_tokens=config.get("max_entity_tokens", 6000),
                    max_relation_tokens=config.get("max_relation_tokens", 8000),
                    max_total_tokens=config.get("max_total_tokens", 30000),
                    enable_rerank=config.get("rerank", True),
                )
                started = time.monotonic()
                async with capture_vdb_calls(rag) as captured:
                    result = await rag.aquery_data(item.question, param=param)
                seconds += time.monotonic() - started

                payload = (result or {}).get("data") or {}
                evidence = Evidence(
                    entities=list(payload.get("entities") or []),
                    relations=list(payload.get("relationships") or []),
                    chunks=list(payload.get("chunks") or []),
                )

                spec = config.get("prune")
                if spec:
                    # Seeds, the widened candidate set and the relation ordering all
                    # come from the strings retrieval actually used (see prune.py),
                    # so the prune is compared against its own retrieval, not against
                    # a reconstruction of it.
                    wide = await wide_entity_set(
                        rag, captured.entity_query, spec.get("wide_k", 3 * config["top_k"])
                    )
                    scores = await relation_scores(
                        rag, captured.relation_query, spec.get("score_k", 400)
                    )
                    evidence = prune_evidence(
                        evidence,
                        seeds=set(captured.entity_hits),
                        wide=wide,
                        rel_seeds=set(captured.relation_hits),
                        scores=scores,
                        per_seed_cap=spec.get("per_seed_cap"),
                        require_wide=spec.get("require_wide", False),
                    )

                size = len(evidence.as_context())
                totals["entities"] += len(evidence.entities)
                totals["relations"] += len(evidence.relations)
                totals["chunks"] += len(evidence.chunks)
                totals["chars"] += size
                if item.chain:
                    # Chain metrics only mean something where a chain exists.
                    totals["reach"] += data.chain_reach(evidence.reached_names(), item)
                    chain_count += 1
                else:
                    # The query type a boilerplate hub blows up on, so it gets its
                    # own column instead of being averaged away.
                    totals["thematic_chars"] += size

            count = len(data.EVAL_SET)
            thematic_count = max(1, count - chain_count)
            rows.append(
                {
                    "label": label,
                    "reach": totals["reach"] / max(1, chain_count),
                    "entities": totals["entities"] / count,
                    "relations": totals["relations"] / count,
                    "chunks": totals["chunks"] / count,
                    "chars": totals["chars"] / count,
                    "thematic_chars": totals["thematic_chars"] / thematic_count,
                    # Of the entities retrieved, how many were on the chain? Low
                    # focus is the signature of over-fetching.
                    "focus": (totals["reach"] / max(1, chain_count))
                    / max(1.0, totals["entities"] / count),
                    "ms": 1000 * seconds / count,
                }
            )
            print(f"  done: {label}")
    finally:
        for store_name, value in original_cosine.items():
            store = getattr(rag, store_name, None)
            if store is not None and value is not None:
                store.cosine_better_than_threshold = value
        await rag.finalize_storages()

    # Captured before sorting: rows[0] is the current server config by construction.
    baseline_row = rows[0]
    baseline = baseline_row["reach"]
    rows.sort(key=lambda row: row["chars"])

    print(
        "\n| config | reach | ent | rel | chk | chars | chars(thematic) | focus | ms/query |"
        "\n|---|---|---|---|---|---|---|---|---|"
    )
    for row in rows:
        flag = "" if row["reach"] >= baseline - 1e-9 else " DROP"
        print(
            f"| {row['label']} | {row['reach']:.2f}{flag} | {row['entities']:.1f} | "
            f"{row['relations']:.1f} | {row['chunks']:.1f} | {row['chars']:.0f} | "
            f"{row['thematic_chars']:.0f} | {row['focus']:.3f} | {row['ms']:.0f} |"
        )

    print(
        f"\n  baseline = {baseline_row['label']}: reach {baseline:.2f}, "
        f"{baseline_row['entities']:.1f} entities, {baseline_row['chars']:.0f} chars"
    )
    print("  focus = chain elements reached / entities retrieved; low focus is the")
    print("  signature of over-fetching. 'DROP' marks a config that lost retrieval")
    print("  completeness -- it saved context by missing evidence, not by being precise.")

    viable = [row for row in rows if row["reach"] >= baseline - 1e-9]
    if viable:
        best = viable[0]
        print(
            f"\n  Smallest context at full reach: {best['label']} -- "
            f"{best['chars']:.0f} chars, {best['entities']:.1f} entities, "
            f"{best['ms']:.0f} ms/query"
        )
        if best["label"] != baseline_row["label"]:
            print(
                f"  = {best['chars'] / max(1.0, baseline_row['chars']):.0%} of the baseline "
                f"context, {best['entities'] / max(1.0, baseline_row['entities']):.0%} of its "
                f"entities, {best['chunks'] / max(1.0, baseline_row['chunks']):.0%} of its chunks"
            )
    print(
        "\n  Validate the winner with a full `eval` (which DOES call the answering model)\n"
        "  before changing the server: retrieval metrics cannot see a broken answer."
    )
    return 0


# Names that carry no retrievable meaning: a bare year, a bare number, a date, or
# a count phrase the extractor lifted out of templated text ("1个经营网点").
# Measured on this corpus these are only ~7% of the graph, so pattern junk is NOT
# the main quality problem -- hubs are, which is why --top-hubs is reported too.
_JUNK_PATTERNS: tuple[str, ...] = (
    r"\d{4}",
    r"\d{4}年",
    r"\d+",
    r"\d+个\S{0,6}",
    r"\d+年\d+月\S*",
)


async def cmd_clean_graph(args) -> int:
    """Surface, and optionally remove, graph elements that cost retrieval precision.

    Two different liabilities, reported separately because they need different
    judgement:

    * **Hubs.** An entity with degree 50 drags 50 neighbours into the context on
      every one-hop sweep. On this corpus the top hubs are not important concepts
      at all -- they are phrases repeated by a document template
      ("华南联运仓储", "运输服务合同"), i.e. boilerplate that became a hub. This is
      the dominant cause of the measured over-fetch, and the transferable lesson
      for a real corpus: repetitive boilerplate (contract clauses, "XX部/XX中心"
      org phrases) silently becomes the retrieval bottleneck.
    * **Pattern junk.** Bare years, bare numbers, count phrases. Harmless
      individually, but they occupy `top_k` slots.

    A hub is not junk by definition -- deleting one is a judgement call, so nothing
    is removed unless it is named explicitly with --delete or matched by
    --auto-junk. Defaults to a dry run.
    """
    rag, _retriever, _agent, _counter = build_lightrag_stack(args.verbose)
    await rag.initialize_storages()
    try:
        graph = rag.chunk_entity_relation_graph
        labels = list(await rag.get_graph_labels())
        degrees = await graph.node_degrees_batch(labels)
        ranked = sorted(((degrees.get(name, 0), name) for name in labels), reverse=True)

        print(f"graph: {len(labels)} entities\n")
        print(f"  top {args.top_hubs} by degree -- each one adds its whole neighbourhood")
        print("  to every one-hop sweep, which is where the over-fetch comes from:")
        for degree, name in ranked[: args.top_hubs]:
            print(f"    {degree:>5}  {name}")

        junk = [
            (degree, name)
            for degree, name in ranked
            if any(re.fullmatch(pattern, str(name)) for pattern in _JUNK_PATTERNS)
        ]
        print(f"\n  pattern-matched junk: {len(junk)} entities")
        for degree, name in junk[:8]:
            print(f"    {degree:>5}  {name}")

        explicit = [name.strip() for name in (args.delete or "").split(",") if name.strip()]
        targets = list(explicit)
        if args.auto_junk:
            targets += [name for _, name in junk]

        chosen: list[str] = []
        seen: set[str] = set()
        for name in targets:
            if name in degrees and name not in seen:
                seen.add(name)
                chosen.append(name)

        if not chosen:
            print(
                "\n  Nothing selected. Name the entities to remove with "
                "--delete 'a,b,c',\n  and add --auto-junk for the pattern matches."
            )
            return 0

        print(
            f"\n  selected {len(chosen)} entit(ies) carrying "
            f"{sum(degrees[name] for name in chosen)} edges in total:"
        )
        for name in chosen:
            print(f"    {degrees[name]:>5}  {name}")

        if not args.apply:
            print("\n  dry run -- nothing was modified. Pass --apply to delete.")
            return 0

        for name in chosen:
            result = await rag.adelete_by_entity(name)
            print(f"    deleted {name!r}: {getattr(result, 'status', result)}")

        remaining = list(await rag.get_graph_labels())
        # NetworkXStorage publishes on index_done_callback; finalize alone is not
        # enough (same deferred-commit trap that made the first prune a no-op).
        await graph.index_done_callback()
        print(f"\n  entities now: {len(remaining)} (was {len(labels)})")
        print("  Re-measure with `tune` and `probe`: reach must hold while entities,")
        print("  context chars and latency fall.")
    finally:
        await rag.finalize_storages()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m multihop_demo.run")

    # Declared as a parent so the flags are accepted after the subcommand:
    # `run eval --mock`, not `run --mock eval`.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--mock", action="store_true", help="no API calls; use the offline fakes")
    common.add_argument("--verbose", action="store_true", help="print per-hop tracing")
    common.add_argument(
        "--top-k", type=int, default=None, help="override retrieval top_k (KG entities/relations)"
    )
    common.add_argument(
        "--chunk-top-k", type=int, default=None, help="override chunk_top_k (text chunks)"
    )
    common.add_argument(
        "--no-cache",
        action="store_true",
        help="disable LightRAG's LLM cache so per-arm call counts are real",
    )
    common.add_argument(
        "--mode",
        default=None,
        help="retrieval mode override: mix / local / global / hybrid / naive",
    )
    common.add_argument(
        "--rerank",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="force reranking on/off; omit to use LightRAG's own default",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("index", parents=[common], help="build the LightRAG index for the corpus")
    sub.add_parser("check", parents=[common], help="preflight both endpoints before indexing")
    sub.add_parser(
        "probe",
        parents=[common],
        help="measure how much of each chain the question retrieves by itself",
    )
    prune = sub.add_parser(
        "prune",
        parents=[common],
        help="delete duplicate-rejection records (status=failed, metadata.is_duplicate)",
    )
    prune.add_argument("--dry-run", action="store_true", help="report without deleting")
    verify = sub.add_parser(
        "verify-embedding",
        parents=[common],
        help="check the configured embedding endpoint against the vectors on disk",
    )
    verify.add_argument(
        "--sample", type=int, default=25, help="how many stored vectors to compare (default 25)"
    )
    sub.add_parser(
        "tune",
        parents=[common],
        help="sweep retrieval configs (costs no generation tokens)",
    )
    clean = sub.add_parser(
        "clean-graph",
        parents=[common],
        help="report/remove high-degree hubs and pattern junk (dry run by default)",
    )
    clean.add_argument("--top-hubs", type=int, default=15, help="how many hubs to list")
    clean.add_argument(
        "--delete", default="", help="comma-separated entity names to delete"
    )
    clean.add_argument(
        "--auto-junk",
        action="store_true",
        help="also delete entities matching the junk patterns (years, numbers, count phrases)",
    )
    clean.add_argument("--apply", action="store_true", help="actually delete (default: dry run)")
    sub.add_parser("selftest", parents=[common], help="offline assertions; no API key needed")

    ask = sub.add_parser("ask", parents=[common], help="ask one question through all three arms")
    ask.add_argument("question")

    sub.add_parser("eval", parents=[common], help="run the full evaluation set through all three arms")

    args = parser.parse_args(argv)

    if args.command == "selftest":
        from .selftest import run_selftest

        return asyncio.run(run_selftest())

    try:
        if args.command == "check":
            return asyncio.run(cmd_check(args))
        if args.command == "probe":
            return asyncio.run(cmd_probe(args))
        if args.command == "prune":
            return asyncio.run(cmd_prune(args))
        if args.command == "verify-embedding":
            return asyncio.run(cmd_verify_embedding(args))
        if args.command == "tune":
            return asyncio.run(cmd_tune(args))
        if args.command == "clean-graph":
            return asyncio.run(cmd_clean_graph(args))
        if args.command == "index":
            return asyncio.run(cmd_index(args))
        if args.command == "ask":
            return asyncio.run(cmd_ask(args))
        if args.command == "eval":
            return asyncio.run(cmd_eval(args))
    except ConfigError as exc:
        # Show the fix instead of a traceback. Anything else is allowed to
        # propagate: a bug in the demo should look like a bug.
        print(f"\nerror: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
