# 内网二次开发指南

目标：在**内网 Windows** 上把 LightRAG 跑成可改、可测、可构建的开发底座。

> **这是 V2 包。先读 `V2-CHANGELOG.md`** —— 它写了相对 V1 改了什么、接内网要做的三件事，
> 以及两个运行陷阱（embedding 挂了 LightRAG 不报错；不能用 `doc_status` 判断"已索引"）。
> **源码零改动**：`lightrag/` 与 V1 完全同一个提交，所有新增都在 `multihop_demo/`。

配套文件：
- `wheelhouse-win-py312/` —— 离线依赖包（156 个 wheel / 108 MB，Windows / CPython 3.12）
- `lightrag-image.tar` —— 官方镜像（可直接跑，也可作为构建缓存的基础；单独发送）
- `multihop_demo/` —— **V2 新增**：评测与调优工具（`tune` / `probe` / `clean-graph` /
  `verify-embedding` / `eval` / `hotpot`），见第五节
- `README-WINDOWS.md` / `README-OFFLINE.md` —— 运行与内网部署说明
- `../deploy/build_wheelhouse.sh` —— wheelhouse 的重建脚本（仓库侧执行，见第八节）

---

## 五之前先说：V2 的 harness 怎么用

装好依赖后（第一节），**不需要任何 API key** 就能先跑通：

```bash
./.venv/bin/python -m multihop_demo.run selftest      # 41 条离线断言
./.venv/bin/python -m multihop_demo.run eval --mock   # 三臂流程，全用假件
```

接上内网两个 API 之后：

```bash
./.venv/bin/python -m multihop_demo.run probe              # 每道题的链实体能否被单趟命中
./.venv/bin/python -m multihop_demo.run tune               # 检索配置扫描（零生成 token，约 40 秒）
./.venv/bin/python -m multihop_demo.run verify-embedding   # 索引能否复用（cosine >= 0.99）
./.venv/bin/python -m multihop_demo.run clean-graph        # 图缺陷报告（默认 dry-run）
```

**`tune` 是这套工具里最值得先用的**：它把查询关键词抽取一次后注入每个配置
（`QueryParam.ll_keywords`），而 `aquery_data` 本身停在生成之前，所以扫 19 个配置 × 12 道题
**不花生成 token**、约 43 秒。改完 `TOP_K` / 上限 / 剪枝，直接看 reach 与上下文字符的变化。

**上线前务必跑 `verify-embedding`**：内网 embedding 的模型名必须与索引标记**逐字一致**
（`bge-m3` ≠ `BAAI/bge-m3`），否则 LightRAG 会拒绝挂载索引。判据是 `cosine >= 0.99`。

---

## 一、装环境（离线）

wheelhouse **不含 Python 本体**，需要先在内网机器上装 **Windows 版 Python 3.12**（x64 安装包同样需要在有网机器下好）。

```bat
:: 1. 建虚拟环境
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install --upgrade pip --no-index --find-links wheelhouse-win-py312

:: 2. 装项目本身 + 开发依赖（test extra = api + pytest + xdist + ruff + pre-commit）
.venv\Scripts\python -m pip install --no-index --find-links wheelhouse-win-py312 -e ".[test]"
```

如果 `-e`（可编辑安装）因为构建隔离失败，加 `--no-build-isolation` 复用已装好的 setuptools：

```bat
.venv\Scripts\python -m pip install --no-index --find-links wheelhouse-win-py312 --no-build-isolation -e ".[test]"
```

> **推荐用 uv**（单个静态可执行文件，没有依赖，最好搬）：`uv pip install --no-index --find-links wheelhouse -e ".[test]"`。仓库的 `uv.lock` 就是为 uv 准备的。
>
> wheelhouse 的完整性和版本一致性已经用脚本核对过：Windows/py3.12 需要 **152 个包，缺失 0**，且**每个包只有一个版本**（这一条很关键——`--find-links` 下 pip 会挑最高版本，目录里混入第二个版本就会静默装出与 `uv.lock` 不一致的依赖）。
>
> wheelhouse **只含 `test` extra**（= `api` + pytest + xdist + ruff + pre-commit）。需要别的 provider 或存储后端时，用第八节的脚本重建。

### 装完自检

```bat
.venv\Scripts\python -c "import lightrag, sys; print(lightrag.__version__, sys.version)"
.venv\Scripts\python -m multihop_demo.run selftest
```

`selftest` 是 38 条**完全离线**的断言（不需要任何 API），用来确认环境和代码是好的。

---

## 二、开发循环

### 跑服务（热重载）

```bat
.venv\Scripts\uvicorn lightrag.api.lightrag_server:app --reload --host 127.0.0.1 --port 9621
```

配置从 `.env` 读（`load_dotenv(".env")` 按**当前工作目录**解析，所以要在仓库根目录跑）。`WORKING_DIR` 也在 `.env` 里指定。

### 跑测试

仓库的 `scripts/test.sh` 是 bash 脚本；Windows 上直接用 pytest，规则是**测试目录镜像源码目录**：

| 改了 | 跑 |
|---|---|
| `lightrag/api/config.py` | `pytest tests/api/config -m offline` |
| `lightrag/kg/redis_impl.py` | `pytest tests/kg/redis_impl -m offline` |
| `lightrag/chunker/` | `pytest tests/chunker -m offline` |
| 跨模块（`base.py`、`utils.py`、`shared_storage.py`） | `pytest tests -m offline -n auto --dist worksteal` |

子集运行**不要**加 `-n`（每个 worker 都要重新收集，比省下的还慢）。全量约 7800 个测试，单机 8 核约 70 秒。

### Lint

```bat
.venv\Scripts\ruff check lightrag\你改的文件.py
```

⚠️ **不要对整个仓库跑 `ruff check .`**——我实测过，仓库现有代码有 **2145 个既有告警**。只 lint 你改动过的文件，别去修不属于你的噪音。

### 前端

必须用 **bun**（不是 node/npm），bun 也是单个可执行文件：

```bat
cd lightrag_webui
bun install --frozen-lockfile
bun test
bunx tsc --noEmit        :: bun run build 不做类型检查，必须单独跑这个
bun run lint
bun run build            :: 产物直接写进 ..\lightrag\api\webui\
```

---

## 三、扩展点清单

这是二次开发最该先看的一张表。

| 想改什么 | 位置 | 做法 / 参考 |
|---|---|---|
| **新增文件格式解析** | `lightrag/parser/` | 注册 entry point `lightrag.parsers`；官方指南 `docs/ThirdPartyParser-zh.md` |
| **新增分块策略** | `lightrag/chunker/` | 注册 entry point `lightrag.chunkers`；`docs/ThirdPartyChunker-zh.md` |
| **加/换 LLM、Embedding provider** | `lightrag/llm/*.py` | 加一个 binding 模块；或直接用 OpenAI 兼容端点（无需改代码） |
| **不同阶段用不同模型** | `.env` | 角色前缀覆盖：`EXTRACT_LLM_*` / `KEYWORD_LLM_*` / `QUERY_LLM_*` / `VLM_LLM_*`（注册表在 `lightrag/llm_roles.py:52`）。内网很实用：抽取用一个模型、关键词抽取用便宜的小模型 |
| **改提示词** | `PROMPT_DIR`（默认 `./prompts`） | `lightrag/prompt.py:547` |
| **加 REST 接口** | `lightrag/api/routers/` | 现有 `document_routes` / `graph_routes` / `query_routes` / `ollama_api` / `ui_customization_routes` |
| **新增存储后端** | `lightrag/kg/` | 实现 `BaseKVStorage`/`BaseVectorStorage`/`BaseGraphStorage`/`BaseDocStatusStorage`，注册进 `lightrag/kg/__init__.py` 的 `STORAGE_IMPLEMENTATIONS` |
| **改检索行为** | `QueryParam`（`lightrag/base.py:90`） | `mode`、`top_k`、`chunk_top_k`、`enable_rerank`、`max_entity_tokens`、`only_need_context`、以及**注入关键词** `ll_keywords`/`hl_keywords`（会跳过关键词抽取那次 LLM 调用） |
| **直接灌结构化数据** | `ainsert_custom_kg`（`lightrag/lightrag.py:4340`） | 列→实体、行→关系。⚠️ docstring 明确警告：它在**文档级恢复保证之外**（无日志、无溯源锚点），重要数据慎用 |
| **拿结构化检索结果** | `aquery_data`（`lightrag/lightrag.py:4901`） | 不调生成模型，直接返回 entities / relationships / chunks，适合自己做编排 |
| **维护与修复数据** | `lightrag/tools/` | 11 个 CLI：`rebuild_vdb`、`kg_integrity_repair`、`source_conflict_repair`、`chunk_tracking_repair`、`migrate_*`、`check_initialization` 等 |

### 一个被低估的杠杆：不用改代码就能做很多事

`QueryParam.ll_keywords` / `hl_keywords` 允许**外部直接注入检索关键词**，且会跳过关键词抽取的 LLM 调用；`aquery_data` 允许你拿到结构化检索结果后自己做编排。这两个加起来意味着：

> **多跳推理、查询改写、证据融合这类逻辑，可以完全写在 LightRAG 外面**，不必 fork。
> （`multihop_demo/loop.py` 就是这么做的，可作范例。）

---

## 四、改代码后要不要重建索引？

这是开发期最容易浪费时间的地方。结论：**索引与代码基本解耦**。

| 改动 | 要不要重建索引 |
|---|---|
| 查询逻辑（`QueryParam`、检索、重排、答案提示词） | ❌ 不用，直接生效 |
| 新增 API 接口、加日志、修 bug | ❌ 不用 |
| **分块策略 / chunk 大小** | ✅ 要——chunk 边界变了，索引语义就变了 |
| **实体/关系抽取提示词** | ✅ 要——抽出来的图不同了 |
| **Embedding 模型** | ✅ 必须，且维度变了会直接报 `VectorSpaceMismatchError` |

**开发期建议准备两份 working dir**：

1. **一份只读的完整索引**（就是便携包里的 554 节点那份）——用来验证查询侧改动，不重建，省钱省时间；
2. **一份小样本索引**（1–3 篇文档）——用来反复试分块/抽取改动，抽取只要几秒钟。

命令行工具支持指定目录，所以切换成本很低：

```bat
set WORKING_DIR=.\rag_storage_small
.venv\Scripts\python -m multihop_demo.run index
.venv\Scripts\python -m multihop_demo.run probe
```

（`WORKING_DIR` 环境变量优先于默认值——这是我为容器内运行加的，开发时同样好用。）

---

## 五、改完源码怎么出镜像

仓库自带 `Dockerfile`，直接构建：

```bat
docker build -t lightrag-custom:dev .
```

⚠️ **内网构建需要先搬这 4 个基础镜像**（在有网机器上 `docker save`，目标机 `docker load`）：

| 基础镜像 | 用途 |
|---|---|
| `python:3.12-slim-bookworm` | 运行时 |
| `ghcr.io/astral-sh/uv:python3.12-bookworm-slim` | 依赖构建阶段 |
| `ghcr.io/astral-sh/uv:latest` | 拷贝 uv 二进制 |
| `oven/bun:1` | 前端构建阶段 |

**只改后端时**可以跳过前端阶段：便携包里已经有构建好的 `lightrag/api/webui/`，直接拷进源码树即可（`Dockerfile` 第 55 行就是从前端阶段拷这个目录）。

**更好的开发循环**：不要每次改代码都重建镜像。用 compose 把源码目录挂进容器，在容器里跑热重载：

```yaml
volumes:
  - ./lightrag:/app/lightrag
command: ["uvicorn", "lightrag.api.lightrag_server:app", "--reload", "--host", "0.0.0.0", "--port", "9621"]
```

改完再构建正式镜像。

---

## 六、内网开发的几个坑

| 坑 | 说明 |
|---|---|
| **`colorama` / `opentelemetry-api` / `tzdata` 这类包** | 它们的 marker 是 `sys_platform == "win32"`。macOS 上跑 `pip download` 会把它们**静默排除**，Windows 上离线安装就会缺依赖。这个 wheelhouse 已经补齐（用 uv 的 `--python-platform` 解析做名字核对），重建时必须走脚本而不是裸 `pip download`。 |
| **spaCy 模型不在 wheelhouse 里** | `DOCX_SMART_HEADING` 需要 `zh_core_web_sm` / `en_core_web_sm`，这两个**不在 PyPI 上**（只有 GitHub release）。该功能**默认关闭**（`DEFAULT_DOCX_SMART_HEADING = False`），所以默认不受影响；要用这个功能就得单独把两个模型文件搬进去。 |
| **`cairosvg` 需要原生 libcairo** | 它在依赖里，但没有 libcairo 就导入失败 → **SVG 图片会被跳过**（非致命，服务照常启动，只是日志里有警告）。Windows 需要装 GTK3 runtime。 |
| **某个包装不上** | wheelhouse 只收 `.whl`。若某包在 Windows/py3.12 只有源码包（sdist），离线装不了。本轮构建退出码为 0，说明 `test` extra 全部有 wheel。 |
| **`scripts/test.sh` 是 bash** | 用 Git Bash / WSL，或者按第二节直接用 pytest。 |
| **`ruff check .` 有 2145 个既有告警** | 只 lint 你改的文件。这不是你引入的问题。 |
| **前端必须 bun** | 仓库用 `bun.lock` + `bunfig.toml`（DOM 预加载依赖工作目录），node/npm 会以各种方式失败。 |
| **`.env` 按当前目录解析** | `load_dotenv(".env")` 在导入时执行，相对**当前工作目录**。永远在仓库根目录启动服务。 |
| **容器访问内网域名解析不了** | Docker Desktop → Settings → Resources → Network 里补内网 DNS。 |
| **内网 HTTPS 自签证书** | `CERTIFICATE_VERIFY_FAILED`。挂载根证书 + `SSL_CERT_FILE`（见 `docker-compose.yml` 注释）。 |
| **索引是单写者** | 同一时间只能有一个进程打开同一个 working dir（`NetworkXStorage` 声明了 `requires_single_writer`）。开发时跑两个实例指向同一目录会互相覆盖。 |

---

## 七、建议的二次开发起点

按投入产出排序：

1. **先接内网 API 跑通问答**（`README-OFFLINE.md` 三步）——确认底座可用，再动手改。
2. **用角色级 LLM 覆盖做成本/质量分层**：抽取用强模型、关键词抽取用便宜模型，只改 `.env`，零代码。
3. **按需做 parser/chunker 插件**：这是"任意格式文档 → 高质量图"最直接的抓手（也是你之前提到的 MD/CSV 技能最合适的落地方式）。
4. **在 `QueryParam` + `aquery_data` 之上做自己的检索编排**：多跳、查询分解、证据融合都能写在外部，不 fork 内核——需要的话 `multihop_demo/loop.py` 可以直接当起点。
5. **改动大、需要长期跟进上游时再考虑 fork**：仓库有完整的测试套件（~7800 个离线测试）和设计文档（`docs/design/`），fork 之后靠测试套件保证不偏离。

---

## 八、重建 / 扩充 wheelhouse

`test` extra 的 wheelhouse 用仓库侧脚本重建（已跑通，含完整性断言）：

```bash
PYTHON=.venv/bin/python ./multihop_demo/deploy/build_wheelhouse.sh
```

脚本做了三件裸 `pip download` 不会做的事，**改这个文件前请先读它的注释**：

1. 用 `uv export`（**从 uv.lock**）取版本 —— lock 才是版本权威；
2. 用 `uv pip compile --python-platform x86_64-pc-windows-msvc` 只做**名字核对**，补齐 `sys_platform == "win32"` 被宿主 marker 求值跳过的包（本仓库实测跳过了 `colorama`、`opentelemetry-api`、`tzdata`）；
3. 断言产物**每个包只有一个版本**、且没有非 Windows 的 wheel。

> 第 2、3 条都是踩过的坑：先用 `uv pip compile` 下了一批（它**重新解析**，拿到 `urllib3 2.8.0`、`uvicorn 0.54.0`），而 lock 里是 `2.7.0` / `0.46.0`。两个版本同时落在目录里，`pip --find-links` 会挑**最高**的那个——目标机就会装出项目从未测试过的版本。

要加别的 extra，改脚本里的 `--extra test` 即可：

```bash
--extra test --extra offline-storage     # faiss-cpu / qdrant-client / pymilvus / redis / neo4j / pymongo / asyncpg / opensearch-py
--extra test --extra offline-llm         # zhipuai / aioboto3 / google-genai / llama-index（体积较大）
```

前端构建还需要 **bun 二进制**（Windows x64），它是单个可执行文件，单独搬即可。你自有技能的依赖也可以直接告诉我，我一并加进依赖清单。
