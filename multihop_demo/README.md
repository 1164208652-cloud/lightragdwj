# multihop_demo

An experiment on top of LightRAG, not part of it. It asks one question:

> LightRAG's query path retrieves once — vector-match entities, vector-match
> relations, then one edge sweep from the matched entities. It never re-queries
> with what it found. If you wrap it in a decompose-and-iterate loop, and add the
> k-hop subgraph lookup its query path never calls, does multi-hop question
> answering actually improve?

## Why this shape

Two facts about LightRAG 1.5.8 drive the design, both verified in the source:

1. **Retrieval is strictly single-pass.** `_perform_kg_search` (`lightrag/operate.py`)
   runs one vector search per branch and merges by round-robin. There is no loop
   and no re-query on discovered entities. The `local` branch does a genuine
   one-hop sweep (`_find_most_related_edges_from_entities`); the `global` branch
   only reads the endpoints of the relations it matched, which is zero extra hops.
2. **The multi-hop primitive already exists, unused.** `BaseGraphStorage.get_knowledge_graph(node_label, max_depth, max_nodes)`
   is a real BFS k-hop subgraph — and nothing on the query path calls it. So the
   second hop can be added from the outside, with no fork.

The loop uses two supported extension points rather than patching anything:

* `QueryParam.ll_keywords` / `hl_keywords` — `get_keywords_from_query` returns
  caller-supplied keywords as-is and **skips the keyword-extraction LLM call**.
  That is how one hop's discovered entity becomes the next hop's query.
* `LightRAG.get_knowledge_graph()` — the k-hop expansion.

`aquery_data()` is what makes this cheap: it returns structured entities /
relations / chunks and stops before generation, so the loop can inspect and
accumulate evidence instead of parsing prose.

## Setup

```bash
# Python 3.12 environment (LightRAG requires >=3.10; the system python3 is 3.9)
UV_CACHE_DIR=$PWD/.uv-cache UV_PYTHON_INSTALL_DIR=$PWD/.uv-python uv sync --python 3.12
# `openai` is only in the `api` extra, so install it for the library-level client
UV_CACHE_DIR=$PWD/.uv-cache uv pip install --python .venv/bin/python "openai>=2.0.0,<4.0.0"

cp multihop_demo/env.example .env   # then fill in your endpoint(s), see below
```

**Two providers are usually needed.** A chat-only provider (DeepSeek, Moonshot)
exposes no embeddings endpoint, and LightRAG cannot index without embeddings, so
`EMBEDDING_*` has to point somewhere else. The verified recipe is DeepSeek for chat
plus Alibaba Model Studio (DashScope) for embeddings; `env.example` carries it with
the exact model names and dimensions. Two details that will bite otherwise:

* **DeepSeek model names changed.** The API docs now list `deepseek-flash` and
  `deepseek-v4-pro`; the older `deepseek-chat` is no longer listed.
* **DashScope accepts at most 10 rows per embedding request.** LightRAG's default
  `EMBEDDING_BATCH_NUM` is already 10 — do not raise it with that provider.

`load_dotenv(".env")` resolves against the **current working directory** at import
time (`lightrag/lightrag.py:229`), so keep `.env` at the repository root and run the
demo from there, or the variables are silently ignored.

Run `check` before `index`. It prints the resolved settings with the keys masked,
calls the chat endpoint once and the embedding endpoint once, and verifies the
returned vector width against `EMBEDDING_DIM`. It also refuses to proceed when
`EMBEDDING_API_KEY` is empty **and** the embedding host differs from the chat host —
in that case the `LLM_API_KEY` fallback would send the chat provider's key to the
embedding provider and be rejected. Catching that here costs nothing; catching it
halfway through ingestion costs the extraction calls already billed.

Then:

```bash
./.venv/bin/python -m multihop_demo.run check          # preflight both endpoints (free)
./.venv/bin/python -m multihop_demo.run index          # build the index (costs LLM calls)
./.venv/bin/python -m multihop_demo.run tune           # sweep retrieval configs (no generation tokens)
./.venv/bin/python -m multihop_demo.run eval           # three-arm comparison
./.venv/bin/python -m multihop_demo.run probe          # is the question answerable in one pass?
./.venv/bin/python -m multihop_demo.run ask "你的问题"
```

Every command accepts `--mock` (offline fakes, no API key), `--verbose`
(per-hop tracing), `--top-k` / `--chunk-top-k` (retrieval budget overrides) and
`--no-cache`. Flags come **after** the subcommand.

`index` and `eval` are both **incremental**: they always call `ainsert`, and
LightRAG skips documents whose content hash is unchanged. Editing a document
reprocesses just that one; adding documents indexes just the new ones. A clean
rebuild means deleting the storage directory (`rm -rf rag_storage_multihop`),
which is only needed if the extraction prompt or gleaning settings changed.

## The three arms

`eval` runs every question through three configurations, because "the loop helps"
is not a useful finding on its own — the loop bundles two changes:

| Arm | What it does | What it isolates |
|---|---|---|
| A | native single pass (`aquery(mode="mix")` retrieval, no expansion) | the baseline |
| B | single pass + `get_knowledge_graph(max_depth=2)` from the top seeds | the graph-expansion contribution |
| C | full loop: decomposition + iteration + k-hop expansion | the iteration contribution |

Read it as: if C beats A but B already equals C, the win is expansion, not
iteration. The mock run below is exactly that case for Q1 — depth-2 expansion
reached the answer entity in one retrieval, so iteration added nothing there, while
Q3 genuinely needed a second hop.

The table also reports, per question, **chain coverage** — the fraction of the
intended entity chain present in the accumulated context. This is the diagnostic
that separates retrieval failure from answer failure: if coverage is 1.00 and the
answer is still wrong, the problem is generation; if coverage is low, no prompt
could have fixed it.

## Running the server against this index

The library demo and `lightrag-server` read **two different sets of environment
variables**. `.env` carries both; the server block is at the bottom.

| | library (this demo) | `lightrag-server` |
|---|---|---|
| host | `LLM_BASE_URL` | `LLM_BINDING_HOST` |
| key | `LLM_API_KEY` | `LLM_BINDING_API_KEY` |
| provider | implied by the code | `LLM_BINDING=openai` |
| embedding host | `EMBEDDING_BASE_URL` | `EMBEDDING_BINDING_HOST` |
| embedding key | `EMBEDDING_API_KEY` | `EMBEDDING_BINDING_API_KEY` |
| token limit | `EMBEDDING_MAX_TOKENS` | `EMBEDDING_TOKEN_LIMIT` |

Without the server block, `EMBEDDING_BINDING` defaults to `ollama` and the server
dies at startup with `ModuleNotFoundError: No module named 'ollama'` — having
already tried and failed to `pip install` it at runtime.

```bash
# server deps live in the `api` extra, not the base install
uv sync --extra api

# the WebUI bundle is NOT shipped; it must be built, and it needs bun
cd lightrag_webui && bun install --frozen-lockfile && bun run build && cd ..
# vite writes straight into lightrag/api/webui (vite.config.ts outDir)

./.venv/bin/lightrag-server --host 127.0.0.1 --port 9621 --working-dir rag_storage_multihop
```

Endpoints: WebUI `http://127.0.0.1:9621/webui/`, workspace query UI
`http://127.0.0.1:9621/workspace/` (not `/webui/workspace.html`), Swagger
`/docs`, ReDoc `/redoc`, health `/health`.

Two notes from the startup log worth acting on: **no authentication is
configured** (safe only because the bind address is loopback — set
`LIGHTRAG_API_KEY` before binding anything else), and **`Rerank is enabled but no
rerank model is configured`**, so queries run unranked. Given the over-retrieval
measured below, a reranker is the first thing worth adding.

## Duplicate records, and why "retry failed documents" does nothing

If the WebUI reports a wall of failed uploads (122 of them, in one incident here),
check whether they are duplicate rejections before hunting for a pipeline bug.

**LightRAG does not silently ignore a re-submitted document.** `ainsert` with a
filename or content hash it already knows writes a `status=FAILED` row keyed
`dup-<hash>` with `metadata.is_duplicate=true` (`pipeline.py:1476`) — a deliberate
record, so the operator can see the conflict. It is not a processing failure:
`chunks_count` is 0 and nothing ever reaches `full_docs` or the graph.

That is also the answer to the second half of the question. Clicking scan/retry
logs:

```
Manual retry <id>: reset 0 FAILED document(s) to PENDING
```

Zero, by design. `_reset_failed_page` (`pipeline.py:3309`) skips *"FAILED without
`full_docs` content ... an unprocessable stub; a reset would immediately
re-fail"*. The UI's "Scanning process has been initiated in the background" is a
generic acknowledgement; the log count is the actual outcome. These rows can never
succeed on retry, because the failure is a deterministic filename collision.

**The cause here was this demo, not LightRAG.** `index` and `eval` used to submit
the entire corpus on every run, so three A/B runs added 3 × 38 = 114 rows, plus 8
from earlier runs. Both now submit only documents that are absent
(`submit_missing_documents`), and `index` on an unchanged corpus prints
`all 38 documents are already indexed; nothing submitted.`

To clean up rows already written:

```bash
./.venv/bin/python -m multihop_demo.run prune --dry-run   # report only
./.venv/bin/python -m multihop_demo.run prune             # 122 deleted, 0 left
```

Safety: these rows carry no graph or vector attribution (empty `chunks_list`, never
enqueued), so deleting the doc_status entry loses nothing. `prune` leaves
non-duplicate failures untouched and says so.

One implementation trap, recorded because it produced a **successful-looking
command that changed nothing on disk**: `doc_status.delete()` is deferred-commit by
design — `json_doc_status_impl.py:557` states that persistence happens at the next
`index_done_callback`, and `finalize_storages()` does not flush doc_status. The
first version of `prune` reported "Deleted 122 record(s)" while the file stayed at
160 entries; `cmd_prune` now calls `index_done_callback()` explicitly. Stop the
server before pruning: `NetworkXStorage` is single-writer, and the running server
holds its own doc_status copy that a later flush would write back.

## Retrieval tuning: the over-fetch was the real cost

The over-fetch measured above is not just an aesthetic complaint — it is most of
the query cost and most of the latency. `tune` sweeps configurations **for ~0
generation tokens**: `aquery_data` stops before the answering model, and the query
keywords are extracted once and then injected into every configuration, so the
keyword-extraction call is not repeated either. Ten configurations over six
questions took 51 seconds.

The metric is `reach` — the fraction of each question's intended entity chain that
retrieval actually returned as a graph element — because accuracy is a useless
discriminator here (every configuration scores 100%).

| config | reach | ent | rel | ctx chars | ms/query |
|---|---|---|---|---|---|
| mix k40 cos0.20 (was the default) | 0.88 | 57.5 | 147.8 | 34 004 | 1126 |
| mix k20 cos0.20 | 0.88 | 31.0 | 73.5 | 16 972 | 1024 |
| **mix k10 (applied)** | **0.88** | **16.2** | 25.7 | **6 641** | **671** |
| local k10 | 0.88 | 10.0 | 22.2 | 4 907 | 509 |
| mix k10 cos0.55 | **0.75 DROP** | 10.0 | 17.8 | 4 366 | 518 |
| global k10 | **0.64 DROP** | 11.7 | 10.0 | 4 078 | 645 |

Two findings worth keeping:

* **`top_k` is the knob that binds, not the similarity threshold.** `cos 0.20` and
  `cos 0.40` produced byte-identical retrieval — every entity that survives the
  `top_k` cut already scores above 0.4. Raising it to 0.55 finally reduced the
  fan-out, and it did so by dropping *chain* elements (reach 0.88 → 0.75). A
  threshold cannot separate "relevant" from "irrelevant" here because everything
  retrieved is above it.
* **`local` mode is 26% cheaper than `mix` at the same nominal reach**, but its
  reach on the 3-hop question was 0.80 against `mix`'s 1.00. `mix` stays the
  default: it is the strategy that degrades most gracefully on questions that do
  not name entities.

Validated end to end with a full `eval` (which *does* call the answering model)
before changing anything: **100% accuracy, 6/6, at both `mix k10` and `local k10`**.
Then applied to the server as `TOP_K=10` / `CHUNK_TOP_K=10`, with this effect on a
live query:

| | before | after |
|---|---|---|
| local retrieval | 40 entities / 249 relations | **10 / 24** |
| final context | 58 entities / 142 relations / 4 chunks | **24 / 34 / 4** |
| response time | 10.2 s | **5.0 s** |
| answer | correct | **correct**, same four citations |

## What the real run found (DeepSeek + SiliconFlow, 554-entity graph)

Run against a live endpoint, all three arms scored 100% on all six questions and
the loop stopped after one hop every time. The cause is a property of LightRAG's
retrieval, measured rather than guessed — and it is why the fixture needed several
attempts before it could even pose the question.

**1. Retrieval over-fetches by a large factor.** `top_k` bounds only the vector
search; the one-hop edge sweep then adds every neighbour of every matched entity.

| fixture | graph entities | entities retrieved by arm A | context |
|---|---|---|---|
| 8 core documents | 58 | 40 (69% of the graph) | 15 215 chars |
| same, `--top-k 3` | 58 | 6 | 2 996 chars |
| + 30 distractor directories | 554 | 58 (65–76 per question) | 30 023 chars (at the cap) |

Growing the graph tenfold did not buy selectivity, because the sweep scales with
graph density.

**2. Entity descriptions are LLM summaries that fold in neighbouring facts.**
星曜半导体's description states outright that its HBM comes from 长鑫存储, so
retrieving one entity can deliver a relation two hops away. `chain_coverage`
(evidence present in the context) and `chain_reach` (chain actually returned as
graph elements) are therefore reported as separate columns.

**3. The questions described their own answers.** This is the decisive one. `probe`
queries the entity index with each question *before* any traversal:

```
Q3 (labelled depth 3): 5/5 chain entities are direct hits
    华东智算中心  rank 2
    星曜半导体    rank 5
    云枢科技      rank 6
    长鑫存储      rank 8
    合肥二厂      rank 15
Mean direct-hit ratio: 0.83
```

The index is built from LLM-written natural-language descriptions, and a question
that describes what it wants matches those descriptions directly. Q3 was labelled
"3 hops" from the length of its intended chain; its *actual* retrieval depth was a
single pass. Q5's 良率 is the one link no question retrieves directly, and that is
the only place a second hop could have mattered.

**Conclusion.** On every fixture buildable at this budget, LightRAG's native single
pass answered the 2–3 hop questions, so the loop added cost (2 LLM calls versus 1)
and no accuracy. This does not contradict the code finding that the query path is
single-pass — it explains why single-pass suffices. LightRAG's multi-hop behaviour
comes from **over-retrieval plus description-level matching**, not from iteration:
it hands the model a large, redundant context and lets it do the joining. That
works, and it is paid for in context size rather than in missed hops.

The loop would only earn its cost where the intermediate links are genuinely
unretrievable by description — an opaque identifier, a pronoun, a property absent
from every description. Building that fixture is the real next experiment, and
`probe` is how to check whether a candidate question qualifies before spending
anything on it.

## Reranking: measured, and narrower than expected

Configuring a reranker was the obvious move after measuring the over-fetch. It
helped — but not where the bulk of the context is.

| arm | chunks | context chars | entities | accuracy |
|---|---|---|---|---|
| rerank off | 20 | 30 023 | 57.5 | 100% |
| rerank on, `MIN_RERANK_SCORE=0.0` | 20 | 30 023 | 57.8 | 100% |
| rerank on, `MIN_RERANK_SCORE=0.05` | **3** | **29 555** | 57.7 | 100% |

`MIN_RERANK_SCORE=0.0` is a **no-op**: the candidate pool was already exactly
`chunk_top_k`, so reselecting all of them changed nothing measurable. The effect
lives entirely in the threshold — 0.05 cut 20 chunks to 3 (and on a different
question the server log shows 37 candidates down to 4) with no accuracy loss. But
total context fell only **1.6%**, because the 58 entities and 142 relations
dominate it. A reranker reorders *chunks*; it cannot shrink the entity and
relation sets. To move those, lower `top_k`, `max_entity_tokens` or
`max_relation_tokens`.

Two traps worth recording, either of which would have produced a false "rerank
does nothing" result:

* **`RERANK_BINDING` does nothing on the library path.** `LightRAG.rerank_model_func`
  defaults to `None`, and only `lightrag_server.py` builds it from the
  environment. A library user who sets `RERANK_BINDING` gets the "enabled but no
  rerank model is configured" warning and no reranking at all.
  `config.py::build_rerank_func` exists to close that gap.
* **`enable_rerank` already defaults to True** (`RERANK_BY_DEFAULT`), so the
  warning is the default state rather than the feature being quietly off.

## Graph hygiene: what actually causes over-fetch

After `top_k` was tuned down, the next suspect was graph quality. The measurement
overturned the assumption.

**Pattern junk is not the problem.** Bare years, bare numbers and count phrases
(`2017`, `2024`, `1个经营网点`) add up to 22 entities carrying 41 edges — 2.3% of
the graph. Deleting them changes almost nothing.

**Boilerplate hubs are, but only for some queries.** The highest-degree entities
in this corpus are not concepts: seven `{region}联运仓储` nodes at degree 52–54,
`运输服务合同` at 48, each generated by repeating a sentence template. Removing them
(30 entities, **461 edges**, 1774 → 1313) splits the measured effect cleanly by
query type:

| query | before (relations / chars) | after |
|---|---|---|
| names an entity | 29 / 7 717 | 27 / 7 433 |
| thematic: "what problems do these companies hit when expanding?" | 115 / 22 465 | **84 / 15 827** |
| thematic: "what collaboration pattern recurs?" | 134 / **34 639** | **54 / 13 201** |
| abstract: "where does the upstream bottleneck sit?" | 15 / 4 317 | 18 / 5 404 |

Read it as: **a query that names an entity retrieves the entity, and `top_k`
controls the fan-out. A query that names nothing matches generic phrases — which
is exactly what a boilerplate hub is — and the fan-out explodes.** The second
thematic query was at 34 639 chars, past the context ceiling, so cleanup there was
a correctness fix, not just a saving. The abstract query grew 25% because deleting
entities perturbs vector ranking; cleanup is not monotonically good.

Re-measured `eval` afterwards: **100% accuracy, 6/6, reach 0.88 unchanged.**

The transferable warning for a real corpus: repetitive boilerplate (contract
clauses, standard terms, `XX部`/`XX中心` org phrases) silently becomes your
retrieval bottleneck, and it only shows up on thematic queries — the kind of
question people actually ask a document RAG. `clean-graph` surfaces the hubs and
deletes only what you name (dry run by default).

Prevention for the next ingestion (`SUMMARY_LANGUAGE`, prompt-level exclusions) is
documented in `.env`; both need re-ingestion to take effect.

### A tuning result that had to be reverted

`MIN_RERANK_SCORE=0.05` was measured on the six entity-naming questions, where it
cut 20 candidate chunks to 3 with no accuracy loss. It was applied, and then a
thematic query showed the other side:

```
Successfully reranked: 10 chunks from 12 original chunks
Rerank filtering: 0 chunks remained (min rerank score: 0.05)
```

Every chunk filtered out, so the answer came purely from entity/relation
*descriptions* — LLM summaries rather than source text — which is the citation
fidelity a document RAG exists to provide. Reverted to `0.0`, which is **not** the
same as disabling rerank: the reranker still selects the best `chunk_top_k` chunks
from a larger candidate pool (12 → 10 above), it just no longer hard-filters. A
threshold is only safe once its score distribution is known per query type, and one
query type is not enough to know that.

## Why the evaluation set needed thematic questions

Every result above was measured on six questions that **name their entities**.
That turned out to be a blind spot with real consequences: `MIN_RERANK_SCORE=0.05`
passed validation on those six and then filtered *every* chunk on a thematic
question, and the boilerplate-hub problem was invisible to them too. One query type
is not enough to validate a retrieval setting.

`EVAL_SET` now carries four thematic items (T1–T4): nothing is named, there is no
chain to walk, and they are graded on `min_gold_hits` terms rather than entity
containment. Chain metrics print `-` for them instead of the meaningless 1.00 an
empty chain would produce, and `tune` reports their context in its own column.

Running the full set against the live system immediately produced something the
entity questions never could — **the three arms finally separate**:

| | entity multi-hop (n=4) | thematic (n=4) |
|---|---|---|
| accuracy A / B / C | 100% / **75%** / 100% | 100% / 100% / 100% |
| mean entities | 14.5 | 20.5 |
| mean context chars | 9 386 | **20 685** (2.2×) |

* **Arm B — single pass plus k-hop expansion — is the offender.** On thematic
  questions it takes the fan-out from 20.5 entities to **45.2** (T3: 23 → **86**),
  the largest context of any arm, and it is the only arm that *loses* accuracy
  (75% on the multi-hop items). Expansion buys nothing here and costs the most;
  this is the first evidence against enabling it by default, and the entity-only
  set could not have produced it because all three arms scored 100% there.
* **Thematic questions cost 2.2× the context of entity questions** — precisely
  where the hub cleanup measured earlier (−30% / −62%) applies.
* `chunks` is now 10.0 for every arm and question, which is `chunk_top_k` doing
  its job: with `MIN_RERANK_SCORE=0.0` the reranker reorders but does not filter.

`probe` cannot score a thematic item (it measures chain reach), so it says so and
skips them rather than reporting a vacuous 1.00. `tune` still sweeps them, because
their context size is the number that responds to graph hygiene.

## The real benchmark: HotpotQA, and the conclusion it reversed

Four attempts to build a fixture the native single pass could not answer all
failed, so the question went to a dataset written by someone else. `hotpot.py`
indexes HotpotQA's own validation paragraphs and asks its own questions:

* **120 deduplicated paragraphs** (2 gold + 8 real distractors per question, from
  the `distractor` config), so `top_k=10` covers 8.3% of the corpus.
* **12 hard bridge questions** — comparison questions answer "yes"/"no", and
  containment scoring would pass any answer containing those words.
* The two gold paragraph titles become the `chain`, so `reach` measures retrieval
  against ground truth rather than against a fixture.

| | A native | B +k-hop | C loop |
|---|---|---|---|
| **accuracy** | **83%** | **92%** | **92%** |
| mean entities | 23.2 | 53.7 | 56.2 |
| mean context chars | 13 287 | 19 838 | 20 891 |
| mean LLM calls | 2.0 | 1.0 | 2.2 |
| mean chain reach | 0.62 | 0.62 | 0.62 |

**This is the first time the native single pass failed.** On the synthetic corpus
it scored 100% every time; here it is 83%. The two failures were rescued by
different mechanisms, which is the useful part:

* one question: A miss, **B pass**, C miss — the k-hop expansion found the second
  paragraph, while the loop's planner wrongly declared the context sufficient;
* the other: A miss, B miss, **C pass** — only the loop recovered it, by
  re-querying with the extracted keywords even though it also stopped at one hop.

Why the synthetic corpus could not show this: HotpotQA's distractors are
**topically entangled** — Nicolas Cage appears in a dozen paragraphs — so the right
two paragraphs are often not both inside `top_k`. Expansion and iteration buy back
one of them. On unrelated distractors, `top_k` alone was always enough.

Cost, for the same run: B and C buy +9pp accuracy for ~1.5× the context, and C
also ~10% more calls.

### Three caveats, stated plainly

1. **n=12, so one question is 8.3pp.** The 83% / 92% split *is* one question. This
   is directional evidence, not a verdict; 30–50 questions would be needed to call
   it.
2. **Reranking was dead for the whole run.** The log recorded
   `Rerank API error 402: insufficient balance` on every query and LightRAG
   degraded to "using original chunks". All three arms were affected equally, so
   the comparison holds, but this is not the tuned production configuration.
   `RERANK_BINDING=null` now records that state instead of issuing doomed requests.
3. **120 paragraphs is small for HotpotQA**, even though it is 17× the selectivity
   the synthetic corpus offered.

## Width pruning: the one-hop sweep has no cap

`_find_most_related_edges_from_entities` (`lightrag/operate.py:6260`) takes **every**
incident edge of every vector-matched entity — no threshold, no cap, only a sort by
`(rank, weight)` and the token truncation that runs *afterwards*. So the depth is
one hop but the width is unbounded, a degree-54 boilerplate hub contributes 54
edges unconditionally, and **`QueryParam` exposes no field that controls it** (only
the token budgets, which cut the assembled result).

`prune.py` applies the fix in the caller's retrieval path so the effect could be
measured before proposing anything upstream. Rules:

1. A relation the **relation index matched directly** is kept — that match *is* the
   relevance evidence, and it is not an expansion.
2. An **expanded** edge survives `require_wide` only if its far endpoint also ranked
   for the query (at `wide_k`). This is what stops a hub: the neighbours of a
   boilerplate phrase never rank for a question about something else.
3. `per_seed_cap` then bounds any single entity's contribution.

The ordering signal is the relation index's own similarity. Deliberately **not**
`(rank, weight)`: `rank` is the edge's degree — popularity — so ordering by it would
prefer exactly the boilerplate edges the prune exists to remove.

### What it buys, decomposed (12 questions, no generation tokens)

| configuration | reach | relations | context chars | thematic chars |
|---|---|---|---|---|
| `k10` (previously deployed) | 0.80 | 42.2 | 11 472 | 18 406 |
| `k20 + chk10` — **.env only** | **0.91** | 79.5 | 19 121 | 29 610 |
| `k20 + chk10 + token caps` — **.env only** | **0.91** | 65.1 | 17 090 | 23 582 |
| `k20 + chk10 + caps + prune` — **needs code** | **0.91** | 35.8 | **13 663** | **17 100** |
| `k40` (the original default) | 0.91 | 140.8 | 39 434 | 47 839 |

Read the middle rows as the answer to "what can I change today": raising `top_k` to
20 buys **+11pp chain reach for +67% context**, and the token caps alone claw back
27% of that. The prune claws back another 45%, leaving **+19% context over the old
`top_k=10` while reaching far more of every chain** — but it lives in the caller's
retrieval path, not in LightRAG's query flow, so the server cannot use it yet.

`eval` re-ran the full set under the deployed settings: **100% accuracy, 12/12,
mean reach 0.94** (it was 0.87 at `top_k=10`). The server now carries
`TOP_K=20 / CHUNK_TOP_K=10 / MAX_ENTITY_TOKENS=3000 / MAX_RELATION_TOKENS=4000`.

### Two honest limits

* **The prune is a lower bound on its own benefit.** LightRAG truncates by tokens
  before it runs, so the pruned set is a subset of an already-truncated set.
  Upstream, pruning before truncation would also let surviving relations take the
  space the dropped ones occupied.
* **It cannot fix the entity side, which is what dominates the context.** At
  `top_k=40` the prune halves relations (140.8 → 70.4) and drops only 1% of
  entities (67.2 → 66.6) — because with 40 seeds, nearly every entity *is* a seed,
  so the entity set is saturated before any edge is walked. That is why `top_k`
  remains the primary lever and the prune is complementary rather than a substitute.

## Offline verification

`selftest` needs no API key and asserts, among other things, that on a hand-built
mini graph one-hop retrieval reaches only 0.40 of a three-hop chain while the loop
reaches 1.00 in two hops. It also pins evidence merging, k-hop serialization,
planner-JSON parsing (fenced / prose-wrapped / unparsable payloads), and stop
conditions.

```bash
./.venv/bin/python -m multihop_demo.run selftest     # 29 assertions, all offline
./.venv/bin/python -m multihop_demo.run eval --mock  # three-arm table, no API
```

## What the mock run does and does not show

The mock numbers demonstrate the **mechanism** over a hand-built graph; they say
nothing about real retrieval quality on your corpus. Specifically:

* `FakeRetriever` matches entity names **literally**, though real LightRAG matches
  them by embedding similarity. So Q2 and Q5 miss in mock mode: their entry
  entities (曜光, 良率) are not graph node names, and a literal matcher cannot
  reach them. Real entity-vector search can. Expect those to behave differently
  against a live endpoint.
* `RuleBasedLLM` is a deterministic extractive reader, not a reasoner. It cannot
  fail the way a real LLM fails (hallucination, ignoring the context).
* Do not quote the mock accuracy as a result. Run `eval` without `--mock` for
  that.

## Known limitations of the real evaluation

* **The planner is also the judge.** A loop whose stopping condition is LLM
  self-assessment can stop early on a confident-but-wrong plan. The per-hop
  coverage column exists to expose that. An unparsable planner reply is treated as
  "not sufficient" and degrades to one more hop, never to a confident stop.
* **Scoring is gold-string containment**, which is crude: it rewards mentioning
  the right entity and does not check reasoning. It is deterministic and cheap,
  which is why it is the default; treat it as a floor, not a verdict.
* **Baseline LLM calls are counted, not estimated.** A `CountingLLM` proxy wraps
  the chat function, so LightRAG's internal keyword- and entity-extraction calls
  are included in the `calls A/B/C` columns rather than hidden.
* **One corpus, six questions.** Statistically this is a smoke test. Widen
  `data.py` before drawing conclusions.
* **The loop costs more.** Expect roughly 2–4× the LLM calls of arm A. The
  accuracy/call tradeoff is the actual decision, which is why both are reported.
* **Token budgets are estimated with a GPT tokenizer.** LightRAG's `llm_model_name`
  defaults to `gpt-4o-mini` and drives tiktoken-based counting, so the
  `max_total_tokens` budget in `loop.py` is enforced against an approximation of
  DeepSeek's tokenizer rather than the real one. Fine at this scale; revisit if you
  push the context budget to its limit.

## Layout

| File | Role |
|---|---|
| `config.py` | LLM / embedding wiring from environment variables |
| `data.py` | corpus, evaluation set, scoring and coverage helpers |
| `retrieval.py` | `Evidence`, the LightRAG retriever, `get_knowledge_graph` expansion |
| `loop.py` | the agentic loop: plan → hop → judge → answer |
| `run.py` | CLI, the three arms, reporting |
| `fake.py` | offline fakes for `--mock` and `selftest` |
| `selftest.py` | offline assertions |
| `results.json` | written by `eval` |

## Pointing it at your own documents

Replace `DOCUMENTS` in `data.py` with your own `(id, file_path, text)` tuples and
`EVAL_SET` with questions carrying `gold` strings and `chain` entity lists. The
`chain` field is what makes the coverage diagnostic work; write the intended hop
path down by hand for each question, or the retrieval-vs-reasoning split is lost.
