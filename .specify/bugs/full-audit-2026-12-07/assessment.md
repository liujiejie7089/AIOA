# Bug Assessment: 全系统审查 2026-12-07（编排修复 + 提速提质方案后的新边界）

- **Slug**: full-audit-2026-12-07
- **Created**: 2026-12-07T22:10:00+08:00
- **Source**: 用户「可以修改代码，再重新整个系统给我审查一下」
- **Verdict**: valid（15 项确凿缺陷：3 high / 9 medium / 3 low）
- **Severity**: high
- **Method**: 四路并行只读审查（agent Python / mcp-hub+Java server / H5 前端 / 测试与工程化），
  关键项由主审逐条 Read 复核源码后确认。本阶段**未修改任何源码**。
- **Status**: 仅评估，待 `/speckit.bug.fix slug=full-audit-2026-12-07`。

## 与历史四轮的关系

`full-audit-2026-11-17 / -11-27 / -11-30 / -12-06` 共 32 项已 verified。本轮聚焦
**12-06 之后新增的代码面**（`heritage_workshop_query`、`intent_filter` 工坊分支、
L1-L4 提示词 + 出口清洗、H5 宽表卡片化/链接渲染、`docs/112` 零改码方案暴露的配置面）
与四路审查新发现的全局高危边界。已修项（体积截断、address/postcode 脱敏、18 位 id 误打码、
裸 `#`、空表浅绿方块、langsmith 回溯、H5 assets 漏 COPY）不重复报告。

## 严重程度汇总

| 级别 | 数量 | 主题 |
|---|---|---|
| high | 3 | RESTRICTED 准入 fail-open；幂等把拒绝/失败当成功回放；compose 未透传 7 个 agent 旋钮 |
| medium | 9 | 清单被统计挤掉；注入门槛用错；L1-L4 标注被清洗；type2/3 丢失；机构额度死代码+并发；幂等跨用户；回滚事务内推送；非字符串 PII 漏脱敏；流式无 `ans` 类 + 代码围栏被改写 |
| low | 3 | accessDenied 未透传；boolean schema 漂移；流式断网丢正文 / `ansPlainText` 误剥 |

---

## HIGH

### H1. RESTRICTED 连接器平台定义缺失时 fail-open，四层闸门全部跳过

- **文件位置**：`server/aios-resource/.../ConnectorTenantAccessService.java:98-105, 189-195`
- **已复核**：是（主审 Read 源码确认）
- **证据**：`requiresTenantAccess()` 在 `findDef()` 返回 null 时 `return false`；
  `decide()` 随即 `if (!requiresTenantAccess(code)) return Decision.ok(...)` 直接放行。
  `findDef()` 只认 `tenant_id=0 AND status=ACTIVE` 的平台行。
- **触发条件**：`connector_def` 里 scfy（或其它 RESTRICTED 连接器）的平台行被删/改非 ACTIVE，或迁移未执行/回滚。
- **后果**：任何登录用户可调用全部 84 个 scfy 工具——平台白名单、租户启用态、机构/用户白名单四层全绕过，
  非遗受控数据越权可见。注释「隐藏工具不是安全边界」恰恰证明 manifest 隐藏不构成防线。
- **建议修法**：RESTRICTED/TENANT 连接器改为 fail-closed（配置缺失 `Decision.deny`）；仅 OPEN 类放行；
  迁移补齐平台行 + 启动期校验，不把「查不到」解释为「不需要授权」。
- **风险**：需确认历史数据里是否存在缺失平台行的 connector，避免修后误锁。

### H2. 幂等闸门把「被拒/失败」的审计行当成功回放，且跨用户可重放他人结果

- **文件位置**：`server/aios-bridge/.../ToolInvocationService.java:109-123, 306-326, 454-462`；
  `V59__bridge_tool_gateway.sql:24` 唯一键 `(tenant_id, tool_code, idempotency_key)`
- **已复核**：是（主审 Read 源码 + grep 唯一键确认）
- **证据**：`logDenied()` 也写 `idempotencyKey`，`finalize()` 失败路径写 `errorCode`；
  回放判据只排除 `PENDING_APPROVAL`，随后无条件 `resp(true,"DEDUPED")` +
  `dispatcher.extract(prev.getResultBody(), ...)`。被拒行从未写 `resultBody` ⇒ `data=null`。
  `findByIdem` 只按 tenant+tool+key，不校验 `prev.userId`。
- **触发条件**：①同 key 先被拒/失败后权限恢复重试；②同租户两用户用了同一 key（或模型生成固定键 `"1"`）。
- **后果**：①「成功但无数据」⇒ 模型编「查无结果」；失败回包被当正常数据。②后到用户拿到先到用户的完整业务数据
  （租户内跨用户泄露），外部副作用不再执行。唯一键永久占位，被拒键被毒化。
- **建议修法**：回放仅允许 `errorCode==null && resultBody!=null`；失败/拒绝路径置空 idempotency_key；
  幂等键作用域加 user_id（唯一键同步四元组）或回放前校验 userId 一致。

### H3. compose 未透传 7 个 agent 配置项，改 .env 静默无效

- **文件位置**：`deploy/docker-compose.yml:337-398`（agent.environment 为显式枚举）；
  `agent/aios_ai/config.py:57-66,113-115`；`deploy/.env(.production/.development)` 均显式配了这些值
- **已复核**：是（主审 Read compose 全文确认无这些键）
- **证据**：遗漏 `AGENT_STREAM / AGENT_PARALLEL_TOOLS / AGENT_MAX_CONCURRENCY / PG_DSN / HOST / PORT / LOG_LEVEL`。
  compose 用 enumerate 方式写 environment，`.env` 无对应行则进不了容器；`config.py:125-128` 回落默认值，无任何报错。
- **触发条件**：按 `.env` 注释调并发 4→8、排障设 `AGENT_STREAM=false` / `LOG_LEVEL=DEBUG`。
- **后果**：容量决策与排障开关全部静默失效；容易把「配置没生效」误判成代码问题。
- **建议修法**：agent.environment 补 `${AGENT_MAX_CONCURRENCY:-4}` 等映射；
  `_check_compose_env_wiring.py` 当前只校验 server（`SERVICE="server"` 硬编码），agent 侧是盲区，需扩展。

---

## MEDIUM

### M1. 工坊清单被统计明细挤掉：`limit` 与 `_RESULT_CAP` 共用 30 条配额
- **位置**：`agent/aios_ai/tools/heritage_workshop_query.py:225-226, 236, 82`
- **证据**：每一步 rows `[:limit]`，末尾统一 `unique[:_RESULT_CAP]=[:30]`，`shop_table` 清单排最后。
  `limit=20` 时前序 summary+pie(20)+map(20) 已 40+ 条，清单一进不了 results。
- **后果**：与 `docs/110`「limit 只约束清单、不挤掉主干」相反；用户要清单时拿到统计明细。
- **修法**：按 purpose 分桶，summary 归 stats 不占配额；list 单独保留 limit 条并优先写入。

### M2. 编排工具注入门槛用错：有任何 MCP 工具就注入非遗编排工具
- **位置**：`agent/aios_ai/capabilities/providers.py:97-104`（主审已复核）
- **证据**：`if not tools: return []` 后无条件追加两个编排工具，不检查是否存在 `mcp__scfy__*`。
- **后果**：租户只开企微/邮箱未开 scfy 时，编排工具仍入表但内部 `mcp__scfy__shop_*` 必然失败；
  `builder.py` 的「数据源未开通」判据因「有编排工具」永不成立。
- **修法**：`list_specs` 中先判断 tools 是否含 `mcp__scfy__` 前缀，没有就不追加。

### M3. 提示词要求标 L1-L4，出口清洗把等级标签当内部术语删掉
- **位置**：`agent/aios_ai/graph/answer_sanitize.py:195-196`（主审已复核）；提示词 `builder.py:600-607`
- **证据**：`_INTERNAL_RULE_RE` 含 `L[1-6]\s*(政府官网|...)`；实测标注「（L1 政府官网）」被删成空括号。
- **后果**：用户看不到等级标注，与【通用输出与排版规范】冲突；且只删部分组合，标注时有时无。
- **修法**：从正则移除 L1-L4 分支（提示词已要求用户可见），两处口径统一。

### M4. `shop_map_chart` 的 type2/type3 被静默丢弃
- **位置**：`heritage_workshop_query.py:126-138`
- **证据**：`_upstream_rows` key 元组中 type1 先于 type2/3，命中第一个 list 即 return；真实回包三组并存。
- **后果**：区域分布只剩 type1，漏区县级/另一口径；与「字段逐字取自上游」承诺不符。
- **修法**：每个命中的 list key 分别生成 item（purpose 带 key 后缀）。

### M5. 机构额度扣减与 403 级联是死代码，且 consume 读-改-写丢失更新
- **位置**：`server/aios-org/.../QuotaService.java:536-600`；`RunService.java:207-229`
- **证据**：全仓 `assertConsumable` 仅定义处命中，`.consume(` 在 server 零命中；RunService 只查个人/公司池。
- **后果**：冻结/耗尽机构不被 403（文案永不触发）；并发 consume 丢失更新，`used_tokens` 偏低，看板失真。
- **修法**：准入链接入 assertConsumable；consume 改原子 SQL 并检查影响行数；补端到端测试。

### M6. 模型配置回滚在事务未提交时就推送 agent
- **位置**：`server/aios-admin/.../ModelConfigService.java:975-1002`
- **证据**：`@Transactional` 内 delete+insert 后第 994 行 `push()`，HTTP 全量替换 agent 内存注册表。
- **后果**：apply 成功但事务提交失败时，agent 已切回滚后配置、DB 仍是旧配置；窗口内调用 400/静默回落。
- **修法**：`push()` 移到 `afterCommit`；失败返回 synced=false；回滚加分布式锁。

### M7. 敏感字段为 JSON 数字时完全绕过脱敏
- **位置**：`mcp-hub/mcp_hub/scfy/server.py:293-319`（主审已复核）
- **证据**：命中 `_PII_KEY_RE` 的键只有 `isinstance(v,str)` 才掩码，int/float 落 `else: out[k]=v` 原样透传。
- **后果**：上游把 phone/postcode/id_card 序列化为 JSON number 时，脱敏闸门失效，原值进缓存与模型上下文。
- **修法**：命中敏感键无论值类型都 str() 后掩码回写；数值型手机号纳入 `_mask_text`。

### M8. 流式阶段未给 bubble 加 `ans` 类，排版与手机宽表卡片化在流式中失效
- **位置**：`user-client/index.html:8303-8311, 15559-15563, 9070-9075`
- **证据**：`setAnswerContent(...,true)` 只写 `.ans-body.innerHTML`，不加 `ans` 类；`.ans .ans-table` 等 CSS 需祖先 `.ans`。
- **后果**：流式期间标题/表格/数字高亮/链接无样式，手机宽表横向溢出；完成帧加类后布局跳变。
- **修法**：onDelta 首次进入即 `bubble.classList.add('ans')`。

### M9. 代码围栏内的内容被 Markdown 预处理改写
- **位置**：`user-client/index.html:9143-9209`（`normalizeAnswerMarkdown`）
- **证据**：预处理在 `formatAnswer` 识别 ``` 之前对整个 raw 执行，不知道代码块边界。
- **后果**：`x = 1  # note` 被拆行；代码内 `| a | b |` 被插分隔行；用户复制的代码与原始输出不一致。
- **修法**：按 ``` 围栏切段，只在非代码段执行预处理；或对代码块用占位符保护。

---

## LOW

### L1. client.py 编排分支未透传 accessDenied（主审已复核）
- **位置**：`agent/aios_ai/tools/client.py:388-391`
- **证据**：两个编排分支的 `ToolOutcome` 未设 `accessDenied`（字段定义 :178）；denied 在编排层识别却在出口丢失。
- **后果**：当前无下游消费者（工具内 `del search_fn` 已挡联网兜底），属信号保真缺陷，影响未来审计。
- **修法**：透传 `accessDenied=data.get("mode")=="denied"`。

### L2. boolean 参数 schema 漂移
- **位置**：`mcp-hub/mcp_hub/scfy/server.py:786`；`catalog.json:1152-1154`
- **证据**：catalog 声明 `showUser` 为 boolean，`_param_annotation` 对非 integer 一律用 str 生成签名。
- **后果**：模型传 `true` 校验失败；catalog 与运行时 schema 不一致，probe 结论失真。
- **修法**：按 boolean/number/integer/string 完整映射类型；导出测试断言逐字段一致。

### L3. 流式断网丢正文 + `ansPlainText` 裸删符号
- **位置**：`user-client/index.html:8445-8447, 15713-15720`（catch）；`:8588-8592`（ansPlainText）
- **证据**：catch 无条件写「请求失败」不清空已有 text；`ansPlainText` 无差别删 `*_`~`。
- **后果**：断网后已显示回答被清空；列名 `2023~2024`→`20232024`、`A*B`→`AB`。
- **修法**：catch 里 `if(text)` 保留正文+追加中断提示；只剥成对标记不裸删单字符。

---

## 其它审查结论（未列入修复）

- **XSS**：未发现确凿注入面。`esc` 先转义、`ansInline` 全调用点在 esc 之后、链接协议过滤完备、
  data-label 与 SVG 文本均经 esc。唯一相关是「数字高亮撕裂 href」（见下），属功能缺陷非注入。
  （该条原审查列为 medium，因不涉及安全且不改码可解，降级并入 L3 一并与前端修复处理。）
- **intent_filter 工坊分支**：已复核无误伤——「工坊」同时进 shop/facility 只放宽保留范围；
  编排工具无 `mcp__` 前缀被当内置恒保留；裸「工坊」不命中 scfy 域保持全量，不构成错配。
- **delivery / 英文规则清洗 / pyproject 依赖钉住**：未发现新缺陷。
- **部署**：Dockerfile.server 的 12 行 pom COPY 与 12 个 module 逐一对应；H5 assets COPY 到位。
- **模型配置表单**：白名单限制与回滚快照回执未发现明显缺陷。
- **测试**：`_verify_model_workshop_issue.py` 密钥只进内存、不打印不落盘，安全；
  未发现「为转绿放宽断言」。工坊测试 mock 用 dict 绕过真实字符串清洗路径，已并入建议（见 fix 阶段）。

## Proposed Remediation（总体）

**Preferred**：按 `high → medium → low` 顺序，先修三处 high（H1 fail-open、H2 幂等、H3 compose 透传），
再修与本次新增编排直接相关的 M1/M2/M4，然后 M3/M7/M8/M9，最后 M5/M6 与 low。
每处修改配套回归测试，遵循铁律 7/12（不为转绿放宽断言、界面展示须回接口取）。

**Files likely to change**：
- Java：`ConnectorTenantAccessService.java`、`ToolInvocationService.java`、`QuotaService.java`、`RunService.java`、`ModelConfigService.java`、V59 后续迁移
- Python agent：`heritage_workshop_query.py`、`providers.py`、`answer_sanitize.py`、`client.py`、对应 tests
- mcp-hub：`server.py` 的 `_mask_pii`、`_param_annotation`
- 前端：`user-client/index.html`
- 部署：`deploy/docker-compose.yml`、`scripts/_check_compose_env_wiring.py`

**Tests to add/update**：
- H1：connector_def 平台行缺失时 RESTRICTED 连接器必须 deny
- H2：被拒/失败 key 不可回放；跨用户同 key 不返回他人数据
- H3：`_check_compose_env_wiring.py` 覆盖 agent Settings alias
- M1：limit=20 时清单仍有 limit 条；M2：无 scfy 工具时不注入编排工具；M3：L1 标注不被删
- M4：type1/2/3 三组都进 results；M7：数值型 phone 脱敏；M8/M9：前端截图回归

## Risks & Considerations

- **H1 fail-closed** 可能误锁历史配置缺失的连接器，需先盘点 `connector_def` 现状。
- **H2 幂等键加 user_id** 需迁移唯一键，注意存量重复数据。
- **H3 透传** 只改 compose，不改镜像，但需重启 agent 生效。
- **M3** 与提示词是双口径，必须同改，否则又漂移。
- **M6** 改事务边界涉及推送失败语义，需保持现有 health 兜底不回退。
- 本轮被用户取消的后台服务（hub/user-client/web-dev/boot/agent）**不在 assess 阶段重启**。

## Open Questions

- [NEEDS CLARIFICATION] H1 fail-closed 后，dev/test profile 是否沿用现有 `allow-all-tenants` 逃生开关（建议保留，仅生产 fail-closed）。
- [NEEDS CLARIFICATION] H2 幂等键加 user_id 是否要求存量数据清洗；若不需要，可只在回放前校验 userId，零迁移。
