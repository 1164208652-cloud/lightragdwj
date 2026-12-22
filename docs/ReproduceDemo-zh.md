# 复现 LightRAG + 本体（Ontology）Demo

本仓库基于 `HKUDS/LightRAG` 1.5.8（上游 commit `4d0afc1`），新增：

- 独立的 **本体** WebUI tab（TBox：类 / 属性 / 约束，图谱 / 列表 / 校验 / SPARQL）
- 配套 REST API：`/ontology/*`（详见 `docs/Ontology-zh.md`）
- `multihop_demo/`：多跳检索评测与离线部署工具
- 示例数据 `rag_storage_multihop/`：43 篇文档、550 节点 / 1354 边的知识图谱、两个本体
- 预构建的 WebUI（`lightrag/api/webui/`），clone 后无需先装 bun

目标：按下面步骤，任何人 clone 本仓库后都能打开与
`http://127.0.0.1:9621/webui/#/` 相同的界面（文档、知识图谱、本体、检索）。

## 环境

- Python 3.10+（演示环境为 3.12），[uv](https://docs.astral.sh/uv/)
- 只有要**重新构建 WebUI**时才需要 Node/Bun；仓库已带预构建产物
- 操作系统：macOS / Linux；Windows 见 `multihop_demo/deploy/README-WINDOWS.md`

## 1. 安装

```bash
uv sync --extra api
```

（等价：`python -m venv .venv && .venv/bin/pip install -e ".[api]"`）
本体功能依赖 `rdflib`，已加入项目依赖。

如修改了 `lightrag_webui/` 源码，重新构建：

```bash
cd lightrag_webui
bun install --frozen-lockfile
bun run build
cd ..
```

## 2. 配置 `.env`

仓库**不包含任何 API Key**。先把模板复制到仓库根目录：

```bash
cp multihop_demo/env.example .env
```

必须填写的内容（键名）：

```dotenv
# LLM（演示用 DeepSeek；可换任意 OpenAI 兼容服务）
LLM_MODEL=deepseek-flash
LLM_BASE_URL=https://api.deepseek.com
LLM_API_KEY=<你的 key>

# Embedding：演示用本机 bge-m3 服务（1024 维）
EMBEDDING_MODEL=BAAI/bge-m3
EMBEDDING_DIM=1024
EMBEDDING_BASE_URL=http://127.0.0.1:8123/v1
EMBEDDING_API_KEY=local
EMBEDDING_MAX_TOKENS=8192
EMBEDDING_BATCH_NUM=10
CHUNK_TOKEN_SIZE=1200
EXTRACT_MAX_GLEANING=1

# 检索参数（与演示一致）
TOP_K=20
CHUNK_TOP_K=10
MAX_ENTITY_TOKENS=3000
MAX_RELATION_TOKENS=4000
SUMMARY_LANGUAGE=Chinese
RERANK_BINDING=null
MIN_RERANK_SCORE=0.0
NO_PROXY=*
```

服务端还读取另一套变量（`lightrag-server` 的 `.env` 段）：

```dotenv
LLM_BINDING=openai
LLM_BINDING_HOST=https://api.deepseek.com
LLM_BINDING_API_KEY=<你的 key>
EMBEDDING_BINDING=openai
EMBEDDING_BINDING_HOST=http://127.0.0.1:8123/v1
EMBEDDING_BINDING_API_KEY=local
EMBEDDING_TOKEN_LIMIT=8192
```

以上两套变量写在同一个 `.env` 即可，详见 `multihop_demo/README.md` 的
“Running the server against this index”。

### Embedding（二选一）

**A. 本机 bge-m3（演示所用）**

```bash
# torch / transformers / sentence-transformers 需自行安装（不在 api extra 里）
./.venv/bin/python -m uvicorn multihop_demo.local_embedding_server:app \
  --host 127.0.0.1 --port 8123
```

首次启动会从 `HF_ENDPOINT`（默认 `https://hf-mirror.com`）下载 `BAAI/bge-m3`
（约 4.3 GB）到 `.hf-cache/`（可用 `HF_HOME` 指定）。**模型权重未随仓库提交。**

**B. 任意 OpenAI 兼容 Embedding 服务**（如阿里云百炼 `text-embedding-v4`，1024 维），
把 `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` 指向它即可。

> 注意：`rag_storage_multihop/` 里的向量是 bge-m3（1024 维）生成的。
> 更换 embedding 模型后，需要清空 `rag_storage_multihop/` 重新入库才能做检索；
> 仅浏览文档 / 知识图谱 / 本体不受影响。

## 3. 启动

```bash
./.venv/bin/lightrag-server --host 127.0.0.1 --port 9621 \
  --working-dir rag_storage_multihop
```

打开：

- WebUI：<http://127.0.0.1:9621/webui/>（文档 / 知识图谱 / 检索 / **本体**）
- Swagger：<http://127.0.0.1:9621/docs>
- 健康检查：<http://127.0.0.1:9621/health>

默认未启用认证（仅建议绑定 `127.0.0.1`）。如设置 `LIGHTRAG_API_KEY`，请求需带
`X-API-Key`。

## 示例数据

`rag_storage_multihop/` 已提交：

- `kv_store_*`：43 篇演示文档及其图谱数据
- `graph_chunk_entity_relation.graphml`：550 节点 / 1354 边
- `vdb_*`：bge-m3 向量（约 15 MB）
- `ontology/`：
  - `enterprise-asset-ontology.ttl`（7 个类、13 个属性、92 条三元组）
  - `示例供应链本体`（`onto-1bb13507`，4 类 / 3 属性 / 2 约束，用于演示图谱和校验）

## 本体（Ontology）功能

实现细节见 [`Ontology-Implementation-zh.md`](Ontology-Implementation-zh.md)。

- WebUI 顶部「本体」tab：图谱（sigma 力导向图，类 / 属性节点，点击出详情）、类、
  属性、约束、校验、SPARQL。
- 导入 `.ttl / .owl / .rdf / .xml / .jsonld / .nt`；TBox only（不含实例/ABox）；
  与知识图谱、检索完全独立。
- API：`GET/POST /ontology*`，支持临时过滤和导出；用 `docs/Ontology-zh.md` 里的 curl
  示例即可调用。

## `multihop_demo` 评测工具

多跳检索评测与离线部署脚本的说明在 `multihop_demo/README.md`。核心入口：

```bash
./.venv/bin/python -m multihop_demo.run --help
```

`multihop_demo/dist/`（1.9 GB 的离线安装包 / Windows 便携版 / 模型缓存）和
`.hf-cache/`（4.3 GB 模型权重）**未**提交；它们可以在有网络的机器上按
`multihop_demo/deploy/` 中的脚本重新生成。
