"""Test corpus and multi-hop evaluation set.

The core corpus is built so that no single document mentions both a question's
starting entity and its answer: the bridge entities (云枢科技, 星曜半导体) live in
documents of their own.

Entity chain for the hardest question (Q3):
    华东智算中心 -> 云枢科技 -> 星曜半导体 -> 长鑫存储 -> 合肥二厂

Designing document boundaries that way is NOT what makes a question hard, though.
See the distractor section below: this core corpus alone extracts into a graph of
58 entities, and a default top_k of 40 covers most of it, so every question is
answerable in a single pass. The distractors exist to make the retrieval cut
actually selective.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field


def _doc(doc_id: str, path: str, *parts: str) -> tuple[str, str, str]:
    """Build one corpus entry.

    Document text is split across source lines for readability; joining it here
    keeps the concatenation out of the collection literal, where a missing comma
    is exactly the defect that is easy to miss.
    """
    return (doc_id, path, "".join(parts))


CORE_DOCUMENTS: list[tuple[str, str, str]] = [
    _doc(
        "d1",
        "云枢科技.md",
        "云枢科技成立于2015年，总部位于合肥，首席执行官是陈砚。公司主营智算中心的建设与运营，"
        "是华东地区规模较大的算力服务商。2023年，云枢科技投资建成华东智算中心，并负责其日常运营。",
    ),
    _doc(
        "d2",
        "华东智算中心.md",
        "华东智算中心位于合肥高新技术产业开发区，由云枢科技负责运营，一期算力规模为3000 PFlops。"
        "中心采购的AI训练芯片主要来自星曜半导体。2024年，华东智算中心启动二期扩容，"
        "但由于芯片交付延迟，扩容计划被迫推迟。",
    ),
    _doc(
        "d3",
        "星曜半导体.md",
        "星曜半导体总部位于无锡，主打产品是曜光系列AI训练芯片，主要客户包括云枢科技等算力运营商。"
        "曜光芯片的晶圆代工由中芯集成承担，所需的高带宽内存HBM则由长鑫存储供应。",
    ),
    _doc(
        "d4",
        "中芯集成.md",
        "中芯集成是一家晶圆代工企业。2024年，中芯集成在承接曜光系列AI芯片的代工订单时，"
        "遭遇了5纳米制程良率爬坡问题，导致芯片交付进度延迟，影响了多家客户的产品节奏。",
    ),
    _doc(
        "d5",
        "长鑫存储.md",
        "长鑫存储是国内存储芯片厂商，其HBM2E产品主要用于AI加速卡。为满足星曜半导体的订单需求，"
        "长鑫存储于2024年扩建了位于合肥二厂的HBM2E产线，产能提升明显。",
    ),
    _doc(
        "d6",
        "澄明医疗.md",
        "澄明医疗专注于体外诊断试剂研发，总部位于苏州。公司2024年推出新一代化学发光检测平台，"
        "主要应用于肿瘤标志物筛查，与半导体行业没有业务往来。",
    ),
    _doc(
        "d7",
        "南岭文旅.md",
        "南岭文旅经营山地度假景区，在华南地区运营三个滑雪场和两个温泉度假村。"
        "公司2024年客流同比增长两成，收入主要来自门票与住宿。",
    ),
    _doc(
        "d8",
        "城市风速预报.md",
        "城市风速预报系统的准确性依赖气象雷达与数值模式。研究表明，建筑物密度会显著影响"
        "近地面风速分布，从而影响预报精度。",
    ),
    # --- indirect-reference documents ------------------------------------------
    # Added to test where single-pass retrieval actually fails. Every chain above
    # can be reached by DESCRIBING it, because LightRAG's entity descriptions are
    # LLM summaries that fold neighbouring facts in. These documents break that: the
    # terminal city appears only in a code table, and the hop that leads to it is an
    # opaque identifier with no semantic relation to what it names. A question
    # therefore cannot be answered by describing the answer -- the code must be
    # discovered in one retrieval and then looked up in a second one.
    #
    # The tables are written as bare code:value lists on purpose: a table whose
    # prose resembles the question would be pulled in by chunk retrieval and the
    # indirection would collapse.
    _doc(
        "d9",
        "供应商编号管理.md",
        "云枢科技对芯片供应商采用内部编号管理，其主要AI训练芯片供应商的编号为 SUP-8802，"
        "该编号在采购系统中用于替代供应商名称。",
    ),
    _doc(
        "d10",
        "供应商注册信息.md",
        "供应商编号 SUP-8802 的企业注册地为 3202，主营AI训练芯片，供货周期为八周。",
    ),
    _doc(
        "d11",
        "地区代码对照表.md",
        "地区代码对照表：3201 对应南京，3202 对应无锡，3203 对应苏州，3204 对应常州，"
        "3205 对应南通。",
    ),
    _doc(
        "d12",
        "备件仓库编号.md",
        "华东智算中心的备件仓库采用内部编号管理，其中主仓库的编号为 WH-19，该仓库由云枢科技"
        "负责运营，主要承担服务器备件与网络模块的周转和存储。",
    ),
    _doc(
        "d13",
        "仓库编号对照.md",
        "仓库编号对照：WH-17 位于苏州，WH-18 位于常州，WH-19 位于合肥，WH-20 位于无锡。",
    ),
]


# --- distractor corpus -------------------------------------------------------
# The first real run came back 100% on all three arms, with 1.00 chain coverage
# for the native single pass. The cause was this fixture, not LightRAG: the eight
# core documents extract into a graph of 58 entities, so the default top_k=40
# handed the model ~40 entities and 63 of 74 relations -- about 70% of the whole
# graph, on every question. Nothing could be told apart.
#
# Multi-hop difficulty in a graph RAG is a function of GRAPH SIZE times RETRIEVAL
# SELECTIVITY. Document boundaries are irrelevant: putting each hop in its own
# document changes nothing once the graph is small enough for top-k to cover it.
#
# These distractors grow the graph until a top-k cut is genuinely selective. They
# are written as trade directories rather than prose because entity yield per
# token is what matters here: 30 dense documents buy the same graph growth as
# roughly 120 narrative ones, at about a quarter of the extraction cost.
#
# Two invariants keep them from contaminating the measurement, both asserted in
# selftest: no distractor contains a core chain entity or a gold string, and the
# city / trade vocabulary is disjoint from the core documents.

DISTRACTOR_DOCS = 30
_DISTRACTOR_COMPANIES_PER_DOC = 12

_DISTRACTOR_CITIES = (
    "宁波", "佛山", "泉州", "常州", "徐州", "温州", "东莞", "烟台", "潍坊", "洛阳",
)
_DISTRACTOR_TRADES = (
    ("食品加工", "预制菜与冷链配送"),
    ("纺织服装", "功能性面料"),
    ("医药流通", "冷链药品配送"),
    ("家居建材", "定制橱柜"),
    ("农业机械", "小型收割机"),
    ("物流仓储", "智能分拣线"),
    ("环保水务", "工业废水处理设备"),
    ("酒店餐饮", "连锁商务酒店"),
    ("汽车零部件", "轻量化结构件"),
    ("包装印刷", "纸浆模塑制品"),
)
_DISTRACTOR_NAME_PARTS = ("昌", "泰", "丰", "瑞", "康", "盛", "嘉", "恒", "润", "铭", "锦", "宏")
_DISTRACTOR_SUFFIXES = ("实业", "供应链", "制造", "产业", "工贸")
_DISTRACTOR_REGIONS = ("华南", "西南", "华北", "西北", "东北", "华中", "东南")


def _company_name(serial: int, city: str) -> str:
    """Unique company name per serial.

    The three morphemes are base-12 digits of the serial, so names stay distinct
    up to 12**3 = 1728 serials. A repeated name would merge two graph nodes and
    shrink the very graph these documents exist to grow.
    """
    first = _DISTRACTOR_NAME_PARTS[serial % 12]
    second = _DISTRACTOR_NAME_PARTS[(serial // 12) % 12]
    third = _DISTRACTOR_NAME_PARTS[(serial // 144) % 12]
    return f"{city}{first}{second}{third}{_DISTRACTOR_SUFFIXES[serial % len(_DISTRACTOR_SUFFIXES)]}"


def _build_distractors(count: int) -> list[tuple[str, str, str]]:
    documents: list[tuple[str, str, str]] = []
    for index in range(count):
        city = _DISTRACTOR_CITIES[index % len(_DISTRACTOR_CITIES)]
        trade, product = _DISTRACTOR_TRADES[index % len(_DISTRACTOR_TRADES)]
        entries: list[str] = []
        for slot in range(_DISTRACTOR_COMPANIES_PER_DOC):
            serial = index * _DISTRACTOR_COMPANIES_PER_DOC + slot
            company = _company_name(serial, city)
            region = _DISTRACTOR_REGIONS[serial % len(_DISTRACTOR_REGIONS)]
            partner = f"{region}联运仓储"
            year = 2017 + serial % 7
            amount = 860 + (serial * 37) % 5200
            entries.append(
                f"{company}主营{product}，{year}年与{partner}签订{amount}万元的"
                f"运输服务合同，在{city}设有{1 + serial % 5}个经营网点。"
            )
        text = f"{city}{trade}行业服务商名录（第{index + 1}期）：" + "".join(entries)
        documents.append(_doc(f"x{index:04d}", f"distractor/{trade}-{index:04d}.md", text))
    return documents


DOCUMENTS: list[tuple[str, str, str]] = CORE_DOCUMENTS + _build_distractors(DISTRACTOR_DOCS)


@dataclass
class EvalItem:
    """One evaluation question.

    hops: minimum number of dependent retrieval steps needed.
        1 = the asked entities are named directly in the question (controls and
            simple comparisons); these exist to prove the loop does not regress
            the easy cases.
        0 = thematic/abstract: nothing is named, so there is no chain to walk and
            no `chain` to measure. These are the questions that expose graph
            hygiene problems -- a query with no entity to match falls back on
            generic phrases, which is exactly what a boilerplate hub is.
    chain: the intended entity chain, used as a retrieval diagnostic rather than
        as a scoring signal. If the accumulated context never mentions a link,
        the answer failure is a retrieval failure, not a reasoning failure.
        Empty for thematic items, and `chain_reach`/`chain_coverage` then report
        1.0 -- callers must exclude those items from chain-based aggregates
        rather than average in a meaningless 1.0 (see run.py).
    gold: strings the final answer must contain.
    min_gold_hits: how many of `gold` must appear. 0 means all of them. A thematic
        answer is prose, so demanding every listed term is a coin flip on
        phrasing; requiring 2 of 3 tests that the answer is about the right thing.
    """

    qid: str
    question: str
    gold: list[str]
    hops: int
    kind: str
    chain: list[str] = field(default_factory=list)
    min_gold_hits: int = 0


EVAL_SET: list[EvalItem] = [
    EvalItem(
        qid="Q1",
        question="运营华东智算中心的公司，其AI芯片供应商的总部在哪个城市？",
        gold=["无锡"],
        hops=2,
        kind="bridge",
        chain=["华东智算中心", "云枢科技", "星曜半导体", "无锡"],
    ),
    EvalItem(
        qid="Q2",
        question="曜光系列AI芯片的晶圆代工方在2024年遇到了什么问题？",
        gold=["良率"],
        hops=2,
        kind="bridge",
        chain=["曜光", "星曜半导体", "中芯集成", "良率"],
    ),
    EvalItem(
        qid="Q3",
        question="运营华东智算中心的公司，其芯片供应商的HBM供应商正在扩产哪条产线？",
        gold=["合肥二厂", "HBM2E"],
        hops=3,
        kind="bridge",
        chain=["华东智算中心", "云枢科技", "星曜半导体", "长鑫存储", "合肥二厂"],
    ),
    EvalItem(
        qid="Q4",
        question="云枢科技和星曜半导体的总部各在哪个城市？",
        gold=["合肥", "无锡"],
        hops=1,
        kind="comparison",
        chain=["云枢科技", "星曜半导体"],
    ),
    EvalItem(
        qid="Q5",
        question="哪家公司的算力扩容因为芯片良率问题被推迟了？",
        gold=["云枢科技"],
        hops=3,
        kind="bridge",
        chain=["良率", "中芯集成", "星曜半导体", "云枢科技"],
    ),
    EvalItem(
        qid="Q6",
        question="长鑫存储扩建的HBM2E产线位于哪里？",
        gold=["合肥"],
        hops=1,
        kind="control",
        chain=["长鑫存储", "合肥二厂"],
    ),
    # --- thematic: nothing is named, so there is no chain to walk --------------
    # These exist because a configuration can look perfect on the entity items and
    # still be broken here. MIN_RERANK_SCORE=0.05 was tuned on the six entity
    # questions and then filtered EVERY chunk on a thematic one, leaving answers
    # assembled from LLM-written entity descriptions with no source text behind
    # them. One query type is not enough to validate a retrieval setting.
    EvalItem(
        qid="T1",
        question="文档中反复出现的合作和供应模式是什么样的？",
        gold=["联运仓储", "运输服务合同", "名录"],
        hops=0,
        kind="thematic",
        min_gold_hits=2,
    ),
    EvalItem(
        qid="T2",
        question="文档中的公司扩张产能时，可能受到哪些上游环节的制约？",
        gold=["良率", "交付", "HBM"],
        hops=0,
        kind="thematic",
        min_gold_hits=2,
    ),
    EvalItem(
        qid="T3",
        question="这批文档整体上涉及哪些行业？",
        gold=["食品加工", "纺织服装", "医药流通"],
        hops=0,
        kind="thematic",
        min_gold_hits=2,
    ),
    EvalItem(
        qid="T4",
        question="哪些因素会影响城市风速预报的准确性？",
        gold=["建筑物密度", "雷达", "数值模式"],
        hops=0,
        kind="thematic",
        min_gold_hits=2,
    ),
    # --- indirect reference: the chain cannot be reached by describing it --------
    # In every chain above, each link's description mentions the next one, so a
    # single pass that over-retrieves reaches the end. Here the last step is an
    # opaque code resolved only by a lookup table, so the answer is not stated in
    # any entity's description. These are the questions that can distinguish
    # "retrieval is generous" from "retrieval walks a chain".
    EvalItem(
        qid="I1",
        question="云枢科技的主要芯片供应商，其注册地在哪个城市？",
        gold=["无锡"],
        hops=3,
        kind="indirect",
        # SUP-8802 and 3202 are the hops that must be discovered; whether the
        # extractor turns them into graph nodes is itself part of what is measured,
        # and chain_reach reports it honestly rather than assuming.
        chain=["云枢科技", "SUP-8802", "3202", "无锡"],
    ),
    EvalItem(
        qid="I2",
        question="华东智算中心的备件仓库位于哪个城市？",
        gold=["合肥"],
        hops=2,
        kind="indirect",
        chain=["华东智算中心", "WH-19", "合肥"],
    ),
]


def corpus_texts() -> list[str]:
    return [text for _, _, text in DOCUMENTS]


def corpus_ids() -> list[str]:
    return [doc_id for doc_id, _, _ in DOCUMENTS]


def corpus_paths() -> list[str]:
    return [path for _, path, _ in DOCUMENTS]


def normalize(text: str) -> str:
    """Strip whitespace so Chinese/English spacing differences never fail a match."""
    return "".join(text.split()).lower()


def score_answer(answer: str, item: EvalItem) -> bool:
    """Containment scoring.

    Entity questions must contain every gold string (they are short and
    unambiguous). Thematic questions must contain `min_gold_hits` of theirs, since
    their answers are prose.
    """
    if not answer:
        return False
    normalized = normalize(answer)
    hits = sum(1 for gold in item.gold if normalize(gold) in normalized)
    required = item.min_gold_hits or len(item.gold)
    return hits >= required


def chain_items() -> list[EvalItem]:
    """Items a chain-based metric can be averaged over."""
    return [item for item in EVAL_SET if item.chain]


def thematic_items() -> list[EvalItem]:
    """Items with no chain: the query type that exposes graph hygiene."""
    return [item for item in EVAL_SET if not item.chain]


def chain_coverage(context: str, item: EvalItem) -> float:
    """Fraction of the intended chain that appears in the retrieved context.

    Retrieval diagnostic, not a score: a low value means the loop never saw the
    bridge entity, so no amount of prompting could have answered the question.

    Note what this does and does not measure. It searches the serialized context,
    which includes entity descriptions -- and those are LLM-written summaries that
    fold in neighbouring facts (星曜半导体's description literally states that its
    HBM comes from 长鑫存储). So a chain link can be credited here without its node
    ever having been retrieved. `chain_reach` measures the stricter thing.
    """
    if not item.chain:
        return 1.0
    normalized = normalize(context)
    hit = sum(1 for name in item.chain if normalize(name) in normalized)
    return hit / len(item.chain)


def chain_reach(reached: Iterable[str], item: EvalItem) -> float:
    """Fraction of the chain retrieved as a graph element (node or edge endpoint).

    The stricter counterpart to `chain_coverage`: it counts only what retrieval
    actually returned, never what a description happens to mention. When the two
    diverge, the context looks complete while the graph walk was not -- which is
    precisely how a 58-entity corpus made every multi-hop question look trivial.
    """
    if not item.chain:
        return 1.0
    names = {str(name) for name in reached if name}
    hit = sum(1 for name in item.chain if name in names)
    return hit / len(item.chain)
