# Bug Verification: AIOS 全项目缺陷修复（2026-11-27 轮）

- **Slug**: full-audit-2026-11-27
- **Tested**: 2026-11-28T13:00:00+08:00
- **Assessment**: ./assessment.md
- **Fix**: ./fix.md
- **Result**: **verified**（本轮实际修复的 19 项全部通过；M8 的「统一拦截器」按 fix.md 的 Deviations 明确不在本轮范围，不作为失败项）

## Summary

后端 fat jar 已重建为含修复的新版本并重启（`:8080`），agent 也用新 Python 代码重启（`:8000`），hub `:8099` 不变。随后用三个真实账号（admin / fagai_li=STAFF tenant2 / viewer01=VIEWER）对 6 个高危修复点发起真实 HTTP 请求，**10/10 PASS**：越权写全部变 403，恶意命令变 400，合法读写未被误伤。加上 Java 单测 25 条、agent 全量 419 条，未发现回归。

## Verification Matrix

| 检查 | 判据（来自真实响应，非界面） | 结果 |
|---|---|---|
| H1 staff 改全局单价 | `PUT /admin/model-prices/1` → HTTP 403 / `code=403`，文案「仅平台管理员可修改词元单价」 | PASS（改前可改） |
| H1 staff 读单价 | `GET /admin/model-prices` → 403 | PASS |
| C3 staff 注册 MCP | `POST /mcp/servers` STDIO → 403「仅管理员可注册外部 MCP 服务器」 | PASS（改前可注册→hub RCE） |
| C3 admin 任意命令 | `POST /mcp/servers` `command=cmd` → `code=400`，文案含白名单 | PASS（insert 前就被拦，未落库） |
| H3 跨租户读审批 | `GET /workflow/orders/1127/timeline`（该单 tenant=56，staff tenant=2）→ 403「单据不存在或无权查看」 | PASS |
| C4 替他人订单模拟支付 | `POST /payments/notify/mock/ORD2026...582`（单属 tenant56/uid3240，staff uid8）→ 403「订单不存在或无权操作」 | PASS |
| M8 观众读单价 | viewer01 `GET /admin/model-prices` → 403 | PASS（写口已收紧） |
| 反向：管理员读单价 | admin `GET` → HTTP 200 / `code=0`，3 条单价 | PASS（闸门没关死） |
| 反向：普通业务 | staff `GET /packages` → 200 / `code=0`，3 个套餐 | PASS |
| H8 本地启动不回归 | `logs/server.log` 出现弱密钥 WARN，但没有 `Application run failed` | PASS |

## Checks Run

| 检查 | 命令 | 结果 |
|---|---|---|
| HTTP 级验收（本轮新增） | `agent/.venv/Scripts/python.exe scripts/_verify_audit_fixes.py` | **10/10 PASS** |
| Java 全模块编译 | `cd server && ./mvnw -q -DskipTests compile` | BUILD SUCCESS |
| SQL 工具守卫（C1/C2/M5） | `./mvnw -pl aios-resource -am test -Dtest=SqlQueryToolGuardTest -Dsurefire.failIfNoSpecifiedTests=false` | **Tests run: 10, Failures: 0, Errors: 0** |
| 出网 URL 守卫 + 密钥门控 | `./mvnw -pl aios-common test` | BUILD SUCCESS（含 `PublicUrlGuardTest` 5、`SecretStrengthValidatorTest` 10） |
| agent 全量回归 | `agent/.venv/Scripts/python.exe -m pytest tests/ -q` | **419 passed** |
| 沙箱端到端（C5/H9） | `run_script` 实跑：`pd.read_csv` / `np.fromfile` 被 AST 拦；合法 pandas 脚本 `ok=True`、0.8s；子进程无 `AIOS_TEST_FAKE_TOKEN` | PASS |
| fat jar 内容核对 | `unzip -p ... AdminModelPriceController.class \| grep -c "仅平台管理员可修改词元单价"` → 1；`SqlQueryToolService.class` 含「不允许 UNION」 | PASS（确认不是旧 jar） |
| 服务可用性 | `/actuator/health`、`/aios/h5/`、`/aios/web/` 全部 200；agent `:8000` 启动完成；hub `:8099` LISTENING | PASS |

## Not Run / Not Verifiable Here

- **C1/C2 的跨租户拖库没有走 HTTP 复现**：`sql_query` 是 agent 内部工具，没有面向用户的独立 REST 入口；由 10 条 Java 单测在方法层钉死（含「绝不能出现无括号旧形态」的反向断言）。这是**方法层的真实函数调用**，不是纯正则匹配。
- **H7 的失败 run 记账没有做端到端账单对账**：需要构造「上游给出 usage 后收尾失败」的场景（内容审核命中或 agent 抛错），会产生非预期账单行。代码路径已改并由 `billOnly` 单测覆盖口径，**真实扣费断言**列为下一轮专项。
- **H9 的 POSIX rlimit 在本机（Windows）不生效**：`preexec_fn` 仅 POSIX 可用，本地只能验到 env 剥离与 AST 拦截；需要在 Linux 容器里验 `RLIMIT_AS/CPU/FSIZE`。
- **H8 的「非 dev 直接拒绝启动」没有真起第二个 prod 实例**：单测覆盖了 `prod`/`staging`/`prd` 抛异常与空 profile 放行，真实启动会连数据库和飞way，不去动现有实例。
- **M8 统一拦截器**：按 fix.md Deviations 明确延后；本轮只验证危害写口逐个收紧的结果。

## Deviations / Residual Risk

- A1/A2 等返回的是 **HTTP 403**（业务异常直出），与坑 29/30 里「校验失败 200 + 信封 code=400」的情况不同 —— 两种形态脚本都判了，不依赖单一口径。
- H5 的端口仍未限制到 80/443（fix.md 已记为 follow-up），公网域名的非标准端口仍可访问；跨租户/私网部分已由 `PublicUrlGuard` 与 `web_search._assert_public_url` 双重拦住。
- 当前由 agent 启动的后端与 agent 进程**会在会话结束或长时间无操作后被环境回收**（此前实测 17 分钟~19 小时后静默消失、日志无异常）。要长期运行请在你自己的终端执行 `start-backend.bat` / `start-all.sh`。

## Follow-ups

- 在 Linux 容器里补 H9 的 rlimit 实测；补 H7 失败 run 的端到端账单断言。
- 按 fix.md 的计划做 M8 统一「观众只读」拦截器（需要先列全观众允许写的白名单，跑一轮完整 e2e）。
- 账单页加口径说明：自 2026-11-28 起失败对话也按实际用量计入（H7 带来的历史值断层）。
