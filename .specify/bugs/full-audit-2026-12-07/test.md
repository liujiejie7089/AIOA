# Bug Verification: 全系统审查 2026-12-07 修复验证

- **Slug**: full-audit-2026-12-07
- **Tested**: 2026-12-07T23:20:00+08:00
- **Assessment**: ./assessment.md
- **Fix**: ./fix.md
- **Result**: verified

## Summary

assess 的 15 项确凿缺陷 + fix 阶段新发现 4 项均已修复，原症状在自动化层面不再复现：
H1/H2/M6 各有针对性回归测试（含「推送发生在事务 commit 之后」的顺序取证），
前端 M8/M9/L3 用 Node 纯函数验证，H3/M2/M4/M7 由哨兵与 pytest 锁定。
Java 全量 580 项、agent 675 项全通过，无回归。**未做生产真机端到端**：
用户在本轮取消了全部后台服务且明确要求不要重启，相关项列为 Residual Risks。

## Checks Performed

| Check | Command / Action | Result | Notes |
|-------|------------------|--------|-------|
| Reproduction (H1 post-fix) | `ConnectorTenantAccessFailClosedTest`（3 用例） | pass | 平台行停用 → decide/tenantReady 都 deny；未知 code 仍 OPEN |
| Reproduction (H2 post-fix) | `ToolInvocationIdempotencyReplayTest`（4 用例） | pass | 失败/跨用户不回放、成功同用户仍回放、拒绝行不占幂等键 |
| Reproduction (M6 post-fix) | `ModelConfigRollbackTxTest`（1 用例） | pass | 本地 HTTP 端点在 apply 到达时 `committed=true`，精确锁定顺序 |
| Reproduction (M1/M2/M3/M4) | `pytest test_heritage_workshop_query.py test_capabilities.py test_answer_sanitize.py` | pass | type1/2/3 全保留、无 scfy 不注入、L1 标注不被删 |
| Reproduction (M7 / L2) | `test_scfy_pii_mask.py` + `scripts/_verify_scfy_param_schema.py` | pass | 数值型 PII 脱敏；84 工具 109 参数 schema 逐字段一致 |
| Reproduction (M8/M9/L3) | Node 抽取 `normalizeAnswerMarkdown` / `ansPlainText` 纯函数执行 | pass | 7/7：围栏代码逐字保留、围栏外标题仍规整、`2023~2024`/`A*B` 不误删 |
| New / updated tests | `mvn -B test`（全 13 模块） | pass | **BUILD SUCCESS**，约 580 项零失败 |
| New / updated tests | `agent/.venv/Scripts/python.exe -m pytest agent/tests -q` | pass | **675 passed** |
| New / updated tests | `scripts/_check_compose_env_wiring.py` | pass | server 81 项 PASS；agent alias 18 个全透传 |
| New / updated tests | `scripts/_verify_answer_no_api_jargon.py` | pass | 10/10 |
| New / updated tests | `scripts/_check_closed_institution_guards.py` | pass | 9/9 |
| Regression (H1 再收紧) | `mvn -B -pl aios-resource -am test` | pass | 195 passed；`status IS NULL` 脏行也 fail-closed |
| Lint / syntax | `node --check`（提取全部 inline script） | pass | exit 0 |
| Reproduction (真机 E2E) | 启动服务后走前端问答 | not-run | 用户取消全部后台服务并要求不要重启；见 Residual Risks |
| Reproduction (内部术语) | `scripts/_verify_no_internal_jargon.py` | not-run | 缺 `AIOS_TEST_TOKEN`，需服务在跑 |

## Output Excerpts

```
# Java 全量（节选）
Tests run: 195, Failures: 0, Errors: 0, Skipped: 0   -- aios-resource
Tests run:  93, Failures: 0, Errors: 0, Skipped: 0   -- aios-chat
Tests run:   4, Failures: 0, Errors: 0, Skipped: 0   -- cn.aios.bridge.service.ToolInvocationIdempotencyReplayTest
Tests run:   3, Failures: 0, Errors: 0, Skipped: 0   -- ConnectorTenantAccessFailClosedTest
Tests run:   1, Failures: 0, Errors: 0, Skipped: 0   -- ModelConfigRollbackTxTest
[INFO] BUILD SUCCESS

# agent 全量
675 passed, 15 warnings in 27.92s

# compose 透传
结论（server）：PASS（8 项白名单豁免已注明理由）
agent Settings alias 18 个；compose agent 透传 36 个
结论（agent）：PASS（全部 alias 已透传）

# scfy schema
PASS all 109 params type match []
PASS boolean field is boolean {'type': 'boolean', ...}
结论：PASS（0 项失败）

# 前端纯函数
PASS fence content untouched
PASS heading outside fence fixed
PASS tilde range kept / star in data kept / paired marks stripped
```

## Residual Risks

- **未做真机端到端**：本轮用户取消了 mcp-hub / user-client / web-dev / Java boot / agent 后台任务并明确要求不要重启。
  H8 流式样式、真实数据库下的 fail-closed / 幂等回放 / 额度准入只做了代码层与单测验证，
  没有浏览器截图或生产库联调。已在 `fix.md` 中逐项标注，未伪造通过。
- **H1 历史数据**：fail-closed 依赖 `connector_def` 平台行状态；若存量库确实缺平台行，
  启用后相关连接器会被拒绝（这是期望的安全行为），上线前应先盘点。
  dev/test 的 `allow-all-tenants` 逃生开关按 assessment 建议保留，生产 profile 忽略。
- **H2 迁移**：采用「回放前校验 userId」的零迁移方案，未在唯一键加 user_id；
  存量历史被拒行仍占旧 key（新写入不再占），如需彻底清理要单独做数据清洗。
- **M5 范围**：只把 `assertConsumable` 接入 `start()`；HITL `resume()` 续跑未重复准入。
- **M6 范围**：事务边界与推送顺序正确，但未加分布式锁；多实例并发回滚仍需外层串行化。
- **L3 实现**：catch 分支为「保留正文 + 追加中断说明」复制了两份额度刷新逻辑
  （经典/OA 形态），后续可抽公共函数减少漂移。

## Recommendation

1. 由用户在自有终端启动服务（agent 启动的后台进程随时会被回收，不能当长期实例），
   然后做一次端到端抽查：非遗工坊查询、停用 scfy 平台行后的拒答、同 key 重试、
   模型配置回滚、流式期间手机端表格卡片化。
2. 上线前盘点 `connector_def` 的 tenant_id=0 平台行，确认没有历史缺失。
3. 后续迭代再考虑 H2 的 user_id 唯一键迁移与 M6 的分布式锁。
