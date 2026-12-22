# LightRAG 便携包 · Windows 使用说明

这是一个**开箱即用**的 LightRAG 部署包：知识图谱索引已经预先构建好，目标机器**不需要重建索引、不需要装 Python、不需要装 Node/Bun**，也不产生任何抽取费用。

---

## 一、你会收到什么

```
lightrag-portable-windows/
├─ start.bat              ← 双击这个启动
├─ stop.bat               ← 双击这个停止
├─ docker-compose.yml
├─ env.template           ← 复制成 .env 后填 key
├─ README-WINDOWS.md      ← 本文件
├─ multihop_demo/         ← 可选：多跳检索实验脚本（不影响服务运行）
└─ data/
   ├─ rag_storage/        ← 已构建好的索引（23 MB）
   ├─ inputs/             ← 放要上传的文件（可选）
   └─ prompts/            ← 自定义提示词覆盖（默认留空即可）
```

`data/rag_storage/` 里是什么：一张 **554 节点 / 1774 边**的知识图谱，来自 **38 篇文档**。格式是纯 JSON + GraphML XML（`vdb_entities.json` 里记录了 `embedding_dim: 1024`），**完全跨平台可移植**——Windows 上直接读，不需要任何转换。

> ⚠️ **索引里包含原始文档全文**（`kv_store_full_docs.json`、`kv_store_text_chunks.json`）和 LLM 缓存。也就是说：发索引 = 发文档。发给外部人员前请确认内容合规。

---

## 二、前置条件（只需一次）

| 项 | 要求 |
|---|---|
| 系统 | Windows 10/11 64 位 |
| **Docker Desktop** | 必须，见下方链接。安装时会自动装 WSL2 |
| 磁盘 | 约 5 GB（镜像 ~1 GB + 索引 23 MB + 余量） |
| 网络 | 首次拉镜像需要（约 1 GB）；之后每次提问都需要联网调用模型 |

**装 Docker Desktop**：<https://docs.docker.com/desktop/setup/install/windows-install/>

装完**先手动启动一次** Docker Desktop，等任务栏鲸鱼图标不再闪动，再往下走。

---

## 三、三步跑起来

**第 1 步**：把 `env.template` 复制并改名为 `.env`（注意前面有个点，Windows 资源管理器里改名时输入 `.env` 即可）。

**第 2 步**：用记事本打开 `.env`，填两个 key：

```ini
LLM_BINDING_API_KEY=        ← DeepSeek 的 key
LLM_API_KEY=                ← 同一个 key，再填一次（见下方说明）

EMBEDDING_BINDING_API_KEY=  ← 硅基流动的 key
EMBEDDING_API_KEY=          ← 同一个 key，再填一次
```

> **为什么同一个 key 要填两遍？** LightRAG 的**服务端**读 `*_BINDING_API_KEY`，而包里的 `multihop_demo` 实验脚本读 `*_API_KEY`——这是两套不同的变量命名。只跑服务的话填前两个就够，后两个填上不会有害。

**第 3 步**：双击 `start.bat`。它会自动拉镜像、启动容器、等健康检查通过、然后打开浏览器。

出现这个就成功了：

| 入口 | 地址 |
|---|---|
| **WebUI**（推荐） | http://127.0.0.1:9621/webui/ |
| API 文档（Swagger） | http://127.0.0.1:9621/docs |
| 健康检查 | http://127.0.0.1:9621/health |

关闭命令行窗口不影响服务。要停就双击 `stop.bat`（索引不会被删）。

---

## 四、三个必须知道的限制

### 1. Embedding 模型被索引锁死 —— 改了索引就废

`.env` 里的这两行**不能改**：

```ini
EMBEDDING_MODEL=BAAI/bge-m3
EMBEDDING_DIM=1024
```

索引里的向量是在这个模型、这个维度下生成的。换任何别的模型，存好的向量就落在不同的语义空间里——检索会**悄悄返回错的邻居**，或者直接因维度校验拒绝加载。**换模型 = 重建整个索引**，不是改一行配置的事。

### 2. 提问必须联网（除非你另配本地模型）

索引是离线的，但**回答不是**：每次提问都要（a）把问题向量化，和（b）调用 LLM 生成答案。所以目标机器要么有网 + 有 key，要么按下节配本地模型。

### 3. 默认只绑本机，且没有认证

`docker-compose.yml` 里端口映射是 `127.0.0.1:9621:9621`，所以只有本机能访问。**如果你想让同事访问，必须先做两件事**：

```ini
# .env
LIGHTRAG_API_KEY=自己设一个足够长的随机串
```

```yaml
# docker-compose.yml，把左边改成 0.0.0.0
- "0.0.0.0:9621:9621"
```

否则所有接口都是公开的。

---

## 五、可选的离线方案

想让目标机器不依赖外部 API，用 Ollama 在本机跑模型，然后把 `.env` 指向它：

```ini
LLM_BINDING_HOST=http://host.docker.internal:11434/v1
LLM_MODEL=qwen2.5:14b            # 按显存选

EMBEDDING_BINDING_HOST=http://host.docker.internal:11434/v1
EMBEDDING_MODEL=bge-m3
```

`host.docker.internal` 是容器访问宿主机的固定地址，`docker-compose.yml` 里已经配好了 `extra_hosts`。

⚠️ **但这里有个不能忽略的风险**：Ollama 的 `bge-m3` 和硅基流动的 `BAAI/bge-m3` 是同一个模型的**不同推理实现**，向量不会逐位相同。通常仍在同一语义空间、检索可用，但**不要假设一定对等**——换过去之后请先用 WebUI 问几个已知答案的问题验证检索质量。如果明显变差，只能重建索引（这次用 Ollama 的模型建，之后就和它绑定了）。

---

## 六、常见问题

| 现象 | 原因与处理 |
|---|---|
| `docker was not found` | Docker Desktop 没装或没加进 PATH |
| `Docker is installed but its engine is not running` | 打开 Docker Desktop 等它启动完 |
| `up` 失败，报网络/超时 | 公司代理挡了 `ghcr.io`，需要放行；或配 Docker Desktop 的代理 |
| `Ports are not available: 9621` | 9621 被占。改 `.env` 加 `PORT=9622`，并同步改 compose 里映射右侧之外的部分 |
| 页面能开，但提问报错 | `.env` 里 key 没填 / 填错；或余额不足。看 `docker compose logs --tail 80` |
| `curl` 不是内部或外部命令 | 系统太旧缺 curl.exe。不影响服务，只是 `start.bat` 等不到"就绪"提示，手动开浏览器即可 |

查日志：在本目录开命令行执行

```bat
docker compose logs --tail 80
```

---

## 七、想换成自己的文档

索引里的 38 篇是演示语料（一个虚构的芯片供应链故事）。换成自己的内容有两条路：

**A. 追加**——启动后打开 WebUI，直接上传。新文档会被增量抽取并合进现有图谱（这本来就是 LightRAG 的强项）。支持 PDF / DOCX / PPTX / XLSX / CSV / MD / HTML / EPUB / ODT / RTF 等 41 种后缀。

**B. 清空重来**——关掉服务（`stop.bat`），删掉 `data/rag_storage/` 里的这些文件，再启动：

```
graph_chunk_entity_relation.graphml
kv_store_*.json
vdb_*.json
```

保留目录本身即可。下次上传会从零开始建图（这一步要花 LLM 抽取费用）。

> 注意：**重新上传同名文件会被判为重复并记一条失败**，LightRAG 没有"就地更新"的插入路径。要更新一篇已有文档，必须先删再传。

---

## 八、不用 Docker 的备选路径（未在 Windows 上实测）

如果目标机器装不了 Docker，可以原生跑，但需要联网 + Python 3.12：

```bat
:: 装 uv（一个包管理器，会自动拉 Python 3.12）
powershell -c "irm https://astral.sh/uv/install.ps1 | iex"

:: 在解压出来的源码目录里
uv sync --extra api
uv pip install openai
copy multihop_demo\deploy\env.template .env

:: 构建 WebUI（需要 bun；或者直接从便携包里拷 lightrag\api\webui\ 目录过来）
cd lightrag_webui && bun install --frozen-lockfile && bun run build && cd ..

.venv\Scripts\lightrag-server.exe --host 127.0.0.1 --port 9621 --working-dir rag_storage_multihop
```

**这条路我没有在 Windows 上验证过**（打包机是 macOS，无法交叉构建 Windows 的 Python 环境）。上面的命令是按仓库文档写的，遇到问题请以 `AGENTS.md` 为准。Docker 那条路是实测过的，能用就用它。
