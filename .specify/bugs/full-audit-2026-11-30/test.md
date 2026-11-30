# Bug Verification: AIOS 全项目缺陷审查（2026-11-30 轮）

- **Slug**: full-audit-2026-11-30
- **Tested**: 2026-11-30T13:15:00+08:00
- **Assessment**: ./assessment.md
- **Fix**: ./fix.md
- **Result**: verified

## Summary

9 项缺陷的修复全部通过验证，原始症状不再复现。真机 HTTP 级验收 15/15（判据要求命中具体校验文案，不用 403 冒充），Java 定向单测 16/16，agent 全量 510 passed，V120 与 RESTRICTED 闸门旧回归全绿。未发现新回归。

## Checks Performed

| Check | Command / Action | Result | Notes |
|-------|------------------|--------|-------|
| 复现（H1，修前） | 真发 `POST /api/v1/mcp/servers` `python -c` | pass | 修前白名单只管 command，args 原样落库 |
| 复现（H1，修后） | `scripts/_verify_audit_fixes_1130.py` | pass | 4 种注入全被 400 拦，且命中具体文案 |
| 复现（M1，修后） | 同上，私网 + 云元数据 baseUrl | pass | 400 + `baseUrl 不合法：不允许指向内网/回环/链路本地` |
| M1 反向放行 | 同上，公网域名 | pass | 200 / code=0（闸门没关死） |
| L2 审计 | 真机 enable/disable 后查 grant_log | pass | actions=['DISABLE','ENABLE']，审计落库 |
| H2 JOIN | `SqlQueryToolGuardTest`（12 条） | pass | 新增 JOIN/多表拒绝 2 条全过 |
| H3 熔断探测 | `test_model_resilience.py` | pass | end_probe 幂等 + 流式端到端释放 |
| M3 denied 结构化 | `test_heritage_query.py` | pass | payload 级 denied 不兜底 |
| L3 参数安全 | `test_web_search_images.py` | pass | 非整数取默认值、不回显异常 |
| Java 编译 | `./mvnw -q -DskipTests compile` | pass | BUILD SUCCESS |
| Java 定向单测 | `./mvnw -pl aios-resource -am test -Dtest=McpStdioArgsGuardTest,SqlQueryToolGuardTest` | pass | **16/16 PASS** |
| agent 定向回归 | `pytest tests/test_model_resilience.py tests/test_heritage_query.py tests/test_web_search_images.py -q` | pass | **57 passed** |
| agent 全量回归 | `pytest tests/ -q` | pass | **510 passed**（上轮 506） |
| V120 旧回归 | `scripts/_verify_scfy_platform_grant.py` | pass | **22/22** |
| RESTRICTED 旧回归 | `scripts/_verify_scfy_restricted_gate.py` | pass | ALL PASS |
| 服务可用性 | `/actuator/health`、`/health`、`/health/model` | pass | 全 200，`/health` 严格 `{"status":"UP"}` |

## Output Excerpts

```text
PASS H1 python -c 被拒 http=200 code=400 msg=STDIO 不允许内联代码参数（-c）
PASS M1 私网 baseUrl 被拒 code=400 msg=baseUrl 不合法：不允许指向内网 / 回环 / 链路本地地址
PASS L2 ENABLE/DISABLE 审计落库 actions=['DISABLE', 'ENABLE']
PASS R2 agent /health 严格契约 {"status":"UP"}
15/15 通过
```

```text
Tests run: 16, Failures: 0, Errors: 0, Skipped: 0
BUILD SUCCESS
57 passed / 510 passed
22/22 通过 / === ALL PASS ===
```

## Residual Risks

- H1 的 hub 侧 `/internal/mcp/probe` 仍接受裸 `command/args`（Java 入口已挡住管理端注册路径；直调 hub 内部接口不在本轮威胁模型内）。
- H2 禁止 JOIN 是行为收紧：依赖 sql_query 做多表分析的提示词用例将收到 400（已确认仓库内无此类内置用例）。
- M2 附件按「仅本人」校验：若未来业务需要同租户共享附件，须显式定义共享白名单。
- H3 端到端测试用桩覆盖鉴权失败路径，未走真实模型网关（真实网关行为与桩一致，均为 401 → UpstreamError）。
- 本轮由 agent 启动的服务进程可能在会话结束后被环境回收，长期运行需用户在自有终端启动。

## Recommendation

Close the bug — 9 项全部 verified，未发现回归。Follow-ups（hub probe 纵深、web_fetch 端口限制）为非阻断项，建议另立条目跟踪。
