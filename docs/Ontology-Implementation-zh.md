# 本体（Ontology）模块实现说明

本文说明本仓库新增的“独立本体（TBox）模块”是**怎么实现的**：边界、文件结构、解析与抽取规则、
数据模型、存储、校验、API、前端图谱，以及过程中修掉的两个实际问题。

> 使用方式与 curl 示例见 [`Ontology-zh.md`](Ontology-zh.md)；复现整套 Demo 见
> [`ReproduceDemo-zh.md`](ReproduceDemo-zh.md)。

## 1. 目标与边界

需求是参照 OntoMind / Microsoft Fabric Ontology Agent 的思路，但先做一个轻量的 P0：

- **只做 TBox**：类、类层级、对象属性 / 数据属性 / 注解属性、domain / range、OWL 约束
  （Restriction）、标签、注释、`owl:Ontology` 元数据。**不做个体（ABox）**。
- **标准格式**：只接收 RDF/OWL 序列化（Turtle / RDF-XML / JSON-LD / N-Triples），
  **不使用 SQLite** 作为本体存储格式。
- **手动导入**：用户在 WebUI 选择文件、预览、导入、校验、查询、导出。
  P0 不做“从文档自动抽取本体”，那是后续 P1。
- **与知识图谱完全独立**：
  - 不读 `chunk_entity_relation_graph` 等任何 LightRAG 存储；
  - 不做实体类型映射，不注入 `entity_types_guidance`；
  - 不参与检索 / 查询管线；
  - 自己的存储目录 `<working_dir>/ontology/`、自己的 REST 路由、自己的 WebUI tab。
- 认证直接复用 LightRAG 现有依赖（`LIGHTRAG_API_KEY` / 登录账号），不引入新认证体系。

## 2. 文件结构

### 后端

| 文件 | 职责 |
|---|---|
| `lightrag/ontology/importers.py` | 根据扩展名选择候选 RDF 格式，调 rdflib 解析，失败聚合报错；定义 `SUPPORTED_FORMATS` |
| `lightrag/ontology/model.py` | `extract_tbox(graph)`：从 RDF 图抽取 TBox 模型 |
| `lightrag/ontology/validate.py` | `validate_tbox(model)`：TBox 结构校验 |
| `lightrag/ontology/store.py` | `OntologyStore`：文件存储、ID、导入 / 列出 / 读取 / 导出 / 删除 |
| `lightrag/ontology/__init__.py` | 对外导出 |
| `lightrag/api/routers/ontology_routes.py` | `/ontology*` 路由工厂 `create_ontology_routes(rag, api_key)` |
| `lightrag/api/lightrag_server.py` | `create_app()` 中 `include_router(create_ontology_routes(rag, api_key))` |
| `pyproject.toml` | 核心依赖加入 `rdflib>=7.0.0,<8.0.0` |
| `tests/ontology/test_ontology.py` | 解析、抽取、校验、存储、路由的测试 |

### 前端（`lightrag_webui/src/`）

| 文件 | 职责 |
|---|---|
| `api/ontology.ts` | 类型 + API 调用函数（列表 / 导入 / 详情 / 删除 / 校验 / SPARQL / 导出） |
| `api/lightrag.ts` | 导出 `axiosInstance`（复用 baseURL 与认证拦截器） |
| `features/OntologyView.tsx` | 本体 tab：导入区、本体列表、视图切换、SPARQL、校验、删除 |
| `features/OntologyGraph.tsx` | sigma 图谱视图：节点点击、属性节点开关、详情面板 |
| `lib/ontologyGraph.ts` | 纯函数 `buildOntologyGraph(detail, includeProperties)` 与 `localName()` |
| `lib/ontologyGraph.test.ts` | 图谱构建回归测试（重边、属性节点、坐标） |
| `stores/settings.ts` | `Tab` 类型加 `'ontology'` |
| `features/SiteHeader.tsx` | 顶部 tab 按钮 |
| `contexts/TabVisibilityProvider.tsx` | 默认可见 tab 映射加入 `'ontology'` |
| `App.tsx` | 导入 `OntologyView`，增加 `<TabsContent value="ontology">` |
| `locales/en.json`、`locales/zh.json` | `header.ontology` 与 `ontology.*` 文案；其余语言回退到 `en` |

## 3. 端到端流程

```
上传文件
  → importers.parse_ontology(data, filename)        # 按后缀尝试 RDF 格式
  → graph, format_used
  → model.extract_tbox(graph)                        # TBox 字典（classes/properties/…）
  → store.create()                                   # 写 ttl + model.json + meta.json
  → OntologyView 显示；OntologyGraph 构图
```

- 读取：详情 = `meta.json` + `model.json`；SPARQL 每次把 `ontology.ttl` 加载到内存 `rdflib.Graph` 后执行。
- 本体图的原始 RDF（包括上传文件里的任何三元组）以 Turtle 存在 `ontology.ttl`；`model.json` 只保存
  TBox 视图。因此 SPARQL 可以看到 `ontology.ttl` 里的全部三元组（若上传文件带个体，也能查到）；
  UI/列表只展示 TBox。

## 4. 导入解析（`importers.py`）

- 扩展名 → 候选格式（按顺序尝试）：

  | 后缀 | 候选 |
  |---|---|
  | `.ttl` / `.turtle` | `turtle` |
  | `.owl` | `xml`，再 `turtle`（OWL 文件两种写法都有） |
  | `.rdf` / `.xml` | `xml` |
  | `.jsonld` / `.json` | `json-ld` |
  | `.nt` | `nt` |
  | `.n3` | `n3` |
  | 其他 | `turtle`、`xml`、`json-ld` |

- 解析循环：`Graph().parse(data=bytes, format=fmt)`；解析异常或得到空图都会记录原因并尝试下一个格式；
  全部失败抛 `OntologyImportError`，消息包含每个格式的失败原因。
- 对外宣称的格式是 `SUPPORTED_FORMATS`：`.ttl`、`.owl`、`.rdf`、`.jsonld`、`.nt`。
- **不支持**：OWL/XML（Functional Syntax，rdflib 无解析器）；不解析 `owl:imports`（仅记录，不联网合并）；
  不做文件内容的安全沙箱（仅限制大小）。
- 路由层限制：空文件 400；大于 `ONTOLOGY_MAX_BYTES`（默认 20 MiB，可用环境变量调整）返回 413。

## 5. TBox 抽取规则（`model.py`）

### 5.1 类

收集为类的 IRI：

1. 显式声明：`rdf:type owl:Class` / `rdf:type rdfs:Class` 的主语；
2. 层级与等价关系里出现、但未声明的 IRI：`rdfs:subClassOf` / `owl:equivalentClass` 的对象
   （若对象是 `owl:unionOf` 列表则展开）；
3. 对象属性的 `rdfs:domain` / `rdfs:range` 对象（同样展开 union）。

以上都会过滤掉 `rdf:` / `rdfs:` / `owl:` / `xsd:` 命名空间。数据属性的 XSD range 不会被当成类。

每个类输出：

| 字段 | 来源 |
|---|---|
| `iri` | 类 IRI |
| `label` | 语言标签优先级：`zh` → `zh-cn` → `zh-hans` → `en` → `und` → 任意 → IRI 本地名 |
| `labels` | `{语言: 文本}`，来自 `rdfs:label` 与 `skos:prefLabel` |
| `comment` | `rdfs:comment` 或 `skos:definition` 的第一条 |
| `parents` | `rdfs:subClassOf` 中的命名类（union 展开） |
| `equivalent` | `owl:equivalentClass` 中的命名类 |
| `disjoint_with` | `owl:disjointWith` 中的命名类 |
| `deprecated` | `owl:deprecated` 为 true / 1 |

### 5.2 属性

属性集合来自：`owl:ObjectProperty`、`owl:DatatypeProperty`、`owl:AnnotationProperty`、
以及 `rdf:Property`。若只有 `rdf:Property`，按 range 判断：range 全是 XSD 或
`rdfs:Literal` → `data`，否则 `object`。`rdf:`/`rdfs:`/`owl:`/`xsd:` 下的属性不进列表。

每个属性输出：`iri`、`kind`（`object` / `data` / `annotation`）、`label(s)`、`comment`、
`domain[]`、`range[]`、`sub_property_of[]`、`inverse_of`、`equivalent_property[]`、
`characteristics[]`、`deprecated`。

`characteristics` 识别 7 种：`functional`、`inverseFunctional`、`transitive`、`symmetric`、
`asymmetric`、`reflexive`、`irreflexive`（对应 `owl:*Property` 类型）。

### 5.3 OWL Restriction（约束）

遍历每个类的 `rdfs:subClassOf` 空白节点，要求 `rdf:type owl:Restriction`，读取
`owl:onProperty`，再按下表映射：

| OWL 谓词 | 输出 `kind` | `value` 类型 |
|---|---|---|
| `owl:someValuesFrom` | `some` | 类 IRI |
| `owl:allValuesFrom` | `all` | 类 IRI |
| `owl:hasValue` | `hasValue` | 字面量字符串 |
| `owl:minCardinality` / `owl:minQualifiedCardinality` | `minCardinality` | 整数 |
| `owl:maxCardinality` / `owl:maxQualifiedCardinality` | `maxCardinality` | 整数 |
| `owl:cardinality` / `owl:qualifiedCardinality` | `cardinality` | 整数 |

`owl:onClass` / `owl:onDataRange` 写入 `on_class` 字段。

### 5.4 元数据与统计

- `ontology_iris`：所有 `owl:Ontology` 主语；
- `imports`：这些主体的 `owl:imports`（只记录）；
- `stats`：`classes`、`object_properties`、`data_properties`、`annotation_properties`、
  `properties`、`constraints`、`triples`。

### 5.5 明确忽略的内容

个体（ABox）、`owl:imports` 的合并、属性链（`propertyChainAxiom`）、`disjointUnionOf`、
SWRL 规则、SHACL 形状、`skos:altLabel`、除 label/comment/prefLabel/definition 以外的注释。
这些不是“漏读”，而是当前 TBox 视图的范围；需要时可在此基础上扩展。

## 6. 模型 JSON 示例

`<working_dir>/ontology/<id>/model.json`：

```json
{
  "ontology_iris": ["http://example.com/onto"],
  "imports": [],
  "classes": [
    {
      "iri": "http://example.com/onto#Company",
      "label": "公司",
      "labels": { "zh": "公司", "en": "Company" },
      "comment": "A company",
      "parents": [],
      "equivalent": [],
      "disjoint_with": [],
      "deprecated": false
    }
  ],
  "properties": [
    {
      "iri": "http://example.com/onto#hasSite",
      "kind": "object",
      "label": "有站点",
      "labels": { "zh": "有站点" },
      "comment": null,
      "domain": ["http://example.com/onto#Company"],
      "range": ["http://example.com/onto#Site"],
      "sub_property_of": [],
      "inverse_of": null,
      "equivalent_property": [],
      "characteristics": [],
      "deprecated": false
    }
  ],
  "constraints": [
    {
      "class": "http://example.com/onto#Company",
      "property": "http://example.com/onto#hasSite",
      "kind": "minCardinality",
      "value": 1,
      "on_class": null
    }
  ],
  "stats": {
    "classes": 4, "object_properties": 2, "data_properties": 1,
    "annotation_properties": 0, "properties": 3, "constraints": 2, "triples": 35
  }
}
```

## 7. 存储（`store.py`）

目录布局（`<working_dir>` 为 `lightrag-server --working-dir`）：

```
<working_dir>/ontology/
  <id>/
    ontology.ttl     # 规范化 Turtle（唯一 RDF 源，导出/SPARQL 都从这里来）
    model.json       # TBox 模型（UI/详情读这个）
    meta.json        # id、名称、来源文件、格式、时间、大小、stats、ontology_iris
```

- **ID**：取名称的 ASCII 片段（仅 `A-Za-z0-9._-`，最长 48 字符）；为空则 `onto-<uuid8>`；
  冲突时追加 `-2`、`-3`…。所有读/写前都校验
  `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`，防止路径穿越。
- **原子写**：每个文件先写 `<path>.<pid>.<uuid>.tmp` 再 `os.replace`。
  写入顺序 `ttl → model.json → meta.json`；meta 最后写，因此崩溃留下的残目录不会出现在列表里
  （列表只认 `meta.json`）。当前没有自动清理孤立目录。
- **读**：`get_meta` / `get_model` / `get_detail`（合并）；`list()` 按 `created_at` 倒序；
  `graph()` 把 Turtle 加载到内存。
- **导出**：`export(id, fmt)` 支持 `ttl` / `rdf` / `jsonld` / `nt`（rdflib 序列化）。
- **删除**：整目录 `shutil.rmtree`。
- **没有 update/edit**：改本体 = 删除并重新导入（会生成新 id）。
- 不创建 SQLite；不触碰 LightRAG 的 KV / vector / graph / doc-status 存储。

## 8. 校验（`validate.py`）

`validate_tbox(model)` 返回：

```json
{ "ok": true, "errors": 0, "warnings": 1, "issues": [
  { "severity": "warning", "code": "missing_label", "subject": "<iri>", "message": "..." }
] }
```

`ok` 表示“没有 error”；warning 不影响 `ok`。

| code | 级别 | 条件 |
|---|---|---|
| `missing_label` | warning | 类没有 `rdfs:label`/`skos:prefLabel` |
| `unknown_parent` | warning | `parents` 里的类未在本体声明 |
| `subclass_cycle` | error | 类参与 `rdfs:subClassOf` 环（含自环） |
| `missing_domain` | warning | object/data 属性没有 domain |
| `missing_range` | warning | object/data 属性没有 range |
| `unknown_range_class` | warning | object 属性的 range 不在类集合 |
| `unknown_domain_class` | warning | 属性的 domain 不在类集合 |
| `unknown_constraint_property` | error | Restriction 引用了未声明属性 |
| `unknown_constraint_class` | error | Restriction 挂在不存在的类上 |

环检测在 `_find_cycles` 中：对每个类向上走 `parents`，遇到起点即标记。
这只是**结构校验**，没有推理、SHACL、基数一致性检查。

## 9. REST API（`ontology_routes.py`）

- 路由工厂：`create_ontology_routes(rag, api_key: str | None = None)`，每次 `create_app` 都新建 `APIRouter`。
- Store 根目录：`os.path.join(rag.working_dir, "ontology")`。
- 认证：`get_combined_auth_dependency(api_key)`（与 graph/document 路由一致）。
- 自动进入 OpenAPI：`/docs`。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/ontology` | `{"ontologies": [...], "supported_formats": [...]}`（按创建时间倒序） |
| GET | `/ontology/formats` | 支持的导入格式 |
| POST | `/ontology/import` | multipart：`file` 必填，`name` 可选；成功返回详情（含 `id`） |
| GET | `/ontology/{id}` | `meta + model` 合并后的详情 |
| DELETE | `/ontology/{id}` | 删除 |
| GET | `/ontology/{id}/export?format=ttl\|rdf\|jsonld\|nt` | 导出（attachment） |
| POST | `/ontology/{id}/validate` | 校验报告 |
| POST | `/ontology/{id}/query` | SPARQL：`{"query": "...", "limit": 200}` |

关键实现：

- 导入：`await file.read()` → 空 400 → 超限 413 → `store.create()`；
  `OntologyImportError` → 400（带解析原因）；其他异常日志后 500。
- SPARQL：`graph.query(query)`；`result.type` 为 `ASK` 时返回 `{"type":"ASK","boolean":...}`；
  `SELECT`（或空）时返回 `{"type":"SELECT","variables":[...],"rows":[{var: str|null}]}`；
  其他类型（CONSTRUCT/DESCRIBE）400；SPARQL 异常 400 并回显原因。
  - 上限：`query` ≤ 4000 字符（pydantic `max_length`），`limit` 1–1000，默认 200；
  - 行内所有值 `str()`；`Unbound` 为 `null`；
  - 每次请求从 `ontology.ttl` 重新加载内存图，不缓存。
- 路径参数 `ontology_id` 会经过 store 的正则校验；不存在统一 404。

`lightrag/api/lightrag_server.py` 的接线只有两行：导入 `create_ontology_routes`，并在
`create_graph_routes` 之后 `app.include_router(...)`。

## 10. 前端实现

### 10.1 Tab 接线

- `stores/settings.ts`：`type Tab = 'documents' | 'knowledge-graph' | 'retrieval' | 'ontology'`。
- `features/SiteHeader.tsx`：新增 `<NavigationTab value="ontology">{t('header.ontology')}</NavigationTab>`。
- `contexts/TabVisibilityProvider.tsx`：初始可见映射与重置映射都加入 `'ontology': true`，否则切 tab 会被隐藏。
- `App.tsx`：`<TabsContent value="ontology">` 内放 `<ErrorBoundary><OntologyView /></ErrorBoundary>`。
- i18n：`en.json`、`zh.json` 加 `header.ontology` 与 `ontology.*`；`fallbackLng: 'en'`，其他语言自动回退。

### 10.2 API 客户端

- `api/lightrag.ts` 导出 `axiosInstance`，复用它已有的 `baseURL`、`Bearer` / `X-API-Key` 请求拦截器；
- `api/ontology.ts` 定义 `OntologyDetail` / `OntologySummary` / `OntologyValidation` / `SparqlResult`
  等类型，以及 `listOntologies`、`importOntology`、`getOntology`、`deleteOntology`、
  `validateOntology`、`queryOntology`、`exportOntologyBlob`。

### 10.3 `OntologyView.tsx`（列表与操作）

- 左侧：导入区（隐藏 `<input type=file>` + “选择文件”按钮 + 已选文件名 + 拖拽设置文件）、
  名称输入、导入按钮、支持的扩展名；下方是本体列表。
- **导入按钮不会因为没选文件而禁用**：没选文件时点击会打开文件选择框；只有 `busy` 时禁用。
  （最初是 `disabled={!file}`，用户会误以为“点导入就能选文件”，因此改成现在这样。）
- 右侧：名称、id、格式、stats；操作 Validate / Export TTL / Delete；视图切换
  `Graph`、`Classes`、`Properties`、`Constraints`、`Validation`、`SPARQL`。
- 视图内容：
  - Classes：把 `parents` 展开成缩进树（用 `visited` 防环；无父类的当根，孤立类最后补上）；
  - Properties：label / kind / domain / range / characteristics；
  - Constraints：class / property / kind / value（有 `on_class` 时显示 on_class）；
  - Validation：调 `validateOntology` 后展示错误与警告；
  - SPARQL：文本框 + 运行 + 结果表（ASK 显示布尔）。
- 错误统一进顶部错误条；删除 `window.confirm`；导出用 `responseType: 'blob'` 后触发下载。

### 10.4 图谱视图（`OntologyGraph.tsx` + `lib/ontologyGraph.ts`）

**构图**（纯函数，可单独测试）：

- 节点：
  - 类：`label`（回退 IRI 本地名），大小 9，颜色 `#6366f1`（deprecated 为灰）；
  - 属性节点（仅开关打开时）：object 属性绿色 `#10b981`、data 属性琥珀色 `#f59e0b`、大小 6；
    annotation 属性不参与。
- 边（`type: 'directed'`、`multi: true`）：
  - 类模式：`rdfs:subClassOf` → 子类指向父类，标签 `is-a`，灰色；
    对象属性 → domain 指向 range，标签为属性名，蓝色 `#0ea5e9`；
  - 属性节点模式：类 → 属性（domain，绿色）与 属性 → 类（range，琥珀色）；
    数据属性的 range 是 XSD 数据类型，不是类节点，因此只画到属性节点。
- 布局：**先 `random.assign(graph)` 再 `forceAtlas2.assign(graph, …)`**
  （`iterations` 节点数 >200 时 80，否则 220；`gravity: 1, adjustSizes: true`）。
  单节点图也必须走 `random.assign`，否则没有 `x/y`。

**渲染**：

- `SigmaContainer` 直接接收 `graph={graph}`，而不是用 `@react-sigma/core` 的 `useLoadGraph`。
- 点击事件由 `GraphEvents` 里的 `useRegisterEvents({ clickNode, clickStage })` 处理，
  选中节点后右侧面板显示：类显示 IRI、注释、父/子类、相关属性、约束；
  属性显示 kind / domain / range / characteristics。
- 选中节点在渲染阶段校验 `graph.hasNode()`，避免开关切换后留下失效选择（不用 setState 的 effect）。
- 颜色跟随主题：`useIsDarkMode()` 决定 label / edge label / 默认边颜色。

**为什么必须这样做（两个实际修复）**：

1. **重边**：示例本体里同时存在 `Supplier --is-a--> Company` 和
   `Supplier --supplies--> Company`。图必须是 multi graph。最初用 `useLoadGraph()`，
   它把图 import 进 Sigma 默认的**非 multi** 内部图，报
   `Graph.addDirectedEdgeWithKey: an edge linking ... already exists`，整个面板崩掉。
   改为通过 `SigmaContainer` 的 `graph` prop 传入 multi 图后正常。
2. **坐标**：这个版本的 `graphology-layout-forceatlas2` 只读取已有坐标、**不会为缺失坐标生成初值**，
   直接布局会把所有节点变成 `NaN`，Sigma 报
   `Coordinates of node ... are invalid`。因此布局前必须 `random.assign`（见上）。

这两个问题都补了回归测试（`lib/ontologyGraph.test.ts`）：同一对类之间两条边共存、
属性节点模式的 domain/range 连接、每个节点坐标都为有限数。

### 10.5 测试与检查

- 后端：
  ```bash
  ./.venv/bin/python -m pytest tests/ontology tests/test_docstring_budget.py -q
  ```
  覆盖：解析/格式检测、TBox 抽取字段、空图/坏文件、校验（缺标签与子类环）、存储往返、
  导入/列表/详情/校验/SPARQL SELECT & ASK/导出/删除/404/400。
  注意测试文件在 import 路由前把 `sys.argv` 收成 `[argv0]`：`lightrag.api.config` 在 import 时会
  `initialize_config()` 解析参数，否则 pytest 参数会被 argparse 当成错误。
- 前端（在 `lightrag_webui/` 下执行）：
  ```bash
  bun test          # 全量 638 passed（含新增 3 个图谱测试）
  ./node_modules/.bin/tsc --noEmit
  bun run lint      # 仅剩仓库原有的 ThemeProvider 警告
  bun run build
  ```
- 实测数据：`enterprise-asset-ontology.ttl`（7 类 / 13 属性 / 92 三元组）与
  `示例供应链本体`（4 类 / 3 属性 / 2 约束）在 Chromium（亮/暗主题）下均能正常渲染图谱。

## 11. 设计取舍与已知边界

- **为什么不进 LightRAG 存储**：本体是标准 RDF 数据、可独立迁移，和文档 / 图谱 / 向量没有
  一致性依赖；隔离后互不影响，也不会污染检索。
- **为什么用 rdflib 而不是自己解析**：Turtle / RDF-XML / JSON-LD 解析、SPARQL、序列化都现成；
  rdflib 是纯 Python 包，离线 wheelhouse 可直接带上。
- **为什么是 Turtle + JSON 而非 SQLite**：Turtle 是标准交换格式、rdflib 可直接 SPARQL；
  JSON 是抽取后的 TBox 视图，UI/详情读取快。SQLite 会增加迁移与工作目录里的额外状态，
  且不是本体交换格式。如未来 TBox 很大，可在 `OntologyStore` 后面替换实现，路由不变。
- **已知限制**（P0）：
  - 无编辑 / 无版本；改本体需删除后重新导入；
  - 无自动本体抽取（本阶段只有手动导入；手动触发的文档抽取是 P1）；
  - 不解析 `owl:imports`，不推理，不校验 SHACL / SWRL，不做基数一致性检查；
  - SPARQL 仅 SELECT / ASK，内存执行，每次请求全量加载图；大本体建议以后换存储或预加载缓存；
  - 力导向布局在浏览器主线程计算，超大本体（上千类）可能卡顿；
  - 单实体无并发锁：同一 id 不会并发更新（无 update 接口），但 delete 与读取并发时可能 404；
    不保存历史版本；
  - 不支持 OWL/XML Functional Syntax 输入。
- 性能/规模：当前针对几十到几百个类/属性与几 MB 文件；导入上限默认 20 MiB。

## 12. 后续可以怎么扩展

1. **P1：从文档抽取 TBox（手动触发）**：复用 DocumentManager 的文档列表与手动操作；
   LLM 输出草稿（类/属性/约束 + 来源片段）→ 校验 → 预览 → 确认后 `store.create`；
   与现有导入落地路径一致（最终仍是 Turtle + model.json）。
2. **推理 / 校验**：接 `owlrl` 或 HermiT 类推理；SHACL（pyshacl）形状校验报告。
3. **`owl:imports` 合并**：导入时拉取/合并依赖本体（可缓存），并标记来源。
4. **编辑与版本**：类/属性/约束的增删改 + 版本快照。
5. **搜索与过滤**：按标签/IRI 过滤类、属性图局部视图。
6. **MCP**：暴露本体查询工具，便于外部 Agent 调用。
7. **大本体**：服务端缓存 Graph、布局移入 Worker、SPARQL 分页。

## 13. 相关文档

- [`Ontology-zh.md`](Ontology-zh.md)：使用方式、WebUI 说明、REST 示例
- [`ReproduceDemo-zh.md`](ReproduceDemo-zh.md)：安装、`.env`、embedding、启动、示例数据
- `multihop_demo/README.md`：多跳评测与部署细节
