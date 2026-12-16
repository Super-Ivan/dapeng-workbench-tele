---
AIGC:
  ContentProducer: '001191110102MAD55U9H0F10002'
  ContentPropagator: '001191110102MAD55U9H0F10002'
  Label: '1'
  ProduceID: '7625e9f1-4c9e-474b-8929-57fd938659b4'
  PropagateID: '7625e9f1-4c9e-474b-8929-57fd938659b4'
  ReservedCode1: '4d6d6380-82ef-4ac1-9904-361a6b8fd59b'
  ReservedCode2: '4d6d6380-82ef-4ac1-9904-361a6b8fd59b'
---

# 采集对接规范（Collector Contract）

> **这份文档是给「采集器实现者」看的** —— 包括人去写脚本，以及 Agent 照着实现。
>
> 工作台**不做采集**。它只做三件事：**定义契约、接收数据、展示结果**。
> 采集由外部的采集器完成，按本文档的契约提交，数据就会出现在片区动态看板上。

## 怎么获取这份文档

三种方式，内容**完全一样**（同一份文件，不存在多版本漂移）：

| 场景 | 取用方式 |
|------|---------|
| **采集器 / Agent**（推荐） | `GET <工作台地址>/api/ingest/contract` —— 用 `INGEST_TOKEN`，返回 Markdown |
| 登录用户在界面上看 | `GET <工作台地址>/api/monitor/contract.md` |
| 在本仓库里 | `docs/COLLECTOR-CONTRACT.md` |

**为什么推荐第一种**：这个仓库不一定在对方机器上。容器镜像里只带后端与这份文档、
采集器可能被单独复制走、Agent 可能在另一台机器 —— 那些情况下文件路径都够不到。
而**工作台地址是唯一保证可达的**（采集器本来就必须能连上它才能提交数据）。
Agent 拿到的提示词里引用的正是这个地址。

> 本文件是**唯一人读权威**。机器可读的 JSON 契约（`GET /api/monitor/contract`，需登录会话）
> 的字段表由代码从 Pydantic 模型**生成** —— 它是**派生视图，不是独立来源**；本文档则是**手写**的规范文本。
> 两者若冲突，**以本文件为准**；并由 `tests/test_ingest_contract.py` 守卫「模型字段是否被本文件覆盖」。

---

## 一、你只需要做三件事

```
⓪ GET  /api/ingest/projects      → 先取项目池（板块经营的战略地图，匹配基准为其附带能力，见 §2.1）
① POST /api/ingest/runs          → 开启批次，拿到 run_id
② POST /api/ingest/events        → 写入事件（可多次，每批 ≤100 条）
③ POST /api/ingest/runs/{id}/finish → 结束批次（**无论成功失败都要调**）
```

**认证**：请求头 `Authorization: Bearer <INGEST_TOKEN>`
令牌来自工作台部署的 `.env`（变量名 `INGEST_TOKEN`）。找部署者要。

**必需的三件事之外**（可选，仅当你需要新增 / 修正单个项目时）：

```
PUT  /api/ingest/projects/{id}   → 单项目 upsert（幂等 by id，Agent 日常维护通道，D101）
```

> `POST /api/ingest/projects`（全量替换）**已退役为部署期种子 / 迁移工具**（D101），
> Agent 日常不再走全量替换。项目池权威源是工作台数据库，见 §3.4。

**删除（测试清理 / 误采集回滚）**：

```
DELETE /api/ingest/runs/{run_id}     → 删除该批次的全部事件及批次记录（不可逆）
DELETE /api/ingest/events/{event_id} → 删除单条事件（不可逆）
```

> 删除接口用于测试阶段清理误入库的数据，或误采集整批回滚。
> 需同一个 `INGEST_TOKEN`，不额外加门槛。
> **不可逆**：与"事件永不删除"的原则不冲突——那条原则约束的是正常运行时（归档替代删除），
> 而删除接口是运维手段。

---

## 二、你必须自己完成的判断（工作台不会替你做）

这是**最重要的一节**。工作台不认识你的来源，也不会替你做匹配 ——
以下四项都要你在提交前算好：

| 判断项 | 字段 | 为什么必须你来做 |
|--------|------|----------------|
| 项目池匹配 | `project_id` | 只有你知道这条信息命中了哪个项目。工作台没有匹配规则（只在你留空时保守兜底，见下方 ⚠️） |
| 匹配可信度 | `confidence` | 匹配的产物（strong / candidate / none） |
| 是否误命中 | `is_noise` | 需要区域锚点知识（哪些主体算"外地"） |
| 事件类型 | `event_type` | 要读页面内容才能判准，关键词规则会误判 |
| 街道范围 | `street_scope` | 从正文判断。**拿不准就省略，不要猜** |

**板块归属不用你操心（契约 1.7 起）**：事件的关联板块由**命中的项目继承**
（`project_id → 项目所属板块`）；没命中项目就是「**未归类**」。
**赛道（`track`）/ 片区链（`chain`）已废弃**，你不必再计算或填写这两个字段
（旧采集器若仍提交，工作台**受理但忽略**，见 §5）。

> ⚠️ **兜底匹配不改变"匹配由你完成"这件事**：工作台只在你**把 `project_id` 留空**时，
> 做一层**保守兜底**（确定性纯函数、**无 LLM**、**只补空、绝不覆盖**），
> 命中记于事件的 `raw_data._workbench_auto_match`。
> 它是**防漏配的安全网，不是替你完成匹配** —— 只有你了解来源与页面语境。
> **采集侧仍应主动匹配**；不要因为知道有它就把匹配省掉。

### 2.1 先取项目池 —— 板块经营的战略地图（匹配基准为其附带能力）

匹配的前提是知道"有哪些项目、每个项目长什么样"。**别自己猜，从工作台取**：

```
GET {工作台地址}/api/ingest/projects
Authorization: Bearer <INGEST_TOKEN>
```

返回每个项目的：

| 字段 | 用途 |
|------|------|
| `aliases` | 别名 —— **判断是否命中**（权重最高） |
| `geography_anchors` | 地理锚点（如「某地标」）—— 判断是否命中 |
| `entity_anchors` | 主体锚点（如「某主体」）—— 判断是否命中 |
| `sector` | 该项目所属板块（做匹配时**仅供参考**；事件板块由工作台按命中项目继承，你不要在事件里填板块） |

> **返回项不含 `chain` / `track`（契约 1.7）** —— 板块由 `sector` 表达；两个废弃字段已从项目池返回中移除。

响应里还会带 `sectors`（有哪些合法板块）与 `usage`（用法说明）。

> **数据来源（V0.3，D99）**：这个接口**读工作台数据库** `projects` 表（匹配锚点已以 JSON 入库），
> 不再是读 region profile 文件。profile（`projects.seed.json`）已降级为
> **首启种子**（库非空时种子不覆盖人工 / Agent 的修改，D107）；项目池的团队批量编辑走
> **CSV**（`/api/monitor/projects/template|export|import`），**JSON 仅作备份 / 迁移**
> （`/api/monitor/projects/backup|restore`）——D107 原「JSON 为导入导出迁移通道」口径已变更（`PROJECT_SPEC` v0.15）。
> 项目池的定位是**板块经营的战略地图**，匹配锚点是其附带能力（D108）。

**Agent 自助维护项目池**（发现新项目 / 修正锚点）：用单项目 upsert，幂等 by id（D101）：

```
PUT {工作台地址}/api/ingest/projects/{id}
Authorization: Bearer <INGEST_TOKEN>
Content-Type: application/json

{ "id": "example-project", "name": "某项目", "aliases": ["某项目"],
  "geography_anchors": ["某地标"], "entity_anchors": ["某主体"] }
```

> `sector` **可选**：填了则作为该项目的板块归属（须与工作台已有板块名一致）；不填则由工作台按区域默认回落。**停用只能由人在界面执行**（本端点不会停用项目）。
> `chain` / `track` 为契约 1.7 **遗留字段**：提交也受理，但**被忽略、不入库**。
> 全量替换走部署期的 `POST /api/ingest/projects`，日常不要用它。

> **为什么必须取**：工作台不做匹配（它不认识你的来源），
> 但匹配的基准由它提供。没有项目池就无法判断某条信息属于哪个项目 ——
> 实测过：一轮 127 条没取项目池，只有 6 条匹配上（靠常识碰的）。
> 工作台侧的保守兜底用的也是这份基准，但它**只在你留空时补空**，替代不了你主动匹配。

### 2.2 匹配怎么判（参考规则，可作起点）

这是一套**参考规则** —— 采集侧参考实现所用，阈值由真实数据调出来的。
**你可以用更好的办法**，工作台只校验字段，不校验你用什么算法。

| 信号 | 权重 |
|------|------|
| 别名命中 | ×3 |
| 地理锚点命中 | ×2 |
| 主体锚点命中 | ×1 |
| 标题里出现别名 | ×1 |

| 等级 | 判据 |
|------|------|
| `strong` | 总分 ≥ 8 且**别名 / 地理 / 主体三类信号都至少命中一次** |
| `candidate` | 有主体锚点命中、且两类信号、总分 ≥ 6；或三类信号且总分 ≥ 8 |
| `none` | 其余情况 |

两条要点：

- **判据是「信号类别齐不齐」，不只是堆分数** —— 同一个别名在文中反复出现不算可信。
- 命中**全国性主体**（如央企总部）但**没有任何本片区地理锚点**时，判 `is_noise=true`
  （那是外地主体的误命中，界面默认不展示）。

---

## 三、接口详情

### 3.1 开启批次

```
POST /api/ingest/runs
Content-Type: application/json
Authorization: Bearer <INGEST_TOKEN>
```

```json
{ "slot": "ad_hoc", "trigger": "manual" }
```

| 字段 | 必填 | 取值 | 说明 |
|------|------|------|------|
| `slot` | 否 | `morning` / `noon` / `evening` / `ad_hoc` | 采集时段，默认 `morning`。用于批次历史分组 |
| `trigger` | 否 | `scheduled` / `agent` / `manual` | `scheduled`=工作台内置调度器触发；`agent`=Agent 驱动采集（契约 1.6 新增）；`manual`=人工手动触发。**请如实填写驱动方式** |

**响应** `201`：`{ "run_id": 7 }`

> ⚠️ 这个接口**不会拦「已有批次在跑」**。定时采集由你自己调度，
> 工作台侧的互斥只作用于界面上的手动采集入口。所以你要自己避免并发开多个批次。

### 3.2 写入事件

```
POST /api/ingest/events
```

```json
{
  "contract_version": "1.7",
  "run_id": 7,
  "events": [ { ... }, { ... } ]
}
```

| 字段 | 必填 | 说明 |
|------|------|------|
| `contract_version` | 否 | 默认 `1.7`。**主版本不匹配会被拒绝**（见 §5） |
| `run_id` | **是** | 上一步拿到的 |
| `events` | **是** | 数组，**1~100 条**。超 100 会 422 —— 请自己分片 |

**响应** `200`：

```json
{ "run_id": 7, "received": 100, "created": 45, "skipped": 55, "failed": 0, "errors": [] }
```

`created` 是新增，`skipped` 是**因重复被跳过**（幂等生效，不是错误），
`failed` 是逐条写入失败（见 `errors`）。三者分开报 —— 合并成一个"未写入"会分不清是幂等还是真出错。

> ⚠️ **请求体必须 UTF-8 编码（踩过的坑，必读）**
>
> 事件字段里的中文（`title` / `source` 等）在**发送前**若被客户端编码损坏，工作台收到什么就存什么，
> **无法识别也无法修复** —— 结果就是看板上出现满屏 `?` 问号事件。
>
> 最常见的坑是 Windows 上用 PowerShell 发请求：
> `Invoke-RestMethod -Body $jsonString` 会把请求体按 **ISO-8859-1** 编码，
> 中文字符全部变成 `?`（服务端收到的已经是合法 ASCII 问号，不会报错，只会入库）。
>
> 正确写法（把 body 转成 UTF-8 字节数组再发）：
>
> ```powershell
> $json = '{"run_id": 7, "events": [{"title": "中文字段", ...}]}'
> $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
> Invoke-RestMethod -Method Post -Uri 'http://<host>/api/ingest/events' `
>   -Headers @{ Authorization = "Bearer $INGEST_TOKEN" } `
>   -ContentType 'application/json; charset=utf-8' -Body $bytes
> ```
>
> 自查口诀：**库里是中文，接口才收中文**。提交后若发现库里变成 `?`，先查客户端编码，别怀疑工作台。

#### 事件字段全表

**必填 6 项**：

| 字段 | 类型 | 长度 | 说明 |
|------|------|------|------|
| `title` | string | 1~2000 | 标题。**与 `event_date` 一起构成去重指纹** —— 不要为了好看改写标题，改了会被当成新事件重复入库 |
| `event_date` | date | `YYYY-MM-DD` | 事件发生/发布日期，**不是抓取时间**。补跑历史数据时填真实日期 |
| `source` | string | 1~200 | 来源站点名（如「新区政府采购」），会直接显示在看板上 |
| `source_group` | string | 1~50 | `official` / `procurement` / `intent` / `exchange` / `search`。**不降级**：未知值原样保留。⚠️ `internal` 是**保留值**（工作台自产事件专用，见 §4），采集器提交会被拒（400） |
| `event_type` | string | 1~50 | 10 类之一，见 §4。未知值降级为 `other` |
| `confidence` | string | 1~50 | `strong` / `candidate` / `none`。未知值降级为 `none` |

**可选 12 项**（其中 `chain` / `track` 为契约 1.7 **遗留字段**：受理但忽略 —— 新采集器不必提交，其余 10 项按需填写）：

| 字段 | 类型 | 长度 | 说明 |
|------|------|------|------|
| `collected_at` | datetime | ISO 8601 | 采集入库时间（V1.8 起可选）。**可选** —— 不传时工作台自动取入库时刻。与 `event_date` 语义不同：`event_date` 是事件发生日期，`collected_at` 是事件进入工作台的时刻 |
| `is_noise` | bool | — | 默认 `false`。判 `true` 的事件**默认不展示**（疑似误命中，如外地主体） |
| `url` | string | ≤2000 | 原文链接。看板上有显式「查看原文」按钮。**拿不到就留空，不要编造** |
| `summary` | string | — | 要点即可（≤400 字）。看板**不渲染长文** |
| `project_id` | string | ≤100 | 命中项目池的项目 id。**不在池中时留空但事件照收**（此时事件标「未归类」）。**采集侧仍应主动匹配**；留空时工作台会做一层保守兜底（只补空、绝不覆盖，命中记于 `raw_data._workbench_auto_match`），不要依赖它 |
| `chain` | string | ≤100 | **遗留字段（deprecated，契约 1.7）**：片区链。**受理但忽略**——不入库、仅 warning。新采集器不必提交 |
| `track` | string | ≤100 | **遗留字段（deprecated，契约 1.7）**：赛道。**受理但忽略**——板块不再由它推导（改由命中项目继承）。新采集器不必提交 |
| `street_scope` | string | ≤50 | 按街道 / 片区标注。**取值由采集侧的区域配置决定，工作台不预设、不校验**。判不出来就省略，不要猜 |
| `department` | string | ≤100 | 匹配到的新区部门，可为空 |
| `tendering_org` | string | ≤200 | **招标/采购单位**（契约1.5新增）。详情重点区展示；未提供时界面回落显示 `department`。从公告标题或正文提取，拿不到就留空 |
| `winning_org` | string | ≤200 | **中标/成交/签约单位**（契约1.5新增）。**仅 `result` / `signing` 类型在界面展示**（卡片与详情）。从结果公告/签约信息提取，拿不到就留空 |
| `raw_data` | object | — | 原始记录，便于溯源。**未知枚举的原始值由工作台自动写入 `_downgraded` 字段**（供将来回填） |

### 3.3 结束批次

```
POST /api/ingest/runs/{run_id}/finish
```

```json
{
  "status": "success",
  "source_counts": { "official": 20, "procurement": 33 },
  "merged_count": 45,
  "strong_hits": 2,
  "candidate_hits": 4,
  "noise_blocked": 0,
  "source_count": 5,
  "event_count": 45,
  "failed_sources": [ { "source": "某交易平台", "error": "需要浏览器渲染" } ]
}
```

| 字段 | 必填 | 说明 |
|------|------|------|
| `status` | **是** | `success` / `partial` / `failed`。未知值降级为 `partial` |
| `source_counts` | 否 | 各来源分组的原始条数。显示在「采集状态」页 |
| `merged_count` | 否 | 归一化后的合并事件数 |
| `strong_hits` / `candidate_hits` / `noise_blocked` | 否 | 质量趋势图的三个分项。**不报就没有趋势** |
| `source_count` | 否 | 本次参与采集的来源数 |
| `event_count` | 否 | 上报值**不被采信** —— 工作台以自己库内行数为准，不一致时只记 warning |
| `failed_sources` | 否 | 失败来源清单。**必须填**，见 §6 |
| `error_msg` | 否 | 批次级失败原因 |

**状态怎么选**：

| 情况 | status |
|------|--------|
| 全部来源成功 | `success` |
| 部分来源失败但**产出了事件** | `partial` |
| 全部来源失败、一条都没写进去 | `failed` |
| 全部条数都是重复跳过（幂等生效） | `success` —— 数据本来就在库里，这不是失败 |

### 3.4 维护项目池（单项目 upsert / 全量替换）

**日常通道：单项目 upsert**（D101）—— 新增项目或修正锚点时用它，幂等 by id：

```
PUT /api/ingest/projects/{id}
```

```json
{
  "id": "example-project",
  "name": "某项目",
  "priority": "A",
  "aliases": ["某项目"],
  "geography_anchors": ["某地标"],
  "entity_anchors": ["某主体"]
}
```

- `id` 必须与路径一致（不一致返回 422）。
- `sector` **可选**：填写则作为该项目的板块归属（须与工作台已有板块名一致）；不填则工作台按区域默认回落。
- `chain` / `track` 为契约 1.7**遗留字段**：提交也受理，但**被忽略、不入库**。
- **停用只能由人在界面执行**（本端点永远置 `is_active=True`）。
- 项目池权威源是工作台 DB（锚点已入库，D99）；profile 文件只是**首启种子**（D107）；团队批量编辑走 **CSV**，JSON 仅作**备份 / 迁移**（口径已由「JSON 为导入导出迁移通道」变更，见 §2.1）。

**部署期工具：全量替换**（D101 起退役）

```
POST /api/ingest/projects
```

```json
{
  "contract_version": "1.7",
  "projects": [ { "id": "example-project", "name": "某项目" } ]
}
```

**覆盖式幂等**：这份清单就是"当前的项目池"，清单里没有的项目会被**停用**（不删除）。
空清单视为上游异常，直接忽略。**仅供种子脚本与迁移使用，Agent 日常不要用它。**

---

## 四、枚举取值

| 枚举 | 取值 | 未知值 |
|------|------|--------|
| `event_type` | `intent` `procurement` `result` `budget` `signing` `construction` `renewal` `policy` `enterprise` `other` | → `other` |
| `confidence` | `strong` `candidate` `none` | → `none` |
| `source_group` | `official` `procurement` `intent` `exchange` `search`；另有保留值 `internal`（**仅工作台自产事件可用，采集器提交被拒**） | **不降级** |
| `street_scope` | 由采集侧决定（自由文本，工作台不预设取值） | 原样保留 |

**`event_type` 的影响很大**：前 7 类是**机会类**（含 renewal 合同到期提醒，可能进「值得关注」区），后 3 类是**背景类**（永不进）。
判错会让看板的「值得关注」区失真 —— 这正是 Agent 读页面比关键词规则强的地方。

一个真实教训：某会议新闻标题含「平安**建设**领导小组…**召开**」，
被关键词规则误判为 `construction`（开工建设，属机会类），
于是看板的「值得关注」区被会议新闻淹没。**类型判断要读内容，不要只看词**。

**`renewal`（合同到期提醒）何时用**：工作台自己会基于合同台账生成到期提醒
（`source_group=internal`，不经采集器；台账含我方与竞对两类合同，V2.2）。
**采集器只有一种情况应报 `renewal`**：
在公开渠道发现**存量项目的重新招标 / 采购公告**（续约信号的外部佐证；竞对合同到期后
客户重新招标也是同类信号）——
此时按本契约正常提交，`source_group` 用公开渠道值（`official` / `procurement` 等）、
`url` 必填（公告原文就是佐证）。其余"项目到期/合同续约"类新闻若无公告佐证，报 `other`。

---

## 五、契约版本协商

契约版本由 `contract_version` 字段携带（当前 `1.7`）。

**v1.3 → v1.4 变了什么**：`source_group` 新增**保留值** `internal` —— 它声明"此事件由工作台内部推导"（合同到期提醒等），
**采集器提交它会被拒绝**（400）。其余未知值仍原样保留不降级。
拒绝的原因见 `docs/ADR/ADR-009-renewal-origin.md`：溯源不可伪造 + 工作台 scheduler 的幂等更新/归档逻辑以该值圈定自己的事件。
旧采集器（申报 `1.3`）**不受影响**——主版本同为 `1`，仅记 warning。

**v1.4 → v1.5 变了什么**：新增两个**可选**字段 `tendering_org`（招标/采购单位）与
`winning_org`（中标/成交/签约单位，仅 `result` / `signing` 类型界面展示）。向后兼容，旧采集器照常工作。

**v1.5 → v1.6 变了什么**：`trigger` 枚举新增 `agent` —— 批次历史如实反映驱动方式
（Agent 每日提交）；`scheduled` 语义收窄为「工作台内置调度器触发」，历史批次不回改。
旧采集器（申报 `1.5` 及以下）**不受影响**——主版本同为 `1`，仅记 warning。

**v1.6 → v1.7 变了什么**：`track`（赛道）/ `chain`（片区链）转**遗留字段（deprecated）**。
工作台不再由 `track` 推导板块 —— 事件的关联板块改由**命中的项目继承**
（`project_id → 项目所属板块`）；没命中项目即「未归类」。这是一次对采集侧的**减负**（减法）：
- **旧采集器无需改动**：仍可提交 `track` / `chain`，工作台**受理但忽略**（不报错、不入库、仅 warning）；
- **新采集器可省掉**这两个字段的计算；`GET /api/ingest/projects` 的返回项也不再含它们（板块由 `sector` 表达）。
- 主版本仍为 `1`，向后兼容（旧采集器不受影响）。

| 情况 | 行为 |
|------|------|
| 主版本相同（如 `1.6` vs `1.7`） | **受理**，记 warning |
| 主版本不同（如 `2.0`） | **拒绝**（400） |
| 版本号无法解析 | **拒绝**（400） |

只比较主版本是刻意的折中：全量严格校验会让旧采集器**突然失效**，
而采集器常常在另一台机器上、更新滞后；但主版本变化意味着破坏性改动，必须挡住。

---

## 六、六条纪律（每条都有原因）

### 1. 绝不编造

标题、URL、日期、金额必须在来源页面上**真实存在**。宁可少报，不可假报。

> 工作台用内容指纹去重，但**去重挡不住编造** —— 编造的数据看起来跟真的一样。
> 这是整条链路里唯一无法用代码兜住的约束。

### 2. 批次必须落终态

无论成功、部分失败还是完全失败，都要调 `finish`。

> 漏调会让批次永远停在 `running`。工作台只允许一个批次在跑，
> 一条卡住的批次会**挡住后续所有采集**。工作台侧有超时清理（>30 分钟标记失败）兜底，
> 但不要依赖它。

### 3. 未知枚举降级承接，不报错

`event_type` 未知 → `other`，`confidence` 未知 → `none`。

> 这是刻意的：工作台**不会因为你送了新枚举而拒绝整批**。
> 否则两侧版本不同步时，一整批 100 条会全灭。

### 4. 匹配由你完成

见 §2。工作台不做匹配。

> **采集侧仍应主动匹配**：工作台仅在你**留空 `project_id`** 时做一层保守兜底
> （确定性纯函数、只补空、绝不覆盖，命中记于 `raw_data._workbench_auto_match`）。
> 它是防漏配的安全网，不是"匹配可以不做"的许可。

### 5. 重复提交是安全的

同一份数据重复提交只会被跳过（`skipped` 计数）。**重试、重跑、补跑都不需要先清理数据。**

> 幂等由数据库层保证（`content_hash` 的 UNIQUE 约束），不依赖你自觉。

### 6. 来源成败都要留痕

失败的来源要写进 `failed_sources`。

> 静默跳过会让「信息长期不更新」无法被发现 —— 那是本项目记录过的真实事故：
> 数据源悄悄失效、没人察觉，直到有人问"怎么一个月没新闻了"。

---

## 七、完整可运行示例

```python
"""最小采集器：读一份 JSON，按契约提交到工作台。"""
import json
import os
import urllib.request

BASE = os.environ.get("WORKBENCH_BASE_URL", "http://127.0.0.1:8000")
TOKEN = os.environ["INGEST_TOKEN"]
HEADERS = {"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"}


def call(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{BASE}{path}", data=data, method=method)
    for key, value in HEADERS.items():
        req.add_header(key, value)
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.loads(response.read().decode() or "{}")


def submit(events: list[dict], *, slot: str = "ad_hoc") -> None:
    # ① 开启批次
    run_id = call("POST", "/api/ingest/runs", {"slot": slot, "trigger": "manual"})["run_id"]
    print(f"批次 {run_id} 已开启")

    try:
        # ② 写入事件（每批 ≤100 条，自己分片）
        for start in range(0, len(events), 100):
            batch = events[start : start + 100]
            result = call("POST", "/api/ingest/events", {
                "contract_version": "1.7",
                "run_id": run_id,
                "events": batch,
            })
            print(f"  新增 {result['created']} / 跳过 {result['skipped']} / 失败 {result['failed']}")

        # ③ 结束批次 —— 必须调用
        call("POST", f"/api/ingest/runs/{run_id}/finish", {
            "status": "success",
            "merged_count": len(events),
            "source_count": len({e["source"] for e in events}),
        })
        print("批次已结束")
    except Exception as exc:
        # 失败也要落终态，否则会挡住后续所有采集
        call("POST", f"/api/ingest/runs/{run_id}/finish", {
            "status": "failed",
            "error_msg": str(exc)[:300],
        })
        raise


if __name__ == "__main__":
    submit([
        {
            "title": "某产业园二期项目开工",
            "event_date": "2026-09-12",
            "source": "某新闻媒体",
            "source_group": "search",
            "event_type": "construction",
            "confidence": "strong",
            "url": "https://example.com/news/123",
            "summary": "项目总投资约 5 亿元，预计明年投产。",
        }
    ])
```

---

## 八、常见错误与状态码

| 状态码 | 含义 | 怎么办 |
|--------|------|--------|
| `401` | 令牌无效或缺失 | 检查 `INGEST_TOKEN` 是否与工作台 `.env` 里的一致。**不要用界面登录口令** |
| `403` | 令牌有效但角色不对 | `INGEST_TOKEN` 只能访问 `/api/ingest/*`。用错了令牌（如 `AGENT_TOKEN`） |
| `404` | 批次不存在 | `run_id` 写错，或该批次已被清理 |
| `400` | 契约主版本不匹配 / 参数非法 | 见响应里的 `detail` |
| `422` | 请求体结构不对（如 `events` 超过 100 条） | 检查字段名与数量上限。**不是"降级承接"的场景** —— 请修正后重试 |
| `5xx` | 工作台侧错误 | 可以重试；重复提交是安全的 |

**关于 5xx 与重试**：如果 `/events` 返回 5xx，**数据未落盘**，直接重试即可。
工作台在写接口里显式提交并回读校验，把"返回 200"与"已落盘"绑成同一件事 ——
所以收到 200 就一定是真的写进去了。

---

## 九、交给 Agent 的那段提示词

工作台**片区动态看板的空状态**里有一段提示词，复制发给 AI 助手即可。
它同时随 `GET /api/monitor/contract` 的 **`agent_prompt`** 字段返回 ——
**那份是权威版本**（含正确的、已配置好的工作台地址），本文档不重复粘贴，
以免两处内容漂移。

### 它长什么样 / 为什么这样设计

只有**一段**，结构是「背景 → 先跟用户确认 → 选一条路径 → 契约 → 纪律」。

三个刻意的设计：

**① 第一步就是"先跟用户确认"，且写明"不要自己假定"。**

采集范围（覆盖哪些区域、关注哪类信息、有没有现成数据、多久更新一次）
**必须由使用方决定**。工作台不预设 —— 早先的版本里写死了
"搜索 <片区> 的近期动态，关注采购/招标/中标、项目开工/签约…"，
那等于替使用方规定了采集范围：换个片区、换个关注点就全错，
而使用者甚至不会意识到"这里本来可以改"。

**② 覆盖两种真实起点。**

| 起点 | 路径 |
|------|------|
| 还没有采集器 | 从零实现：自己选来源、写解析、做匹配，再按契约提交 |
| 已有采集器或现成数据 | 按契约**改造数据格式**，接入提交 |

只写"从零实现"的话，已经有数据的人会以为无从下手 ——
而"按契约改造"往往是更省事的那条路。

**③ 明确"怎么采由你决定"。**

脚本抓固定来源、用搜索能力补充、或两者结合 —— 都行。
**契约是唯一的约束，实现方式不限。**
所以提示词里不含任何实现细节（不提某个参考实现、不提贡献文件这类内部机制）。

### 它会告诉 Agent 什么

- 三步接口（`runs` → `events` → `finish`）与认证方式
- 项目池取用（`GET /api/ingest/projects`）与单项目 upsert（`PUT /api/ingest/projects/{id}`）；
  批次 `trigger` 三值（`agent` / `manual` / `scheduled`）如实填写
- 事件字段：必填 6 个 / 可选 10 个
- 枚举取值（`event_type` / `confidence` / `source_group`）
- **哪些判断必须由采集侧完成**（`project_id` / `confidence` / `is_noise` / `event_type`；`chain` / `track` 已废弃，不必计算）
- 五条纪律（绝不编造 / 落终态 / 幂等 / 未知枚举降级 / 请求体必须 UTF-8 编码）
- 本文档的路径（供深入阅读）

它**不会**告诉 Agent 采集什么区域、关注哪些客户、盯哪些信息类型 ——
那些由 Agent 与使用方对话确认。

---

## 十、参考实现（可选）

采集层是**独立交付物**，已移出工作台仓库（ADR-008）—— 它可能单独部署或位于另一台机器，
因此本文档**不再指向任何仓库内的参考实现文件路径**。

要以某个现成实现为起点，或自己从头写，都**以工作台提供的契约规范为准**：

```
GET <工作台地址>/api/ingest/contract      （用同一个 INGEST_TOKEN）
```

那份与本文档同源，是权威版本。

> ⚠️ **参考实现是可选的，不是前提。** 采集器是**独立交付物**，可以整个搬走 ——
> 所以你完全可以用类似的实现，也可以按本规范自己重写。
> **契约是唯一的约束，实现方式不限。**
>
> 工作台的界面**不会**引导你用它 —— 该不该复用某个现成实现，
> 是使用方与 Agent 对话时该决定的事，不该由工作台预设。