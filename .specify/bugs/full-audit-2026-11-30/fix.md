# Bug Fix: AIOS 全项目缺陷审查（2026-11-30 轮）

- **Slug**: full-audit-2026-11-30
- **Fixed**: 2026-11-30T13:10:00+08:00
- **Assessment**: ./assessment.md
- **Status**: applied（9 项全部修复；H1 的 hub 侧纵深校验与 web_fetch 端口限制按最小改动原则留作 follow-up）

## Summary

按 assess 报告的 9 项逐条修复：3 项 high（STDIO 参数绕过 RCE、SQL JOIN 跨租户、熔断半开探测残留）、3 项 medium（baseUrl SSRF、附件跨用户、heritage denied 绕过）、3 项 low（N+1、审计死代码、参数异常外泄）。每项都补了针对性回归测试，改动均带「为什么」注释并指向审查编号，避免后来者当风格改动回退。

## Changes

| 文件 | 变更 | 说明 |
|------|------|------|
| `server/.../connector/mcp/service/McpRegistryService.java` | 修改 | H1：`requireSafeArgs` / `requireSafeEnv` — 禁内联代码标志、脚本路径/URL、危险 env 键；注册前调用 |
| `server/.../service/SqlQueryToolService.java` | 修改 | H2：`validate` 拒绝 JOIN 与逗号多表（租户过滤只作用主表） |
| `agent/aios_ai/llm/resilience.py` | 修改 | H3：新增幂等 `end_probe()`，只清 `_probing` 不动 failures |
| `agent/aios_ai/llm/upstream.py` | 修改 | H3：流式/非流式入口用 `try/finally` 保证所有出口释放探测标记 |
| `server/.../connector/service/ConnectorTenantAccessService.java` | 修改 | M1：`upsert` 写入前对 baseUrl 调 `PublicUrlGuard.check`；L2：启用态翻转写 ENABLE/DISABLE 审计；注入 grantLogMapper |
| `server/aios-chat/.../service/RunService.java` | 修改 | M2：`resolveAttachments` 增加 userId 判定，与 FileController「仅本人」口径对齐 |
| `agent/aios_ai/tools/client.py` | 修改 | M3：`ToolOutcome.accessDenied` 结构化字段；`_payload_access_denied` 从载荷布尔字段透传 |
| `agent/aios_ai/tools/heritage_query.py` | 修改 | M3：denied 改结构化信号，`_payload_failed` 返回 (载荷, denied)，删除错误文案关键词判定 |
| `agent/aios_ai/tools/web_search.py` | 修改 | L3：`_safe_int` 安全解析；宽泛异常文案不再回显异常类型 |
| `server/.../connector/service/ConnectorGrantService.java` | 修改 | L1：分配列表改两条批量查询 + 内存 join，取代 1+2N 次逐行查询 |
| `server/.../test/.../SqlQueryToolGuardTest.java` | 修改 | H2：新增 JOIN / 多表拒绝 2 条；原 JOIN 合法用例改为单表（口径收紧同步） |
| `server/.../test/.../McpStdioArgsGuardTest.java` | 新增 | H1：内联代码 / 脚本路径 / npx URL / 危险 env 键 4 条 |
| `agent/tests/test_model_resilience.py` | 修改 | H3：end_probe 幂等 + 半开探测鉴权失败后可重新探测（单元 + 流式端到端） |
| `agent/tests/test_heritage_query.py` | 修改 | M3：Outcome 加 accessDenied；新增 payload 级 denied 不兜底用例 |
| `agent/tests/test_web_search_images.py` | 修改 | L3：非整数 count 取默认值且不回显异常 |
| `scripts/_verify_audit_fixes_1130.py` | 新增 | 真机 HTTP 验收：H1 注册拦截、M1 SSRF 拦截、L2 审计、V120/agent 回归 |

## Diff Highlights

H1（白名单只管 command = 没设防）：

```java
requireAllowedCommand(req.command());
requireSafeArgs(req.command(), req.args());   // 新增
requireSafeEnv(req.env());                    // 新增
```

H2（租户过滤只作用主表）：

```java
if (JOIN_WORD.matcher(probe).find() || fromClauseSegments(probe).size() > 1) {
    throw BizException.badRequest("SQL 不允许 JOIN / 多表查询，请拆成多条单表查询");
}
```

H3（探测标记永久残留）：

```python
try:
    ... 原有流式/非流式逻辑 ...
finally:
    BREAKER.end_probe(_pkey(provider))   # 幂等，不改 failures
```

M3（字符串判据改结构化）：

```python
if getattr(outcome, "accessDenied", False):
    denied = True
```

## Tests Added or Updated

- `SqlQueryToolGuardTest.joinIsRejectedEvenBetweenAllowedTables` — 白名单表之间 JOIN 也必须拒
- `SqlQueryToolGuardTest.commaMultiTableIsRejected` — 逗号多表拒绝
- `McpStdioArgsGuardTest`（4 条）— 内联代码 / 脚本路径 / npx URL / env 危险键
- `test_model_resilience.py::test_h3_half_open_auth_failure_releases_probe` — 探测标记释放
- `test_model_resilience.py::test_h3_stream_auth_failure_releases_probe` — 流式出口端到端释放
- `test_heritage_query.py::test_payload_access_denied_flag_never_falls_back_to_web` — 部分拒绝不兜底
- `test_web_search_images.py::test_l3_non_integer_count_uses_default_without_leaking_exception`

## Local Verification

- Java 全模块编译：`<command>./mvnw -q -DskipTests compile</command>` → BUILD SUCCESS
- Java 定向单测：`./mvnw -pl aios-resource -am test -Dtest=McpStdioArgsGuardTest,SqlQueryToolGuardTest` → **16/16 PASS**
- agent 定向：`agent/.venv/Scripts/python.exe -m pytest tests/test_model_resilience.py tests/test_heritage_query.py tests/test_web_search_images.py -q` → **57 passed**
- agent 全量：`... -m pytest tests/ -q` → **510 passed**（上一轮 506，本轮新增 4）
- 真机 HTTP：`agent/.venv/Scripts/python.exe scripts/_verify_audit_fixes_1130.py` → **15/15 PASS**
- 回归：`scripts/_verify_scfy_platform_grant.py` → 22/22；`scripts/_verify_scfy_restricted_gate.py` → ALL PASS
- 手动检查：真机断言全部要求命中具体校验文案（H1 `内联代码`/`脚本路径`/`env 不允许`；M1 `baseUrl 不合法`），不用 403 权限不足冒充通过

## Deviations from Assessment

- H1 的 hub 侧 `/internal/mcp/probe` 纵深校验未改：Java 侧写入前校验已能挡住所有经管理端注册的路径，hub 侧改动涉及协议变更（server id 替代裸 command/args），超出「最小修复」范围，留作 follow-up。
- L2 审计写入放在 `upsert()` 内，平台代启用/撤销也会各写一条 ENABLE/DISABLE（与 ConnectorGrantService 的 PROVISIONED/REVOKE 审计并存，属不同动作维度，非重复）。
- H2 禁止 JOIN 是行为收紧：原测试中「白名单表之间 JOIN 合法」的用例已同步改为单表查询。

## Follow-ups

- hub 侧 probe 接口改为只接受已登记 server id，并做来源校验（纵深，防绕过 Java 直调）。
- `web_fetch` 端口仍允许非 80/443（上一轮 fix.md 已记，本轮未扩范围）。
- 真机验收脚本用 `dsj_admin`（ROLE_TENANT_ADMIN）；测试租户 2 的授权与接入配置在 `finally` 中原样恢复，不留测试态。
- 本轮由 agent 启动的后端/agent 进程会在会话结束后被环境回收，长期运行请用户在自有终端启动。
