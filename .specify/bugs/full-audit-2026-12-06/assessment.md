# Bug Assessment: 非遗 MCP 扩充后暴露的上下文爆炸 / 隐私漏脱敏 / 契约描述错误

- **Slug**: full-audit-2026-12-06
- **Created**: 2026-12-06T01:30:00+08:00
- **Source**: 用户请求「调用 spec-kit 的 debug 找出系统问题并 fix」（全项目审查，聚焦本轮 scfy 扩充 69→84 后的新边界）
- **Verdict**: valid（4 项确凿缺陷，2 项 high）
- **Severity**: high
- **Method**: 只读扫描 + **对真实上游数据逐条回源取证**（`server._call` 实调 + 原始回包与脱敏后回包逐字段 diff）。
  与前三轮（`full-audit-2026-11-17 / -11-27 / -11-30`，共 28 项全 verified）的关系：本轮命中的是
  **今天新增的 15 个接口引入的新面**，不重复已修项。本阶段未改任何源码。
- **Status**: 仅评估，待 `/speckit.bug.fix slug=full-audit-2026-12-06`。

## Report（审查范围与取证口径）

本轮改动：`ScfyCatalog` 新增 15 个接口（目录 69→84）、`intent_filter` 族过滤改显式查表、
`agent/app/main.py` 启动告警、`nodes.py` 的 `mcpHubDisabled` 标记。审查覆盖这四处新代码
与其在下游（hub `_call` 的脱敏/截断/缓存、agent 工具注入、MCP 准入）产生的交互。

取证方式：**不看模式命中就定级**，而是拿真实上游回包与 hub 处理后的回包逐字段 diff，
再据此判定。三个 high/medium 项均由实测数据支撑（体积、字段值、误脱敏前后对照）。

## 严重程度汇总

| 级别 | 数量 | 主题 |
|---|---|---|
| high | 2 | 单次工具调用 6.8 万 token 且截断完全未生效；传承人精确住址未脱敏 |
| medium | 1 | 18 位系统 id 被误当身份证打码 |
| low | 1 | 契约 summary 与实际返回不符（「项目清单」实为「传承人档案」） |

---

## HIGH

### H1. `inheritor_type_circular` 单次返回 203,692 字符（≈6.8 万 token），且截断逻辑对 dict 包裹的列表完全不生效

- **文件位置**：`mcp-hub/mcp_hub/scfy/server.py:342-353`（`_call` 的脱敏与截断）
- **已复核**：是（实调 `server._call('inheritor_type_circular', area='四川省')` 并量体积）
- **症状**：该接口的 `data` 是 `{total, data:[...], projectTypeMap, name}` 结构，
  而截断只判断顶层：

  ```python
  if isinstance(data, list) and len(data) > 50:
      out["truncated"] = True
      out["data"] = data[:50]
  ```

  顶层是 `dict` ⇒ **整段截断完全跳过**（实测 `truncated=None`、`totalItems=None`）。
- **证据**（2026-12-06 实调，公网 base）：
  ```
  inheritor_type_circular: ok=True 体积=203692字符 (~67897 token) 截断=None
    data 是 dict，内层 data 类型=list 长度=37
  ```
  每行约 5,975 字符 —— 因为每行是一份**传承人完整档案**，含 `features` / `survival` /
  `object_place` / `environment` 等数千字的项目长文（蜀锦一条 `survival` 就 900+ 字）。
- **为什么严重**：单轮最多 4 次 MCP 调用（`MCP_MAX_CALLS_PER_SERVER=4`），
  若两次撞上本接口即 13.6 万 token，直接顶穿 128k 上下文。历史上「分析已完成，但本次生成中断」
  就是同类体积问题。且**即使按条数截到 50 条也无效** —— 50 × 5,975 = 29.9 万字符，
  所以「只放宽 `isinstance` 判断」是错修法，必须改成**按字符预算截断**。
- **影响面**：`inheritor_type_circular`（本轮新增）、`inheritor_type_circular_info_list`
  （分页可缓解，但不传 `pageSize` 时上游默认可能很大）、以及任何未来返回 dict 内嵌大列表的接口。

### H2. 传承人精确住址 `address` / 邮编 `postcode` 未脱敏 —— 本轮新接口把「档案全字段」送进模型上下文

- **文件位置**：`mcp-hub/mcp_hub/scfy/server.py:225-227`（`_PII_KEY_RE`）
- **已复核**：是（原始回包与脱敏后回包逐字段 diff）
- **症状**：`_PII_KEY_RE` 只覆盖
  `id_card|identity|card_no|cert_no|phone|mobile|tel|contact|wechat|wx_no|email|身份证|电话|手机`，
  **没有 address / postcode / birthday**。
- **证据**（同一行传承人档案，脱敏后仍未变）：
  ```
  ⚠ address  = '成都市浣花南路268号'   (未脱敏)
  ⚠ postcode = '610072'                (未脱敏)
  ⚠ birthday = '1944-03'               (未脱敏)
  create_user: '241917233528307712' -> '241917********7712'   ← 反而被误伤（见 M1）
  id_card_text: '510103194303203010' -> '****************10'   ← 正常脱敏
  ```
- **为什么严重**：旧的 69 个工具里，传承人相关接口只返回姓名/级别/项目等公开名录信息，
  不含住址。本轮新增的 `inheritor_type_circular` / `inheritor_type_circular_info_list`
  **整行返回档案全字段**，于是「精确到门牌号的住址」第一次进入模型上下文与 hub 缓存。
  hub 注释自己写着「脱敏必须在数据离开上游的第一跳完成」，此处漏项直接击穿了这条纪律。
- **关键约束（修法必须遵守）**：**不能把 `addr` 加进正则**。
  实测 `shop_address_distribution` 与 `health_base_list` 的 `addr`/`addr_id` 是
  **商户/基地地址（公开业务数据）**，加 `addr` 会把工坊地址一起打码，破坏业务可用性。
  只加 `address` / `postcode` 即可精确覆盖个人住址。

---

## MEDIUM

### M1. 18 位系统 id 被误当身份证打码 —— 审计与排障无法追溯

- **文件位置**：`mcp-hub/mcp_hub/scfy/server.py:228`、`:234`（`_ID_RE` 纯 18 位数字匹配）
- **已复核**：是（diff 显示 `create_user` 被改）
- **症状**：`_ID_RE = (\d{6})(\d{8})(\d{3}[\dXx])` 只按「18 位连续数字」判定，
  不校验出生日期是否合法、也不校验末位校验码。雪花 id `241917233528307712`
  被拆成 `241917` + `********` + `7712`。
- **影响**：`create_user` / `modify_user` 这类操作人 id 被破坏，
  出问题时无法从工具结果回溯是谁创建/修改了档案；且脱敏计数被虚高（本轮实测 18 处里有 1 处是误伤）。
- **修法**：加 GB 11643 校验位判定（mod 11-2），校验不过就不打码。
  这同时能挡住绝大多数雪花 id（其末位几乎不可能恰好符合校验位）。

---

## LOW

### L1. 契约 summary 与实际返回不符：`inheritor_type_circular` 写的是「项目清单」，实际返回「传承人档案」

- **文件位置**：`server/aios-integration-scfy/.../contract/ScfyCatalog.java`（`inheritor_type_circular` 条目）
- **已复核**：是（实测返回行含 `name`=刘晨曦、`id_card`、`profession`=蜀锦织造、`position`=技术顾问）
- **症状**：上一轮我按接口名 `getInheritorTypeCircular` 推断为「按门类统计的环形图」，
  写成「纳入统计的非遗项目清单」。实测返回的是**传承人档案行**，
  `project_name` 只是其中一个关联字段；`name` 字段恒为「类别」不具区分意义。
- **影响**：模型据 summary 判断何时调用，描述错了会让它在「要项目清单」时调错接口
  （正确的是 `nmch_project_type_circular_info_list`）。属误导而非崩溃。
- **修法**：改 summary 与 note，明确「返回传承人档案行（含个人字段）」+ 指向正确的项目清单接口。

---

## 附带发现（不计入本轮 fix，但需记录）

- **`AIOS_SCFY_BASE_URL` 无 fallback**：当前 hub 指向内网 `192.168.0.205:16060`，
  实测该内网**间歇性断连**（本轮取证时命中 `502 upstream connect failed: connection timed out`），
  一断则全部非遗查询失败。`catalog.base_url()` 是单值、无降级。
  建议：默认回公网（更稳），内网作为排障覆盖；或加「主备切换」。
  这是运行态/配置问题，不是代码缺陷，故不纳入本轮 fix，列为 Open Question。

## Proposed Remediation

**Preferred**：

1. **H1**：把截断从「按条数」改成「按字符预算」。新增 `_truncate_payload(data)`：
   递归下钻到 dict 内的 list，按 `SCFY_MAX_RESULT_CHARS`（默认 12000 字符，可 env 覆盖）
   截断，并在结果里带 `truncated` / `totalItems` / `omittedFields`。
   顶层 list 与 dict 内嵌 list 走同一套判据，不再依赖 `isinstance(data, list)`。
2. **H2**：`_PII_KEY_RE` 增加 `address` / `postcode`（**不加 `addr`**），并在注释里写清
   为什么必须区分这两者（商户地址是公开业务数据）。
3. **M1**：`_ID_RE` 的替换回调里加 GB 11643 校验位校验，不通过则原样返回。
4. **L1**：`ScfyCatalog` 修正 `inheritor_type_circular` 的 summary/note。

**Alternatives**：
- H1 也可在 agent 侧加「单工具结果上限」兜底（两层都做更稳，但本轮先修 hub，因为 hub 是数据离开上游的第一跳，且 agent 侧改动会影响所有连接器）。
- H2 也可在契约层给每个接口声明 `piiFields` 白名单（最精确，但改动大、15 个接口都要写）。本轮先用字段名精确化，留作后续。

**Files likely to change**：
- `mcp-hub/mcp_hub/scfy/server.py`
- `server/aios-integration-scfy/src/main/java/cn/aios/integration/scfy/contract/ScfyCatalog.java`

**Tests to add or update**：
- `scripts/_verify_scfy_payload_guard.py`：H1 体积上限（`area=四川省` 必须 ≤ 预算且 `truncated=true`）、
  H2 住址脱敏（`address`/`postcode` 必须被打码，`addr` 必须**不**被打码）、
  M1 雪花 id 不被误伤、L1 契约描述含「传承人档案」。
- 导出目录后确认 summary 变更生效。

## Risks & Considerations

- H1 的字符预算会改变既有工具的回包长度（尤其影像明细、传承人列表）。预算取值需兼顾
  「模型能答」与「不爆上下文」，默认 12000 字符 ≈ 4000 token，单轮 4 次调用 ≈ 1.6 万 token，留足余量。
- 截断会丢字段，模型可能因此答不全。必须**显式告知**（`truncated`/`omittedFields`），
  否则模型会把「被截断」当成「数据就这些」—— 这与本仓「空集不等于没有」的既有纪律同源。
- H2 若加错（加了 `addr`）会破坏工坊/基地地址展示，属可见业务回退，必须在测试里钉死。
- M1 的校验位判定会让一部分**真实身份证**（末位校验不合规的脏数据）漏脱敏；
  两害相权，脏数据本来就是无效证件号，取「不误伤业务 id」。

## Open Questions

- [NEEDS CLARIFICATION] `AIOS_SCFY_BASE_URL` 默认应指公网还是内网？内网数据更全（成都传承人 666 页 vs 公网 72），
  但间歇断连；建议公网为默认、内网仅排障覆盖。
- [NEEDS CLARIFICATION] 是否要给 agent 侧也加单工具结果上限（会影响所有连接器，需单独评估）。
