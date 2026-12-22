# 本体（Ontology）模块

> 架构与实现细节（解析 / TBox 抽取规则 / 存储 / API / 前端图谱）见
> [`Ontology-Implementation-zh.md`](Ontology-Implementation-zh.md)。

LightRAG 本体 tab 是一个**独立于知识图谱**的功能：只管理本体模型（TBox：类、属性、约束），
不读写知识图谱，不参与检索。数据存在 `<working_dir>/ontology/<id>/`：
`ontology.ttl`（规范化 Turtle）、`model.json`（API/UI 读取的 TBox 模型）、`meta.json`（名称、
来源文件、格式、统计）。

## 支持格式与范围

- **导入**：`.ttl`（Turtle）、`.owl`（OWL / RDF/XML）、`.rdf` / `.xml`（RDF/XML）、
  `.jsonld`（JSON-LD）、`.nt`（N-Triples）
- **导出**：`ttl`、`rdf`、`jsonld`、`nt`
- **不支持**：OWL/XML 函数式语法（rdflib 无该解析器）、SQLite
- **不包含**：个体（ABox）——实例仍在知识图谱 tab 中

## WebUI

顶部 `本体` tab：

| 视图 | 内容 |
|---|---|
| 图谱 | 力导向图。默认：类为节点，`is-a`（`rdfs:subClassOf`）灰色箭头，对象属性作为类之间的蓝色带标签箭头；可切换「显示属性节点」把属性画成节点（domain → 属性 → range）；**点击节点**在右侧看详情（IRI、注释、父/子类、相关属性、约束） |
| 类 | 按层级缩进的类列表 |
| 属性 | 表格：名称 / 类型（object/data/annotation）/ domain / range / 特征 |
| 约束 | OWL Restriction 表格：类 / 属性 / 种类（some、all、minCardinality…）/ 取值 |
| 校验 | TBox 结构检查报告（缺标签、缺 domain/range、子类环、引用未声明属性等） |
| SPARQL | 只读查询控制台（SELECT / ASK） |

导入：左侧「选择文件」（可拖拽）→ 可选名称 → 「导入」。

## REST API

所有路由在 `/ontology` 下，自动进入 OpenAPI 文档：`http://<host>:<port>/docs`。
若设置了 `LIGHTRAG_API_KEY`，请求需带 `X-API-Key: <key>`（或登录后的 JWT）。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/ontology` | 本体列表 + 支持的格式 |
| GET | `/ontology/formats` | 支持的格式 |
| POST | `/ontology/import` | 上传本体文件（multipart：`file`，可选 `name`） |
| GET | `/ontology/{id}` | TBox 模型（类/属性/约束/统计） |
| DELETE | `/ontology/{id}` | 删除 |
| GET | `/ontology/{id}/export?format=ttl\|rdf\|jsonld\|nt` | 导出 |
| POST | `/ontology/{id}/validate` | TBox 校验报告 |
| POST | `/ontology/{id}/query` | SPARQL（`{"query": "...", "limit": 200}`，仅 SELECT / ASK，query ≤ 4000 字符） |

### 示例

```bash
# 导入
curl -X POST http://127.0.0.1:9621/ontology/import \
  -F "file=@supply.ttl;type=text/turtle" -F "name=供应链本体"

# 列表
curl http://127.0.0.1:9621/ontology

# 详情（得到 id 后）
curl http://127.0.0.1:9621/ontology/<id>

# 校验
curl -X POST http://127.0.0.1:9621/ontology/<id>/validate

# SPARQL：列出某个类下的子类
curl -X POST http://127.0.0.1:9621/ontology/<id>/query \
  -H 'Content-Type: application/json' \
  -d '{"query":"PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> SELECT ?c WHERE { ?c rdfs:subClassOf <http://example.com/onto#Company> }"}'

# SPARQL：所有对象属性及其 domain/range
curl -X POST http://127.0.0.1:9621/ontology/<id>/query \
  -H 'Content-Type: application/json' \
  -d '{"query":"PREFIX owl: <http://www.w3.org/2002/07/owl#> PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> SELECT ?p ?d ?r WHERE { ?p a owl:ObjectProperty . OPTIONAL { ?p rdfs:domain ?d } OPTIONAL { ?p rdfs:range ?r } }"}'

# 导出 Turtle
curl "http://127.0.0.1:9621/ontology/<id>/export?format=ttl" -o ontology.ttl
```

### 说明

- SPARQL 在内存中的 rdflib `Graph` 上执行（每次请求加载该本体的 `ontology.ttl`），
  只支持 SELECT / ASK，默认最多返回 200 行（`limit` 最大 1000）。
- 所有路径都走现有的认证依赖（`LIGHTRAG_API_KEY` / 登录账号），默认本地实例未开启认证。
