# V2 更新说明（相对 V1）

V1 = `lightrag-dev-bundle.zip`（纯仓库 + 预构建 WebUI + 现成索引 + Windows wheelhouse + 部署模板）。
V2 = 在此基础上**补入 `multihop_demo/` 全套工具**、**更新索引**、**更新检索配置与文档**。

**源码零改动**：V2 里的 `lightrag/` 与 V1 完全相同（同一个提交 `4d0afc1`），`git diff` 为空。
所有新增都在 `multihop_demo/` 这个新目录里。你可以只用其中想要的部分，不必接受任何对 LightRAG 本体的修改——因为没有。

---

## 一、V2 新增了什么

### 1. `multihop_demo/` —— 评测与调优工具（本次更新的主体）

| 命令 | 作用 | 成本 |
|---|---|---|
| `tune` | **检索配置扫描**：一次跑十几个配置，输出 reach / 实体数 / 关系数 / 上下文字符 / 延迟对比表 | **零生成 token**（见下） |
| `probe` | 判断一道题能否被单趟检索答出来（链实体的直接命中率与排名） | 仅 embedding |
| `clean-graph` | 报告并清理两种图缺陷：**高度数样板枢纽**与模式垃圾实体（默认 dry-run） | 零 LLM |
| `verify-embedding` | **校验 embedding 空间是否与索引一致**（重嵌入已存 chunk 并算余弦） | 仅 embedding |
| `eval` | 三臂对比（原生单趟 / k跳扩张 / agentic 循环），真实调用生成模型 | 有 token 成本 |
| `hotpot` | HotpotQA 真实多跳基准：建库 + 评测 | 有 token 成本 |
| `index` / `prune` / `check` / `ask` / `selftest` | 建索引、清理失败文档、端点自检、单问、离线自检（41 条断言，无需 key） | — |

**`tune` 为什么是零生成 token**：`aquery_data` 本身停在生成之前，而 `tune` 把查询关键词抽取**一次**后注入到每个配置（`QueryParam.ll_keywords`），所以关键词那次 LLM 调用也不重复。实测 19 个配置 × 12 道题 = **43 秒**。这让"改配置 → 量效果"变成一个可以随便跑的循环。

### 2. 索引已更新

| | 节点 | 边 |
|---|---|---|
| V1 索引 | 554 | 1774 |
| **V2 索引** | **550** | **1354** |

差异来自 `clean-graph` 清掉的 **30 个实体 / 461 条边**：其中 8 个是**样板枢纽**（7 个 `{地区}联运仓储` 度数 52–54，`运输服务合同` 度数 48）——它们是合成语料里重复句模板的产物，每个无条件往上下文里灌 50 条边。

**为什么这件事值得知道**：实测清理后，**主题型问题**（"文件里反复出现的合作模式是什么？"）的上下文字符下降 **30–62%**，而**点名实体的问题只降 2%**。原因是点名实体的问题取到的是相关实体、枢纽进不了 top-10；而主题型问题会去匹配"联运仓储/运输服务合同"这类**通用短语**，正是枢纽的本质。**真实语料里的等价物是合同模板、标准条款、"XX部/XX中心"这类组织短语。**

### 3. 检索配置已更新（`.env` 里，`env.template` 有注释）

| | V1 | **V2** |
|---|---|---|
| `TOP_K` | 40 | **20** |
| `CHUNK_TOP_K` | 20 | **10** |
| `MAX_ENTITY_TOKENS` | 6000 | **3000** |
| `MAX_RELATION_TOKENS` | 8000 | **4000** |
| `SUMMARY_LANGUAGE` | English | **Chinese** |
| `RERANK_BINDING` | jina | `null`（见下） |

实测依据（12 道题：6 点名实体 + 4 主题型 + 2 间接指代）：

| 配置 | 链可达度 reach | 关系数 | 上下文字符 |
|---|---|---|---|
| `k10` | 0.80 | 42.2 | 11 472 |
| **`k20 + 上述上限`（V2 部署值）** | **0.91** | 65.1 | **17 090** |
| `k40`（V1 默认） | 0.91 | 140.8 | 39 434 |

即：**V1 的 `k40` 用 2.3 倍上下文换到的 reach，V2 用 `k20 + token 上限` 就拿到了**（39 434 → 17 090 字符，**−57%**），且 `eval` 实测准确率 **100%（12/12）**。

`SUMMARY_LANGUAGE=Chinese` 的理由：默认值是 English，中文语料会因此生成英文描述、甚至英文实体名（实测出现过 `Urban Wind Speed Forecasting System` 对应"城市风速预报系统"），**图谱被语言割裂**。注意它只对**后续抽取**生效；要让整个索引统一，需重建。

`RERANK_BINDING=null` 的理由：原配置指向 SiliconFlow 的 rerank，而该账号已欠费，日志里每次查询都是 `Rerank API error 402` 并降级为"用原始 chunk"——**只在日志里可见**。既然 `MIN_RERANK_SCORE=0.0` 时重排本来就只是重排序，索性关掉。**你们内网如果有重排服务，改回 `RERANK_BINDING=jina` 并指向内网地址即可。**

---

## 二、接内网要做的三件事（最重要）

### 1. 把两个 API 指向内网

`env.template` 里有现成的内网替换块（`# --- INTRANET: swap the three blocks above for these ---`）。只要满足**OpenAI 兼容**即可，模型本身是什么都行。

### 2. embedding 的模型名与维度必须与索引一致 —— **这一步错了，现成索引直接作废**

LightRAG 会把索引**钉死**在它的 embedding 空间上（模型名逐字比对 + 维度）。所以：

- 如果内网 embedding 就是 `BAAI/bge-m3` @ 1024：把 `EMBEDDING_MODEL` 写成**服务端暴露的那个名字**，`EMBEDDING_DIM=1024`，索引可直接用。
- **注意"逐字"**：`bge-m3` ≠ `BAAI/bge-m3`。服务端要用 `--served-model-name` / `--model-id` 暴露成与 `EMBEDDING_MODEL` **完全相同**的字符串。
- 如果内网 embedding 是别的模型：**必须重建索引**（`EMBEDDING_MODEL`/`EMBEDDING_DIM` 改成内网的），原来那份 550 节点索引用不了。LightRAG 会**明确报错拒绝挂载**（不会静默降级），这是它做得对的地方。

**上线前先跑这个**（只花 embedding 的钱）：

```bash
./.venv/bin/python -m multihop_demo.run verify-embedding --sample 30
```

判据：`cosine >= 0.99`。实测同一模型下是 **0.99992**。如果通过，索引可直接复用；不通过就重建。

### 3. 如果内网能访问镜像站，还想要一个"不依赖任何外部 API"的兜底

V2 支持**本地跑 bge-m3**（`EMBEDDING_PROVIDER=local`），配套一个本地的 OpenAI 兼容 `/v1/embeddings` 端点（`multihop_demo/local_embedding_server.py`），LightRAG 完全感知不到区别。

**但 V2 的包里没有包含它需要的 2.3 GB 权重和 Windows 版 torch**（体积原因——你们内网本来就有 embedding 服务，用不上）。如果你需要这个兜底，告诉我，我单独打一个包：

- `torch` / `transformers` / `sentence-transformers` 的 Windows wheel（约 250–300 MB）
- `BAAI/bge-m3` 权重（约 2.1 GB）

---

## 三、两个必须知道的运行陷阱

### 1. embedding 挂了，LightRAG **不会报错**

这是本次排查出的**最危险**的行为：embedding 服务返回 402（欠费）时，LightRAG 的 server 会返回

```
HTTP 200
{"response": "No relevant context found for the query.", "llm_generated": false}
```

**调用方无法区分"服务商欠费"和"语料里真的没有"。** 日志里才有 `Query failed: Error code: 402`。

对策：`llm_generated: false` + 引用数为 0 时，**先查 embedding 服务，再怀疑语料**。V2 的 `check` 命令可以自检端点。

### 2. 别用 `doc_status` 判断"文档是否已索引"

本次实测：一次索引中途崩溃后，`doc_status` 里 **120 篇全部标记为 processed**，而实际只有 **3 篇**抽取完成。按 `doc_status` 判断的检查会报告"120 篇都已索引"，然后对着一个 10 节点的空图跑评测，**每道题都算 MISS 且不报任何错**。

V2 的判定改成查 **`full_entities` 抽取锚点**（抽取+合并完成后才写入），并在评测前加了一道**响亮的前置校验**：覆盖率不足直接拒绝评测。

---

## 四、Windows 上跑 `multihop_demo` 的注意点

1. **先把服务停掉再做索引侧的事**。`NetworkXStorage` 是单写者：server 正在跑时，不要用 `index` / `clean-graph` / `tune` 去动同一个 `working_dir`。
2. **`.env` 必须能被找到**。`lightrag` 在 import 时按**当前工作目录**加载 `.env`，所以要在仓库根目录下运行，或显式设 `WORKING_DIR` 与相关环境变量。
3. **两套环境变量名不要混**：
   - 库/SDK 侧：`LLM_BASE_URL` / `LLM_API_KEY` / `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY`
   - server 侧：`LLM_BINDING_HOST` / `LLM_BINDING_API_KEY` / `EMBEDDING_BINDING_HOST` / `EMBEDDING_BINDING_API_KEY` / `EMBEDDING_TOKEN_LIMIT`
   少写 server 侧的名字会导致 `EMBEDDING_BINDING` 落到默认的 `ollama` → `ModuleNotFoundError: No module named 'ollama'`。
4. **`.bat` 是 CRLF、纯 ASCII**（打包脚本会转换）。
5. 离线自检先跑这个，不需要任何 key：

```bash
./.venv/bin/python -m multihop_demo.run selftest      # 41 条断言
./.venv/bin/python -m multihop_demo.run eval --mock   # 三臂流程，全用假件
```

---

## 五、V2 里那套"多跳"结论（供二次开发参考）

一句话：**LightRAG 的查询期是严格单趟，没有自主规划下一跳**。它的一次查询 = 向量匹配 + **命中集合的关联边一次批量展开（固定 1 跳、无上限扇出）** + chunk 向量检索。

- 真正的多层 BFS 原语（`get_knowledge_graph(max_depth=3)`）**存在但不被检索路径调用**，只有图谱可视化 API 用。
- 所以多跳的"内容"主要是在**构建期**灌进实体描述的（LLM 摘要会折叠邻居事实）——取到一个节点就白送一条两跳外的关系。
- 实测（自造语料 12 题）：**原生单趟 100%**；我四次尝试设计"必须多跳"的题都没能让它失败。
- 实测（HotpotQA 真实段落 120 篇、12 道 hard bridge 题）：**原生单趟 83%，k跳扩张 92%，agentic 循环 92%**。原因：HotpotQA 干扰段落主题缠绕，正确那两篇常常挤不进 `top_k`。
  **注意 n=12，1 道题 = 8.3pp，这只是方向性证据。**

第一次单趟失败、以及"循环 vs 扩张谁救回来的"逐题明细，见 `multihop_demo/README.md`。

---

## 六、谁在改、改了什么（自查用）

```bash
git status --porcelain      # 应只剩 ?? multihop_demo/
git diff HEAD               # 应为空
```

`multihop_demo/prune.py` 会在**运行时**替换向量库的 `query` 实例属性（用于记录 LightRAG 实际传了什么查询串），并在 `finally` 里恢复。这是**行为注入、不是源码改动**，且只发生在 harness 进程里——**server 进程没有这个**。
