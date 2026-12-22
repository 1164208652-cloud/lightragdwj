"""HotpotQA benchmark: does the A/B/C verdict survive a real multi-hop dataset?

Everything measured earlier ran on a synthetic corpus written for this repo, and
four attempts to build a fixture the native single pass could not answer all
failed. That leaves an obvious question the fixture cannot settle: on questions
written by someone else, against Wikipedia paragraphs with real distractors,
does single-pass retrieval still hold up?

Scope is set by cost, deliberately and explicitly:

* **bridge questions only.** Comparison questions answer "yes"/"no", and
  containment scoring passes any answer containing those words -- the metric
  would be measuring nothing.
* **the paragraph budget is capped**, because the corpus has to be big enough that
  `top_k` is genuinely selective and small enough to index on the remaining API
  budget. `prepare` reports what it settled on so the trade-off is visible.

Usage:
    python -m multihop_demo.hotpot prepare [--questions N] [--max-paragraphs N]
    python -m multihop_demo.hotpot run
    python -m multihop_demo.hotpot run --mock
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from dataclasses import dataclass

BENCH_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dist", "bench")
PARQUET = os.path.join(BENCH_DIR, "hotpot_validation.parquet")
CORPUS_JSON = os.path.join(BENCH_DIR, "corpus.json")
QUESTIONS_JSON = os.path.join(BENCH_DIR, "questions.json")
STORAGE_DIR = os.path.join(BENCH_DIR, "rag_storage")


@dataclass
class Paragraph:
    doc_id: str
    title: str
    text: str


def load_rows(limit: int | None = None):
    """Read the HotpotQA validation rows, bridge questions first.

    Bridge questions ask for a fact reachable only by combining two paragraphs,
    which is the shape this whole investigation is about.
    """
    import pyarrow.parquet as pq

    if not os.path.exists(PARQUET):
        raise SystemExit(
            f"missing {PARQUET}\n"
            "Download it with:\n"
            "  curl -L --http1.1 -o multihop_demo/dist/bench/hotpot_validation.parquet \\\n"
            "    https://hf-mirror.com/datasets/hotpotqa/hotpot_qa/resolve/main/"
            "distractor/validation-00000-of-00001.parquet"
        )

    gate = {"easy": 0, "medium": 1, "hard": 2}
    rows = []
    for batch in pq.ParquetFile(PARQUET).iter_batches(batch_size=500):
        for row in batch.to_pylist():
            if row.get("type") != "bridge":
                continue
            # `answer` is sometimes a list; those cannot be scored by containment.
            if not isinstance(row.get("answer"), str) or not row["answer"].strip():
                continue
            rows.append(row)
            if limit and len(rows) >= limit:
                break
        if limit and len(rows) >= limit:
            break
    # Hardest first: an easy bridge question is answerable from one paragraph.
    rows.sort(key=lambda r: -gate.get(r.get("level"), 0))
    return rows


def build(questions: int, max_paragraphs: int) -> tuple[list[Paragraph], list[dict]]:
    """Select questions until the deduplicated paragraph budget is reached."""
    paragraphs: dict[str, Paragraph] = {}
    selected: list[dict] = []

    for row in load_rows():
        titles = list(row["context"]["title"])
        sentences = list(row["context"]["sentences"])
        gold = list(row["supporting_facts"]["title"])
        fresh = [t for t in titles if t not in paragraphs]
        if len(paragraphs) + len(fresh) > max_paragraphs and paragraphs:
            break
        for title, sents in zip(titles, sentences):
            if title in paragraphs:
                continue
            paragraphs[title] = Paragraph(
                doc_id=title,
                title=title,
                # One paragraph per document: HotpotQA paragraphs are ~1k chars, so
                # a document is roughly one chunk at the default chunk size.
                text=f"{title}\n" + " ".join(sents),
            )
        selected.append(
            {
                "qid": row["id"],
                "question": row["question"],
                "answer": row["answer"],
                "level": row.get("level"),
                "gold_titles": gold,
            }
        )
        if len(selected) >= questions:
            break

    return list(paragraphs.values()), selected


def cmd_prepare(args) -> int:
    os.makedirs(BENCH_DIR, exist_ok=True)
    paragraphs, questions = build(args.questions, args.max_paragraphs)

    with open(CORPUS_JSON, "w", encoding="utf-8") as handle:
        json.dump(
            [{"id": p.doc_id, "title": p.title, "text": p.text} for p in paragraphs],
            handle,
            ensure_ascii=False,
            indent=1,
        )
    with open(QUESTIONS_JSON, "w", encoding="utf-8") as handle:
        json.dump(questions, handle, ensure_ascii=False, indent=1)

    levels = {}
    for question in questions:
        levels[question["level"]] = levels.get(question["level"], 0) + 1

    print(f"corpus    : {len(paragraphs)} paragraphs (deduplicated)")
    print(f"questions : {len(questions)} bridge questions {levels}")
    print(f"ratio     : top_k=10 covers {1000 / max(1, len(paragraphs)):.1f}% of the corpus")
    print()
    print("  A question is answerable only from its two gold paragraphs, but every")
    print("  other paragraph in the corpus is a real distractor from the same dataset,")
    print("  and they are topically entangled -- the same people and films recur.")
    print()
    for question in questions[:5]:
        print(f"  [{question['level']:>6}] {question['question'][:78]}")
        print(f"           answer={question['answer']!r} gold={question['gold_titles']}")
    if len(questions) > 5:
        print(f"  ... and {len(questions) - 5} more")
    print()
    print(f"wrote {CORPUS_JSON}")
    print(f"wrote {QUESTIONS_JSON}")
    return 0


def _read_json(path: str):
    """Blocking read, kept out of the event loop by the callers."""
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def build_items(questions: list[dict]):
    """Turn HotpotQA rows into the harness's EvalItem shape.

    `chain` is the two supporting paragraphs' titles: those are the facts that must
    both be reached, and `chain_reach` then measures whether retrieval actually got
    them -- the same metric used on the synthetic corpus, so the numbers are
    comparable. `gold` is the answer string, which containment scoring can handle
    because comparison questions (whose answer is yes/no) were filtered out at
    prepare time.
    """
    from . import data as demo_data

    items = []
    for question in questions:
        items.append(
            demo_data.EvalItem(
                qid=question["qid"][:10],
                question=question["question"],
                gold=[question["answer"]],
                hops=2,
                kind="hotpotqa",
                chain=sorted(set(question["gold_titles"])),
            )
        )
    return items


async def cmd_run(args) -> int:
    from .config import build_llm, build_rag
    from .loop import MultiHopAgent
    from .retrieval import LightRAGRetriever
    from .run import (
        CountingLLM,
        evaluate,
        indexed_document_ids,
        missing_document_indexes,
        print_report,
    )

    if not os.path.exists(CORPUS_JSON):
        raise SystemExit("run `python -m multihop_demo.hotpot prepare` first")

    paragraphs = await asyncio.to_thread(_read_json, CORPUS_JSON)
    questions = await asyncio.to_thread(_read_json, QUESTIONS_JSON)
    items = build_items(questions)

    counter = CountingLLM(build_llm())
    rag = build_rag(STORAGE_DIR, llm_model_func=counter)
    await rag.initialize_storages()
    outcomes = []
    try:
        if args.reuse:
            print("--reuse: skipping indexing")
        else:
            missing = await missing_document_indexes(rag, [p["id"] for p in paragraphs])
            if missing:
                print(f"indexing {len(missing)} of {len(paragraphs)} paragraphs ...", flush=True)
                await rag.ainsert(
                    [paragraphs[i]["text"] for i in missing],
                    ids=[paragraphs[i]["id"] for i in missing],
                    file_paths=[paragraphs[i]["id"] for i in missing],
                )
            else:
                print(f"all {len(paragraphs)} paragraphs already indexed")

        indexed = await indexed_document_ids(rag, [p["id"] for p in paragraphs])
        coverage = len(indexed) / max(1, len(paragraphs))
        print(
            f"extraction anchors: {len(indexed)}/{len(paragraphs)} paragraphs "
            f"({coverage:.0%})",
            flush=True,
        )
        if coverage < 1.0:
            # Fail loud. This guard exists because its absence produced a run that
            # printed "all 120 paragraphs already indexed" against a 10-node graph,
            # evaluated anyway, and reported every question as a retrieval MISS.
            raise SystemExit(
                f"refusing to evaluate: {len(paragraphs) - len(indexed)} paragraph(s) have "
                "no extraction anchor, so the corpus is not actually indexed. Scoring now "
                "would measure an empty graph, not retrieval."
            )

        labels = await rag.get_graph_labels()
        print(f"graph: {len(labels)} entities\n", flush=True)

        retriever = LightRAGRetriever(rag)
        agent = MultiHopAgent(retriever, counter)
        print(
            f"Running {len(items)} HotpotQA questions x 3 arms "
            f"(top_k={retriever.top_k}, chunk_top_k={retriever.chunk_top_k})",
            flush=True,
        )
        outcomes = await evaluate(items, retriever, agent, counter)
    finally:
        await rag.finalize_storages()

    print_report(
        outcomes,
        f"HotpotQA validation, bridge/hard ({len(paragraphs)} paragraphs, "
        f"{len(items)} questions)",
    )
    print(
        "\n  `chain` here is the two Gold supporting paragraphs: a question is\n"
        "  answerable only if BOTH were reached, so `reach` below 1.00 on this\n"
        "  corpus is a retrieval failure against ground truth, not a fixture artifact."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m multihop_demo.hotpot")
    sub = parser.add_subparsers(dest="command", required=True)

    prepare = sub.add_parser("prepare", help="build corpus.json and questions.json")
    prepare.add_argument("--questions", type=int, default=12)
    prepare.add_argument("--max-paragraphs", type=int, default=150)

    run = sub.add_parser("run", help="index the corpus and evaluate the three arms")
    run.add_argument("--mock", action="store_true", help="offline fakes, no API")
    run.add_argument("--reuse", action="store_true", help="skip indexing")

    args = parser.parse_args(argv)
    if args.command == "prepare":
        return cmd_prepare(args)
    if args.command == "run":
        return asyncio.run(cmd_run(args))
    return 0


if __name__ == "__main__":
    sys.exit(main())
