# Bug Fix: 全系统审查 2026-12-07（15 项 + 修复中新发现 4 项）

- **Slug**: full-audit-2026-12-07
- **Fixed**: 2026-12-07T23:05:00+08:00
- **Assessment**: ./assessment.md
- **Status**: applied

## Summary

assess 确认的 15 项（3 high / 9 medium / 3 low）全部按建议方案修复，未放宽任何原有断言。
修复过程中新发现并一并处理 4 项：① compose 除评估里的 7 个旋钮外还漏了 5 个 agent 开关
（校验脚本扩展后才暴露）；② `SqlQueryToolTenantTest` 与 12-06 C1 安全修复的括号口径漂移
（断言改为**要求**括号，是收紧）；③ `ChatAttachmentRunTest` 反射调用未跟随
`resolveAttachments(List, AuthUser)` 签名变更；④ M9 首版围栏切段把代码段当正文处理，
由 Node 纯函数验证当场发现并修正。

修复遵循两条铁律：**不为转绿放宽断言**、**前后端口径单点收口**（fail-closed 同时改
`decide()` 与 `tenantReady()`；提示词与出口清洗同口径）。

## Changes

### HIGH

| ID | File | Change |
|----|------|--------|
| H1 | `server/aios-resource/.../ConnectorTenantAccessService.java` | 新增 `hasDisabledPlatformDef()` / `platformUnavailable()`；`decide()` 与 `tenantReady()` 对「已知连接器平台行被停用/非 ACTIVE」一律 fail-closed。完全未知 code 仍按 OPEN 兼容，不误锁新连接器。 |
| H2 | `server/aios-bridge/.../ToolInvocationService.java` | 回放判据收紧为 `errorCode==null && resultBody 非空 && userId 一致`；`logDenied()` 不再写 `idempotency_key`，避免被拒 key 永久毒化。 |
| H3 | `deploy/docker-compose.yml`、`scripts/_check_compose_env_wiring.py` | agent.environment 补齐 7+5 个旋钮（见下）；校验脚本从只查 server 扩到 agent Settings alias 18 个全量比对。 |

### MEDIUM

| ID | File | Change |
|----|------|--------|
| M1/M4 | `agent/aios_ai/tools/heritage_workshop_query.py` | 新增 `_upstream_groups()` 保留 type1/2/3 全部具名分组；结果按 `stat_results` / `list_results` 分桶，清单先按 `limit` 独占配额，统计明细用剩余额度。 |
| M2 | `agent/aios_ai/capabilities/providers.py` | 新增 `_tool_name()` 兼容 OpenAI function 形与简形 `{name:...}`；只有发现 `mcp__scfy__*` 才注入两个非遗编排工具。 |
| M3 | `agent/aios_ai/graph/answer_sanitize.py` | 从 `_INTERNAL_RULE_RE` 移除 L1–L4 证据等级清洗分支，与生成侧提示词「须标注 L1–L4」统一。 |
| M5 | `server/aios-org/.../QuotaService.java`、`OrgQuotaMapper.java`、`server/aios-chat/.../RunService.java` | `consume()` 改原子 `UPDATE used_tokens=used_tokens+?` 并检查影响行数，冻结也走条件更新；`RunService.start()` 正式接入 `assertConsumable()`，机构冻结/耗尽不再被绕过。 |
| M6 | `server/aios-admin/.../ModelConfigService.java` | 回滚改用 `TransactionTemplate` 编程式事务（避免同类自调用使 `@Transactional` 失效）；DB 事务**完整提交后**才 `push()` agent，失败只回 `synced=false`。 |
| M7 | `mcp-hub/mcp_hub/scfy/server.py` | `_mask_pii()` 对命中敏感字段名的 int/float 先 `str()` 再掩码回写，数值型 phone/postcode/id_card 不再漏脱敏。 |
| M8/M9 | `user-client/index.html` | 两处 onDelta 的 rAF 首次进入即 `bubble.classList.add('ans')`；`normalizeAnswerMarkdown()` 按 ``` 围栏切段，只处理围栏外正文，代码逐字保留。 |
| L1/L2/L3 | `agent/.../tools/client.py`、`mcp-hub/.../server.py`、`user-client/index.html` | 编排分支透传 `accessDenied`；参数 schema 按 boolean/number/integer/string 完整映射；流式 catch 保留已有正文并追加中断说明；`ansPlainText()` 只剥成对标记。 |

### 修复中新发现

- **H3 扩展**：原有 7 个（AGENT_STREAM / AGENT_PARALLEL_TOOLS / AGENT_MAX_CONCURRENCY /
  LOG_LEVEL / PG_DSN / HOST / PORT）之外，校验脚本又发现 5 个同类空转：
  `AIOS_WEB_SEARCH`、`AIOS_WEB_TIMEOUT`、`AIOS_SEARCH_ALLOW_CONSENSUS`、`AIOS_AGGREGATE`、
  `AIOS_MCP_TIMEOUT`，一并透传。现在 agent Settings alias 18 个全部透传。
- **既有测试漂移 1**：`SqlQueryToolTenantTest` 的 `WHERE tenant_id = 7` / `status='A' AND ...`
  断言与 12-06 C1「原 WHERE 体加括号防 OR 绕过」的实现不一致。改为要求
  `WHERE (tenant_id = 7)` / `(status='A') AND tenant_id = 9`，**更严格**。
- **既有测试漂移 2**：`ChatAttachmentRunTest` 用反射找 `resolveAttachments(List)`，
  实现已加 `AuthUser` 入参做跨租户/跨用户闸门。同步签名并给 SysFile 夹具补
  tenantId/userId，断言内容未放宽。
- **M9 首版缺陷**：带捕获组的 `split` 后数组形态是 `[围栏外, 围栏行, 代码, 围栏行, 围栏外…]`，
  首版按 `ci += 2` 误把索引 2 当正文处理。Node 纯函数验证发现 `x = 1  # note` 被拆行，
  改为 `ci += 4` 只处理索引 0/4/8…。

## Diff Highlights

**H1：区分「未知 code」与「已知连接器被停用」**

```java
private boolean hasDisabledPlatformDef(String code) {
    Long hits = defMapper.selectCount(new LambdaQueryWrapper<ConnectorDef>()
            .eq(ConnectorDef::getTenantId, 0L)
            .eq(ConnectorDef::getCode, code)
            .ne(ConnectorDef::getStatus, ConnectorDef.STATUS_ACTIVE));
    return hits != null && hits > 0;
}
// decide() / tenantReady() 的 !requiresTenantAccess 分支：
if (hasDisabledPlatformDef(code)) return platformUnavailable(code);
return Decision.ok(...);   // 完全未知才兼容 OPEN
```

**H2：只有真成功行可回放**

```java
boolean replayable = prev != null
        && prev.getErrorCode() == null
        && prev.getResultBody() != null && !prev.getResultBody().isBlank()
        && java.util.Objects.equals(prev.getUserId(), userId);
```

**M6：编程式事务 + commit 后推送**

```java
public Map<String, Object> rollback(Long snapshotId, Long operatorId) {
    int restored = rollbackTx.execute(status -> rollbackInTransaction(snapshotId, operatorId));
    boolean synced = push();   // 此刻事务已提交
    ...
}
// setter 注入 PlatformTransactionManager，不破坏 4 处直接 new 的单测构造器
```

**M9：围栏切段**

```javascript
var chunks = s.split(/^([ \t]*```[^\n]*)$/m);
for (var ci = 0; ci < chunks.length; ci += 4) {   // 0/4/8 = 围栏外；2/6 = 代码
  chunks[ci] = normalizeMarkdownChunk(chunks[ci]);
}
return chunks.join('');
```

## Tests Added or Updated

| 测试 | 覆盖 |
|------|------|
| `agent/tests/test_heritage_workshop_query.py` | type1/2/3 全保留；`limit=20` 时清单仍有 20 条 |
| `agent/tests/test_capabilities.py` | 只有 mail 工具时不注入；有 scfy 工具时两个都注入 |
| `agent/tests/test_answer_sanitize.py` | L1–L4 来源等级不被删 |
| `agent/tests/test_scfy_pii_mask.py`（新增） | 数值型手机号/邮编脱敏；普通业务字段不误伤 |
| `server/.../ConnectorTenantAccessFailClosedTest.java`（新增） | 平台行停用 → decide/tenantReady 都拒绝；未知 code 仍 OPEN |
| `server/.../ToolInvocationIdempotencyReplayTest.java`（新增） | 失败行/跨用户不回放；成功同用户仍回放；拒绝行不占幂等键 |
| `server/.../ModelConfigRollbackTxTest.java`（新增） | 本地 HTTP 端点在 apply 到达时读 commit 标志，精确锁定推送顺序 |
| `scripts/_verify_scfy_param_schema.py`（新增） | 5 种类型映射 + FastMCP 真实生成的 84 工具 109 参数逐字段一致 |
| `scripts/_check_compose_env_wiring.py` | 新增 agent Settings alias 全量比对 |
| `SqlQueryToolTenantTest.java` / `ChatAttachmentRunTest.java` | 既有反射/字符串断言同步到当前实现口径（收紧） |
| Node 纯函数临时校验 | 围栏内代码逐字保留、围栏外标题仍规整、`2023~2024`/`A*B` 不误删 |

## Local Verification

见同目录 `test.md`；结论以 verifier 实跑输出为准。
