# 内网部署说明（自部署模型 API）

适用场景：目标 Windows 机器在**内网**，用不了外部模型和外部 key，但**内网已有自部署的 LLM API 和 embedding API**。

这样一来：不需要装 Ollama、不需要搬模型权重、不用管 GPU。**唯一要做的就是把这套东西指向内网地址，然后回答一个问题——内网那个 embedding 服务的是不是 `BAAI/bge-m3`。**

---

## 一、能复用 vs 必须重建

| 组件 | 现状 | 内网下 |
|---|---|---|
| **知识图谱索引**（554 节点 / 38 篇） | 已构建，纯 JSON + GraphML | 取决于内网 embedding 是什么模型（见第三节） |
| **Embedding** | 硅基流动 `BAAI/bge-m3` @ 1024 | 用内网的，**但模型必须一致** |
| **LLM** | DeepSeek `deepseek-flash` | 用内网的，随便换（生成答案对模型要求不高） |
| **Reranker** | 硅基流动 `bge-reranker-v2-m3` | 内网大概率没有 → 先关掉 |
| WebUI / 服务端 | 已在 Docker 镜像里 | 不变 |

**注意不对称性：LLM 可以随便换，embedding 不能。** 因为图谱和向量都已经被 embedding 固化进索引文件了；LLM 只在"读上下文作答"时参与，换个弱一点的模型只是答得差一些，不会让检索失效。

---

## 二、先向 API 管理员收集这几个参数

| 项 | LLM API | Embedding API |
|---|---|---|
| base_url | 例：`http://10.0.0.5:8000/v1` | 例：`http://10.0.0.6:8000/v1` |
| 是否 OpenAI 兼容 | **必须是**（认 `/v1/chat/completions`） | **必须是**（认 `/v1/embeddings`） |
| 模型名 | 例：`qwen2.5-14b-instruct` | 例：`bge-m3` |
| 鉴权方式 | 固定 token？还是没有？ | 同 |
| **输出维度** | — | **必须问清楚，且必须是 1024** |

「OpenAI 兼容」是硬要求。LightRAG 镜像里内置 `openai` 和 `ollama` 两个 provider 库（我实测确认过），只要内网 API 是 OpenAI 兼容的，**不需要在目标机装任何东西**。如果内网是自定义协议，就得自己写适配层——那种情况告诉我，另想办法。

---

## 三、唯一决定成败的问题：内网 embedding 是不是 bge-m3

索引文件里记着构建它的模型和维度：

```
data/rag_storage/vdb_entities.json → additional_data:
  lightrag_embedding_model: 'BAAI/bge-m3'
  lightrag_embedding_dim:   1024
```

LightRAG 加载时会**逐字比较模型名和维度**（[vector_space.py](../lightrag/kg/vector_space.py)），不符就抛 `VectorSpaceMismatchError` **拒绝启动**——**不会静默给你一份变差的检索结果**。所以最坏情况是一个明确的报错，不是难以察觉的质量下降。

分三种情况：

### 情况 A：内网就是 bge-m3，1024 维（最理想）

索引直接可用。唯一可能要处理的是**名字对不上**——比如内网模型叫 `bge-m3` 而索引里记的是 `BAAI/bge-m3`，逐字比较会失败。

两种解法：

1. **让内网服务用完整名字对外暴露**（推荐，不动索引）：如果内网是 vLLM，加 `--served-model-name BAAI/bge-m3`；TEI 用 `--model-id BAAI/bge-m3`；Xinference 可指定 `model_uid`
2. **改索引里的 marker**（确认兼容后，见第五节）

### 情况 B：权重相同、但实现/精度不同（比如量化版）

会**通过**名字校验，但向量可能已经漂移。**这是唯一会静默变差的情况**，用 `verify-embedding` 抓（第五节）。

### 情况 C：完全是另一个模型（比如 `text-embedding-3-large`、`m3e`、`bge-large-zh`）

**索引不可复用，必须重建。** 重建要花内网 LLM 的抽取算力，而且抽取质量决定最终图的可用性——见第六节。

> 关键动作：**带着索引过去，到了先跑 `verify-embedding`。** 13MB 的索引几乎不占地方，能用就省下几小时重建。不能用再重建，两种准备都不冲突。

---

## 四、网络与 TLS：三个必踩的坑

### 1. 内网 API 在 Windows 宿主机上

容器内用 `host.docker.internal` 访问宿主机，**已实测可达**（`docker-compose.yml` 里配了 `extra_hosts`）：

```ini
LLM_BINDING_HOST=http://host.docker.internal:8000/v1
```

### 2. 内网 API 在另一台内网服务器上

直接用它的 IP 或内网域名即可（Docker Desktop 会 NAT 出站流量）。但**如果内网域名解析不了**，需要在 Docker Desktop → Settings → Resources → Network 里补上内网 DNS 服务器。

### 3. 内网 HTTPS 用了自签/内部 CA（最常见的坑）

Python 会因为证书不受信任而直接报 `CERTIFICATE_VERIFY_FAILED`。解法是把内网根证书挂进容器并指向它：

```yaml
# docker-compose.yml
volumes:
  - ./certs/ca.pem:/app/certs/ca.pem:ro
environment:
  SSL_CERT_FILE: "/app/certs/ca.pem"
```

如果内网 API 是纯 HTTP，就跳过这条。

---

## 五、到现场后的验证三步（全部在容器内跑，不需要目标机有 Python）

### 第 1 步：向量空间是否兼容（几秒钟，不需要 LLM）

```bat
docker compose exec -w /app lightrag python -m multihop_demo.run verify-embedding
```

它读取索引里存着的**原始嵌入文本**，用当前配置的 embedding 端点重新嵌入，与磁盘上的向量逐个算余弦。**不需要访问原来那家 provider**，纯内网可跑。

判读（同模型自比较的实测基线是 **0.99995**——向量以 float16 存储，不会等于 1.0）：

| mean cosine | 含义 | 处理 |
|---|---|---|
| **≥ 0.99** | 同一个嵌入空间 | ✅ 索引可用 |
| 0.95 – 0.99 | 同权重、不同运行时/精度 | ⚠️ 走第 2 步确认 |
| < 0.95 | 空间不兼容 | ❌ 第六节重建 |

### 第 2 步：检索是否还找得到证据（只需要 embedding）

```bat
docker compose exec -w /app lightrag python -m multihop_demo.run probe
```

报告每个问题的预期实体链有多少被"直接命中"、命中位次如何。同样是**纯向量操作，不调 LLM**。正常情况命中率应接近 100% 且位次靠前。

### 第 3 步：端到端问一个已知答案的问题

在 WebUI 里问：

> 运营华东智算中心的公司，其芯片供应商的HBM供应商正在扩产哪条产线？

正确答案应包含 **长鑫存储 / 合肥二厂 / HBM2E**。

### 如果第 1 步因名字不符被拒，但第 2 步证明向量兼容

可以放心重写 marker（**必须先确认 ≥0.99 再做**，否则是在给错误的向量贴正确标签）：

```bash
# 在便携包目录执行
python - <<'PY'
import json, pathlib
NEW = "内网对外暴露的模型名"     # 必须与服务端完全一致
for p in pathlib.Path("data/rag_storage").glob("vdb_*.json"):
    d = json.loads(p.read_text(encoding="utf-8"))
    ad = d.setdefault("additional_data", {})
    old = ad.get("lightrag_embedding_model")
    ad["lightrag_embedding_model"] = NEW
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    print(f"{p.name}: {old} -> {NEW}")
PY
```

---

## 六、如果必须重建索引

容器对索引目录**有写权限**（已实测），所以重建可以完全在容器里做，不必在目标机装 Python。

**先小样本试抽取质量**（强烈建议）：删掉旧索引后先只上传 3–5 篇，看 WebUI 里抽出来的实体和关系是否合理。内网 LLM 如果不擅长结构化抽取，全量跑完才发现质量差会很浪费时间。

**两条重建路径**：

- **A. 用你自己的文档**（正常情况）：关服务 → 删掉 `data/rag_storage/` 下的 `graph_chunk_entity_relation.graphml` 和所有 `kv_store_*.json`、`vdb_*.json`（保留目录）→ 启动 → WebUI 上传
- **B. 重建包内自带的演示语料**（38 篇虚构芯片供应链）：`docker compose exec -w /app lightrag python -m multihop_demo.run index`。语料文本在 `multihop_demo/data.py` 里，可以直接改成你的内容

重建注意：
- 重建后索引就和**这一个** embedding 模型绑定了，之后再换仍要重建
- 重建期间不要让服务做别的事（索引是单写者）
- 抽取调用会产生费用/算力消耗，38 篇在云端模型上约 16 分钟

---

## 七、内网搬运清单

| 文件 | 大小 | 必需 |
|---|---|---|
| `lightrag-portable-windows.zip` | **13 MB** | ✅ 索引 + 配置 + 脚本 + 本说明 |
| `lightrag-image.tar`（`docker save` 导出） | **1.0 GB** | ✅ 目标机 `docker load -i lightrag-image.tar` |
| Docker Desktop 安装包 | ~1 GB | ✅ **需在有网机器上先下好** |
| 内网 API 的地址与 token | — | ✅ 向管理员要 |

不需要：Ollama、模型权重、GPU。

### 目标机导入镜像

```bat
docker load -i lightrag-image.tar
docker images
```

---

## 八、附：如果内网最终没有 API，只能本机跑模型

备选方案是 Ollama（Windows 原生安装），配置形如：

```ini
LLM_BINDING=openai
LLM_BINDING_HOST=http://host.docker.internal:11434/v1
LLM_BINDING_API_KEY=ollama
LLM_MODEL=qwen2.5:14b-instruct

EMBEDDING_BINDING=openai
EMBEDDING_BINDING_HOST=http://host.docker.internal:11434/v1
EMBEDDING_BINDING_API_KEY=ollama
EMBEDDING_MODEL=BAAI/bge-m3
EMBEDDING_DIM=1024
EMBEDDING_SEND_DIM=false
```

用 `ollama create BAAI/bge-m3`（Modelfile 里 `FROM bge-m3`）把名字对齐，否则会被 `VectorSpaceMismatchError` 拒。

显存参考：无独显/核显 → 7B 量化（问答勉强，重建不现实）；8–12GB → 14B；16–24GB → 32B；24GB+ → 72B 级。

---

## 九、Reranker 怎么处理

内网大概率没有 rerank 服务，Ollama 也不提供。**先关掉**：

```ini
RERANK_BINDING=null
```

实测关掉只是回到未重排状态——交付给模型的 chunk 从 3 个变回 20 个，**答案不会变错，只是上下文里多了冗余内容**。

如果内网有提供 **Jina 格式** `/rerank` 的服务（Xinference、Infinity，或自己包一层），可以启用：

```ini
RERANK_BINDING=jina
RERANK_MODEL=BAAI/bge-reranker-v2-m3
RERANK_BINDING_HOST=http://内网地址/v1/rerank
RERANK_BINDING_API_KEY=占位
MIN_RERANK_SCORE=0.05
```
