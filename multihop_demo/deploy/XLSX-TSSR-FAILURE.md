# 为什么 10 MB 的 TSSR xlsx 在图谱构建时失败

> **更新：已拿到失败日志 `extract LLM func: Worker execution timeout after 1200s`。**
> 这**推翻了"只是量太大"的初判**——真正的机制是**单次抽取调用跑不完**。见第零节。

---

## 零、真正的失败机制（按日志定位）

### 日志里的三个超时是一个层级关系，不是三个独立限制

`lightrag/utils.py:1248-1255`：

```python
max_execution_timeout = llm_timeout * 2      # "Reserved timeout buffer for low-level retry"
max_task_duration     = llm_timeout * 2 + 15
```

日志里对应的名字（`utils.py:2057-2061`）：

| 日志字段 | 变量 | 含义 |
|---|---|---|
| `Func:` | `llm_timeout` | **HTTP 层**单次调用超时 |
| `Worker:` | `max_execution_timeout` | `asyncio.wait_for` 看门狗，**= 2 × Func** |
| `Health Check:` | `max_task_duration` | = 2 × Func + 15 |

所以：

> **`Worker execution timeout after 1200s` ⇒ 你们的 `LLM_TIMEOUT=600`**
> 含义是：这次调用的 **HTTP 层连续两次各跑满 600 秒都没返回**，在第三次重试飞行中时，
> 1200 秒的看门狗把整个 worker 掐掉了（重试策略是 `stop_after_attempt(3)`，
> 且会重试 `APITimeoutError`，见 `llm/llm/openai.py:289-297`）。

**这不是"块太多做不完"，而是"一个块的一次抽取调用，600 秒都跑不完"。**

### 实测：一个 TSSR 表格块的抽取要多久

用 LightRAG 真实抽取路径，单文档、无并发的条件下计时（跑在 **DeepSeek** 这种快速云 API 上）：

| 块类型 | 输入字符 | **抽取耗时** | 产出实体 |
|---|---|---|---|
| **TSSR 表格块**（约 30 行同构记录） | 1 831 | **116.2 s** | **60** |
| 散文块 | 4 421 | 80.8 s | 68 |

**表格块字符数只有散文块的 41%，耗时反而多 44%。** 原因很直白：抽取器把每一行当一条独立记录，
一个 1200-token 的表格块就产出 60 个实体——**生成这些实体本身要花掉大部分时间**。

### 算术闭合

```
内网模型比 DeepSeek 慢 ~5 倍  →  116s × 5 ≈ 580s   （正好顶到 600s 的 HTTP 超时）
第一次超时 → 重试 → 第二次再 600s → 1200s 看门狗开火
再叠加 MAX_ASYNC_LLM=4 对串行内网服务端的争抢，墙钟时间还会成倍放大
```

### ⚠️ 一个必须纠正的直觉：不要靠调大 `LLM_TIMEOUT` 解决

V1 的 `env.template` 里 `LLM_TIMEOUT=300`，而你们的报错显示 1200s ⇒ **有人已经把它调到了 600**。
这个动作**只会让失败慢一倍**：`Worker = 2 × Func`，把 Func 调大，看门狗跟着变大，
但模型速度没有任何变化——原本 600s 失败，现在 1200s 失败，而日志里那次调用已经被耗掉了 20 分钟。
**该调的是每次调用要做的功，不是允许它做多久。**

---

## 一、结论先行

xlsx 的解析路径是 `lightrag/parser/legacy/extractors.py::_extract_xlsx`，它有两个在生产里会致命的性质：

1. **`load_workbook` 被调用两次**（一次 `data_only=True` 取值，一次 `data_only=False` 取公式），
   而且**刻意不用 `read_only=True`**（源码注释承认"doubles peak memory/parse cost"）。
   于是整个工作簿在内存里被物化**两份**。
2. **它会遍历每张表的整个 `max_row × max_column` 矩形**。而 `max_row` 不等于"有数据的最后一行"——
   它是 Excel 记录的**使用范围**。一个格式化的空单元格落在第 1 048 576 行（**导出文件的常见残留**），
   就会让解析器处理一百万行空行。

TSSR 恰好同时踩中这两点：**sheet 多、行多、且来自工具导出**。

---

## 二、复现数据（本机实测，非估算）

### 模式 A：文本密集、形状正常 —— 不是报错，而是**做不完**

一个 7.4 MiB、10 个 sheet 的 TSSR 形状工作簿：

| 指标 | 实测 |
|---|---|
| ZIP 解压预算 | **通过**（18 成员 / 63.2 MiB / 8.5×） |
| 解析耗时 | 10.3 s |
| **峰值内存** | **120 MiB → 1056 MiB**（7.4 MiB 的文件吃 1 GB） |
| 抽取文本 | 8.1 MiB / 174 790 行 |
| **分块数** | **5 118** |
| **抽取调用数** | **~10 236**（含 gleaning 第二遍） |
| **预计耗时** | **~14 小时**（4 并发、20 s/次）；V1 默认 `MAX_PARALLEL_INSERT=3` → **~19 小时** |

按 10 MB 线性外推：**~1.4 GB 内存、~7 000 块、~14 000 次调用、~19 小时。**

**跑不完不是"报错"，但最终会变成报错**：抽取的 LLM worker 有超时（`Func: 300s / Worker: 600s`），
七千个块里必然有一些超时或触发限流重试耗尽 → 文档被记为 FAILED。

### 模式 B：幽灵单元格 —— **100 KB 的文件就能炸**

一个 **0.1 MiB（101 KiB）**、只在第 1 048 576 行有一个格式残留的工作簿：

| 指标 | 实测 |
|---|---|
| ZIP 解压预算 | **通过**（0.7 MiB / 7.4×）——**不是 zip-bomb** |
| **解析耗时** | **322.7 s（5.4 分钟）** |
| **峰值内存** | **114 → 6 972 MiB（6.8 GB）** |
| 产出行数 | **1 050 608**（几乎全是空行） |
| **分块阶段** | **崩溃**：`ValueError: Regex error while tokenizing: Max stack size exceeded for backtracking` |

最后一个错误来自 tiktoken：一百万个连续换行触发了它正则引擎的回溯栈上限。
**它出现在分块步骤，也就是"图谱构建"阶段内部**——与你们的报障位置一致。

### 清理后（同一个文件）

| | 原始 | 清理后 |
|---|---|---|
| 解析耗时 | 322.7 s | **0.2 s** |
| 峰值内存 | 6 972 MiB | **133 MiB** |
| 输出行数 | 1 050 608 | **2 034** |
| 分块 | **崩溃** | **59 块** |
| 预计抽取 | 无法开始 | ~0.2 小时 |

**清理只花了 1.27 秒**（丢掉 1 048 574 个空行，文件大小不变——那些行本来就没有数据）。

---

## 三、你现在该做的第一步：把失败原因那一行找出来

两种模式的日志特征完全不同，一条命令就能区分（在仓库根目录）：

```bat
findstr /I "Refusing Max stack FAILED" lightrag.log
```

| 日志里出现 | 结论 | 对应上面 |
|---|---|---|
| `Max stack size exceeded for backtracking` | 幽灵单元格撑爆了使用范围 | **模式 B** |
| `Refusing ... declares ... uncompressed bytes` | 解压预算拒绝（>512 MB 或 >100× 或 >10000 成员） | 预算门禁 |
| 只有超时 / 限流 / `Failed to extract` | 块数太多做不完 | **模式 A** |
| 什么都没有，文档卡在 `processing` | 仍在磨（七千块是小时级） | **模式 A** |

---

## 四、诊断那一个文件（不花任何 token）

`multihop_demo/xlsx_probe.py` **可以当独立脚本用**（不依赖 `multihop_demo` 包，
只用到你们已有的 `lightrag` 与 `openpyxl`）。把这一个文件放到仓库根目录，然后：

**第一步：只看元信息（安全，0.3 秒，不物化任何单元格）**

```bat
.\.venv\Scripts\python.exe xlsx_probe.py "D:\path\to\your-tssr.xlsx" --no-parse
```

它会打印 ZIP 成员数 / 声明的解压总量 / 压缩比 / 最大成员 / 内嵌图片 / **预算判定**，
然后**用 `read_only=True` 读每张表的声明范围**——这一步不解压也不建单元格对象，
所以哪怕 `max_row` 是一百万也是瞬时完成。它会直接把可疑的表列出来：

```
== 1b. Declared sheet ranges (read_only: no cells materialized)
   sheets               : 11
   declared cells total : 67,120,522
   SUSPICIOUS (>200k cells) -- each walks the full rectangle TWICE:
     隐藏残留    1,048,576 rows x 64 cols = 67,108,864 cells
```

**在内存紧的机器上，先只跑这一步**。上面的输出就是结论。

**第二步（可选，确认体量）：完整解析**

```bat
.\.venv\Scripts\python.exe xlsx_probe.py "D:\path\to\your-tssr.xlsx"
```

它会真的跑一遍解析器（耗时、峰值内存、产出行数、sheet 数）与分块器（块数、块 token 分布），
最后给出**这个文档要花多少次抽取调用、多少小时**。

> ⚠️ 如果第一步标出了可疑的表，**第二步会吃掉数 GB 内存**（实测 100 KB 的文件吃 6.8 GB、
> 耗时 5.4 分钟）。所以要么先清理、要么在内存充裕的机器上跑。


---

## 五、修复（按已确认的机制排序）

### A. 先降"每次调用的功"——这是失败的直接原因

#### A1. 最外科的一刀：调低"每次响应允许输出多少条记录"

生成时间 ≈ 输出 token 数，而输出 token 数**被这三个上限直接卡住**（`lightrag.py:768-780`）：

| 环境变量 | 默认 | 含义 |
|---|---|---|
| `MAX_EXTRACTION_ENTITIES` | 40 | 每次响应最多输出多少**实体**行 |
| `MAX_EXTRACTION_RECORDS` | 100 | 每次响应最多输出多少**实体+关系**行 |
| `MAX_GLEANING` | 1 | 每个块额外再跑一遍抽取（额外一次调用） |

实测：一个 60 行的 TSSR 表格块，抽取响应是 **3 770 / 4 985 token** —— 正是被这两个上限卡出来的量级。
**把上限调小，输出就变短，生成时间近似按比例下降**；而且因为 TSSR 的行本来就高度重复，
少抽一些反而是在帮你过滤噪声。

| 变量 | 现在 | 建议 | 预期效果 |
|---|---|---|---|
| `MAX_EXTRACTION_ENTITIES` | 40 | **15** | 每次响应的输出 token 降到约 1/3 |
| `MAX_EXTRACTION_RECORDS` | 100 | **35** | 同上 |
| `MAX_GLEANING` | 1 | **0** | 调用**次数**减半 |

#### A2. 配合调小块

| 环境变量 | 现在 | 改成 | 理由 |
|---|---|---|---|
| `CHUNK_SIZE`（F 分块器另加 `CHUNK_F_SIZE`） | 1200 | **500** | 块内表格行数降到约 1/3 → 实体数随之下降 → 输出更短、输入 prefill 也更快 |

**A1 与 A2 是同一件事的两个方向**：A1 限制"一次抽多少"，A2 限制"一次喂多少"。
两个一起做，单次调用的输出可以从 4 000–5 000 token 降到 1 200–1 800 token。

代价是块数变多（调用数上升），但因为每次调用不再超时，**总墙钟时间通常是下降的**。
`chunk_overlap_token_size` 保持 100 即可。


### B. 把并发降到内网服务端能承受的水平

| 环境变量 | 现在 | 先试 |
|---|---|---|
| `MAX_ASYNC_LLM` | 4 | **1–2** |
| `MAX_PARALLEL_INSERT` | 3 | **1** |

如果内网 LLM 服务端是**串行**的（单 GPU、单 worker），4 个并发请求会让每次调用的**墙钟时间放大数倍**——
请求在排队，但你看到的是"这次调用跑了很久"。**先把它降到 1，量出单次真实耗时，再逐步加回去。**

这是最容易忽略的一条：把并发从 4 降到 1，单次延迟会立刻改善，但总吞吐不一定变差（服务端本来就串行）。

### C. 用更快的模型专做抽取（如果内网有多个模型）

LightRAG 支持**按角色**指定模型，抽取和作答可以分开：

```bat
EXTRACT_LLM_MODEL=<更快/更小的那个模型>
EXTRACT_LLM_TIMEOUT=600
QUERY_LLM_MODEL=<更强的那个，留给作答>
```

另外**确认内网模型是不是 thinking/推理模型**：如果它先输出大段推理再出内容，
那 600 秒里大部分被推理吃掉，真正的抽取还没开始。能关就关（多数 OpenAI 兼容服务端有开关）。

### D. 诊断：先量出你们内网的单次抽取真实耗时

这一步决定上面三项该怎么取值。它需要 `multihop_demo/`（V2 自带；V1 请把 V2 里的这个目录整个拷过去，约 250 KB）。
把下面内容存成仓库根目录的 `llm_time_probe.py`：

```python
import asyncio, time
from dotenv import load_dotenv
from multihop_demo.config import build_llm, build_rag

# 用"表格形状"的文本，因为表格块才是慢的那种；60 行 ≈ 一个 1200-token 块
DENSE = "\n".join(
    f"杭州ZJ{1000 + i}-{i % 90}\t杭州{i % 7}区{i}号站\t{120 + i * 0.001:.6f}\t"
    f"{30 + i * 0.001:.6f}\t第三方\t符合"
    for i in range(60)
)

async def main():
    load_dotenv(".env")
    rag = build_rag("./tmp_timeprobe", llm_model_func=build_llm())
    await rag.initialize_storages()
    try:
        started = time.monotonic()
        await rag.ainsert([DENSE], ids=["probe"], file_paths=["probe.txt"])
        print(f"一次表格块抽取: {time.monotonic() - started:.1f}s")
    finally:
        await rag.finalize_storages()

asyncio.run(main())
```

跑法（**先降并发再跑，两次对比**）：

```bat
set MAX_ASYNC_LLM=1 && set MAX_PARALLEL_INSERT=1 && .\.venv\Scripts\python.exe llm_time_probe.py
set MAX_ASYNC_LLM=4 && set MAX_PARALLEL_INSERT=3 && .\.venv\Scripts\python.exe llm_time_probe.py
```

**两次的差值就是并发争抢的代价。** 判据：

| 单次耗时（并发 1） | 结论 | 该做 |
|---|---|---|
| < 100 s | 单次没问题，失败来自并发争抢 | **B** |
| 100–400 s | 临界 | **A + B** |
| > 400 s | 单次就快顶到 600s | **A + C**，且 `LLM_TIMEOUT` 保持 600 别再调大 |

---

### 以下是解析/体量层面的处理，与上面的超时是独立的两件事

### 1. 清掉幽灵行与空列（推荐先做）

```bat
.\.venv\Scripts\python.exe xlsx_probe.py "D:\path\to\your-tssr.xlsx" --clean "D:\path\to\tssr-clean.xlsx"
```

用 `read_only=True` 重写一遍，只保留**真正有值的行**，并重置声明范围——相当于 Excel 里
"删掉末尾的幽灵行再保存"，但可靠。然后重新上传清理后的文件。

### 2. 按 sheet 拆成多个文档（强烈建议）

即使清理干净了，一个 10 MB 的 TSSR 仍然是**五到七千块**的单一文档，意味着：
- 一次失败要重来（没有中间产出可用）
- 单文档的进度不可见
- 任何一块超时都可能让整篇 FAILED

按 sheet（或按业务主题）拆成 10–30 个独立文档上传，每篇只有几十到几百块：
**失败被隔离，进度可见，而且可以并行。**

### 3. 如果一定要整本上传

**注意方向**：早期版本这里建议把块调大以减少调用数——**那是错的，会加重你们的超时**。
块更大 → 一次要抽的实体更多 → 单次响应更长 → 生成更久 → 更容易撞 600s。
在遇到 `Worker execution timeout` 的场景下，**块必须调小**（见第五节 A2），
而不是调大。调用数上升是必然代价，靠 `MAX_GLEANING=0` 抵消一半。

| 环境变量 | 默认 | 建议 | 效果 |
|---|---|---|---|
| `MAX_GLEANING` | 1 | **0** | 抽取调用数**减半**（这是唯一能"减调用数又不加长单次"的开关） |
| `CHUNK_SIZE` / `CHUNK_F_SIZE` | 1200 | **500**（调小！） | 单次输出更短 → 不再超时；代价是块数上升 |
| `MAX_PARALLEL_INSERT` | 3 | 见第五节 B（通常是**调小**） | 并发要匹配内网服务端的承受力，不是越大越好 |

这些只是让它**跑得完**，不改变下面这个问题。

---

## 六、更根本的一点：TSSR 这种表**天生不适合直接做图谱**

即使跑通，结果也不会好。原因是抽取器把每个表格行当**散文**处理：

- TSSR 里成百上千行是**近乎同构的记录**（站点编号 / 城市 / 厂家 / 结论 反复出现）
- 抽取器会为每行生成实体与关系 → 海量**近重复实体**（每个站点编号都可能成为一个节点）
- 而那些**反复出现的列值**（厂家名、结论词、城市名）会变成**超高度数的样板枢纽**

这不是猜测：我在自造语料上实测过同一机制——7 个反复出现的`{地区}联运仓储`变成了度数 52–54 的枢纽，
每个无条件往上下文里灌 50 条边，**清理它们让主题型查询的上下文下降 30–62%**。
TSSR 的行级记录就是同一类东西，只是规模大得多。

**所以更该做的是先降维**：把每个站点的勘察结论、异常项、遗留问题这些**有语义的部分**提取成文本再入库，
而不是把几百行坐标和型号塞给抽取器。图谱的价值在"谁和谁有关系、有什么问题"，不在"某站点的方位角是 30 度"。

---

## 七、那三样东西怎么拿（照抄即可）

### ② 先拿最省事的：日志里那一行 —— 不用装任何东西

```bat
cd /d <你的仓库根目录>
findstr /I "new workers initialized" lightrag.log
```

会看到类似：

```
extract LLM func: 4 new workers initialized (Timeouts: Func: 300s, Worker: 600s, Health Check: 615s)
```

**记下 `Func` 和 `Worker` 这两个数字**——它们直接告诉你们当前生效的 `LLM_TIMEOUT`（`Func`）
和看门狗（`Worker`，应为 `Func` 的 2 倍）。如果 `Func` 是 600，就证明有人把它从 300 调大过。

### ① 和 ③ 一起拿：`llm_time_probe-standalone.py`

把 `llm_time_probe-standalone.py` 放到仓库根目录（**不依赖 multihop_demo**），然后**跑两次**：
一次把并发压到 1，一次恢复到 4。两次的差值就是"排队"的代价。

cmd.exe：

```bat
cd /d <你的仓库根目录>

set MAX_ASYNC_LLM=1
set MAX_PARALLEL_INSERT=1
.venv\Scripts\python.exe llm_time_probe-standalone.py

set MAX_ASYNC_LLM=4
set MAX_PARALLEL_INSERT=3
.venv\Scripts\python.exe llm_time_probe-standalone.py
```

PowerShell：

```powershell
cd <你的仓库根目录>
$env:MAX_ASYNC_LLM="1"; $env:MAX_PARALLEL_INSERT="1"; .\.venv\Scripts\python.exe llm_time_probe-standalone.py
$env:MAX_ASYNC_LLM="4"; $env:MAX_PARALLEL_INSERT="3"; .\.venv\Scripts\python.exe llm_time_probe-standalone.py
```

它一次给出两段：

- **测量 A（裸吞吐）**：模型名、耗时、`completion_tokens`、**tokens/s**，
  以及**这是不是 thinking 模型**（看 `reasoning_tokens` 和响应里有没有 `reasoning_content`）
- **测量 B（真实抽取）**：用你们的配置插入**一个 TSSR 形状的表格块**（60 行 ≈ 1200 token），
  计时并数出产出实体数 —— 这是与失败那次**完全相同**的代码路径

> 测量 B 需要 embedding 端点可用（流水线本来就需要它）。如果 embedding 报错，
> `elapsed` 仍然反映 LLM 抽取时间，实体数一般也是准的，但会在输出里看到 `402` 之类的错误。

### ③ 关于 thinking 模型：这一条我自己的环境就先踩了

我在自己的 DeepSeek 配置上跑这个探针，测量 A 的结果是：

```
completion_tokens  : 800
reasoning_tokens   : 800   <-- 整个输出预算 100% 被推理吃掉
throughput         : 128.2 tokens/s
```

**800 个输出 token 全部是推理，零内容。** 对抽取任务来说这些推理 token 是**纯延迟**。
所以务必看测量 A 里的 `reasoning_tokens` 和 `reasoning_content`：

- 如果内网模型是 thinking 模型，**先想办法关掉它**（多数 OpenAI 兼容服务端有开关，
  例如 `chat_template_kwargs.enable_thinking=false` 或部署时的 `--reasoning-parser` 配置）。
  这一步通常比调任何超时都有效。
- 如果关不掉，就要靠减小 `CHUNK_SIZE`（F 分块器另加 `CHUNK_F_SIZE`） 让单次调用更快结束，而不是等它。

### 三样齐了之后怎么用

| 测量 B 的 elapsed（并发 1） | 并发 1 vs 4 的差值 | 结论 | 动作 |
|---|---|---|---|
| < 100s | 小 | 模型够快 | 问题在别处，先看第 零 节的机制是否与你们的 `Func` 数字吻合 |
| < 100s | **大** | **排队** | 降 `MAX_ASYNC_LLM` 到 1–2、`MAX_PARALLEL_INSERT` 到 1 |
| 100–400s | 任意 | 临界 | `CHUNK_SIZE`（F 分块器另加 `CHUNK_F_SIZE`）→500~600、`MAX_GLEANING=0`，并发降到 1–2 |
| > 400s | 任意 | 模型本身慢 | 上面全做 **+ 关 thinking / 换更快的抽取模型**（`EXTRACT_LLM_MODEL`） |

**无论哪种情况，都不要靠调大 `LLM_TIMEOUT`** —— 看门狗是它的 2 倍，调大只是让失败更晚发生。

---

## 八、现状小结

**已确认**（来自日志 `extract LLM func: Worker execution timeout after 1200s`）：

- 失败发生在**抽取阶段**，不是解析阶段
- 机制是**单次调用跑不完**：HTTP 层两次各 600s 未返回，1200s 看门狗开火
- 反推出你们的 `LLM_TIMEOUT=600`（`Worker = 2 × Func`）
- 一个 TSSR 表格块在**快速云 API** 上要 116s、产出 60 个实体

**还需要三样**（决定 A/B/C 各自取什么值）：

1. **那台机器上跑 `llm_time_probe.py` 的结果**（并发=1 与并发=4 各一次）——
   这是唯一能把"模型慢"和"并发争抢"分开的证据
2. **服务端日志里 `extract LLM func: N new workers initialized (Timeouts: Func: Xs, Worker: Ys, ...)` 那一行**——
   确认 X 是不是 600
3. **内网 LLM 的吞吐**：模型名、是否 thinking 模型、大概多少 tokens/s（服务端日志或运维能查到）

**顺带值得做的**（与超时无关，但决定图的质量）：

4. `xlsx_probe.py <file> --no-parse` 的输出——确认有没有幽灵单元格那种病态 sheet
5. 那个工作簿的 sheet 数、单表最大行数、**是否内嵌照片**

