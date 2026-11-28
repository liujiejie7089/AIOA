# Bug Fix: 全项目缺陷修复（critical 5 / high 9 / medium 8 / low 4）

- **Slug**: full-audit-2026-11-27
- **Fixed**: 2026-11-28T11:30:00+08:00
- **Assessment**: ./assessment.md
- **Status**: **partial** —— 代码与单测全部落地；**运行时（HTTP 级）验收未做**，因为需要重启后端进程（当前 8080 跑的是改动前的构建）。详见「Local Verification」与「Follow-ups」。

## Summary

按 assess 报告逐条修完 20 项里的 19 项（M8 见 Deviations）。主线是四类：**跨租户读**（C1/C2/H2/H3）、**越权写**（C3/C4/H1/H8）、**沙箱与外联**（C5/H4/H5/H9）、**口径与健壮性**（H6/H7/M1–M7/L1–L4）。所有改动都加了「为什么」注释并指向本次审查编号，避免后来者当成风格改动回退。

## Changes

| 文件 | 变更 | 说明 |
|------|------|------|
| `server/aios-resource/.../service/SqlQueryToolService.java` | 修改 | C1 原 WHERE 体整体加括号；C2 去引号判定 + FROM 逗号分段 + 拒 UNION；`Statement.setMaxRows/QueryTimeout` 真正生效；M5 SHOW/DESCRIBE 不注入 tenant 且收窄形态；M6 成功路径也写审计日志 |
| `server/aios-resource/.../connector/mcp/service/McpRegistryService.java` | 修改 | C3 注册前置 `isOrgAdmin`；STDIO command 白名单（禁路径）；STREAMABLE_HTTP url 解析 DNS 后判私网 |
| `server/aios-resource/.../controller/OrderController.java` | 修改 | C4 模拟支付：演示开关 + 必须登录 + 必须订单所有人；未通过时统一 403「订单不存在或无权操作」 |
| `server/aios-boot/src/main/resources/application.yml` | 修改 | 新增 `aios.payment.mock-enabled`（默认 false） |
| `server/aios-boot/.../runner/StartupCheckRunner.java` | 修改 | 非开发 profile 打开 mock 支付直接拒绝启动 |
| `server/aios-resource/.../controller/AdminModelPriceController.java` | 修改 | H1 读 = 机构管理员、写 = 平台管理员（单价是全局表，跨租户生效） |
| `server/aios-chat/.../service/RunService.java` | 修改 | H2 附件按租户校验（跨租户按「不存在」处理）；H7 抽出 `billOnly`，失败/内容拦截也记账 |
| `server/aios-org/.../controller/WorkflowController.java` | 修改 | H3 时间线带 actor 走越权校验 |
| `server/aios-org/.../service/ApprovalFlowService.java` | 修改 | H3 新增 `timeline(orderId, actor)`，租户不符一律 403 |
| `server/aios-org/.../mapper/OrgStatMapper.java` | 修改 | 新增 `selectOrderOwner`（只取 tenant_id / user_id） |
| `server/aios-resource/.../service/notify/NotificationChannelConfigService.java` | 修改 | H4 配置期校验公网地址 |
| `server/aios-resource/.../service/notify/HttpGatewayChannel.java` | 修改 | H4 发送前再校验；上游响应体不再回显（只回状态码 + DEBUG 日志） |
| `server/aios-common/.../security/PublicUrlGuard.java` | 新增 | 统一出网判定：解析 DNS 后判回环/私网/链路本地 |
| `server/aios-common/.../security/SecretStrengthValidator.java` | 修改 | H8 门控从「只在 prod 拒」改成「默认拒、只有 dev/local/test/default 放行」 |
| `agent/aios_ai/tools/sandbox.py` | 修改 | C5 封 pandas/numpy 读写盘入口族；子进程环境变量按特征剥密钥；H9 POSIX rlimit（内存/CPU/写盘）；L3 错误摘要去路径 |
| `agent/aios_ai/tools/web_search.py` | 修改 | H5 `_assert_public_url` 改为 getaddrinfo 解析后逐地址判定 |
| `agent/aios_ai/tools/client.py` | 修改 | H6 `get_tools`/`ainvoke` 加 `wait_for`；M3 缓存键改 sha256 前 16 位 + FIFO 上限 256 |
| `agent/aios_ai/prompt/builder.py` | 修改 | M1 history 只收 user/assistant，system 丢弃并 WARN |
| `agent/aios_ai/graph/nodes.py` | 修改 | M2 新增 `_clamp_float`（temperature 0–2、topK 1–50、threshold 0–1）；M4 `c['ok']` → `c.get('ok')` |
| `server/aios-resource/src/test/.../SqlQueryToolGuardTest.java` | 新增 | 10 条：C1 括号/无 WHERE/自带 tenant、C2 反引号/逗号/UNION/子查询、M5 元数据语句 |
| `server/aios-common/src/test/.../PublicUrlGuardTest.java` | 新增 | 5 条：scheme、字面私网、localhost、nip.io、公网/不可解析 |
| `server/aios-common/src/test/.../SecretStrengthValidatorTest.java` | 修改 | 原「prod 才拒」断言改为新口径；新增 staging/prd 拒绝 + 空 profile 视为开发 |

## Diff Highlights

C1（最要紧的一条，一行括号之差决定租户隔离死活）：

```java
// 旧：where 1=1 or 1=1  →  "1=1 or 1=1 AND tenant_id = 7"  ⇒ OR 恒真，全表返回
// 新：
return sql.substring(0, whereIdx) + " (" + whereBody + ") AND " + tenantCond + " " + rest;
```

C2（反引号把白名单正则骗过去）：

```java
String probe = s.replace("`", "").replace("\"", "").toLowerCase(Locale.ROOT);  // 判定副本先去引号
// ...
Matcher m = TABLE_REF.matcher(probe);  // (?<![a-z0-9_])(?:from|join)\s+([a-z_]\w*)
```

C4（把「登录即可免费充值」关掉）：

```java
if (!mockAllowed()) throw BizException.forbidden("模拟支付通道已关闭（仅开发环境可用）…");
AuthUser user = AuthUserContext.require();
PaymentOrder order = orderService.findOrder(orderNo);
if (order == null || !order.getUserId().equals(user.getUserId())) throw BizException.forbidden("订单不存在或无权操作");
```

C5（沙箱 → 密钥那条链，两个断点各断一次）：

```python
# ① 拦入口名（read_csv 等）
BLOCKED_NAMES |= {"read_csv", …, "fromfile", "load", "to_csv", …}
# ② 子进程不再继承环境变量
env=_minimal_env()   # 按 SECRET/TOKEN/PASSWORD/KEY/AIOS_/SPRING_/MYSQL… 特征剔除
```

H8（默认拒绝，而不是「只拦 prod」）：

```java
if (!isDevProfile(activeProfiles)) {
    throw new IllegalStateException("当前 profile 下拒绝以弱密钥/占位密钥启动（只有 dev/local/test 允许）…");
}
```

## Tests Added or Updated

- `server/aios-resource/src/test/java/cn/aios/resource/service/SqlQueryToolGuardTest.java`（10）—— 钉死 C1 的括号形态（含「绝不能出现无括号旧形态」的反向断言）、C2 三种绕过、M5 元数据语句
- `server/aios-common/src/test/java/cn/aios/common/security/PublicUrlGuardTest.java`（5）—— 钉死 H4/H5 的判定口径，含 `127.0.0.1.nip.io` 与「解析不出不算违规」
- `server/aios-common/src/test/java/cn/aios/common/security/SecretStrengthValidatorTest.java`（10，含新增 2）—— 钉死 H8 新门控

## Local Verification

- `cd server && ./mvnw -q -DskipTests compile` → **BUILD SUCCESS**（全模块）
- `./mvnw -pl aios-common test` → **BUILD SUCCESS**（含 `PublicUrlGuardTest` 5、`SecretStrengthValidatorTest` 10、`UrlHostGuardTest` 既有）
- `./mvnw -pl aios-resource -am test -Dtest=SqlQueryToolGuardTest` → **Tests run: 10, Failures: 0, Errors: 0**
- `agent/.venv/Scripts/python.exe -m pytest tests/ -q` → **419 passed**（全量，无回归）
- 沙箱实测（`run_script` 端到端）：
  - `pandas.read_csv("/proc/self/environ")` → `ok=False, error=禁止调用函数：read_csv`
  - `numpy.fromfile(...)` → 同样被拦
  - 正常脚本（`pd.DataFrame(DATA["t"])`）→ `ok=True, data={'n': 2}`，**耗时 0.8s**
  - `os.environ['AIOS_TEST_FAKE_TOKEN']` 在子进程环境里**不存在**；`SYSTEMROOT` 保留
- 关键调参记录：第一版 `_minimal_env` 用「白名单 7 个键」，把 Windows 结构性变量也剥了，`import pandas` 从 0.8s 涨到 **4.5s**，直接撞 5s 超时把正常脚本误判成跑飞。改成特征黑名单后恢复 0.8s。**这条必须留痕**，否则后来者会「为了安全」把白名单改回去。
- **未做**：HTTP 级验收。当前 8080 上是改动前的构建（`/actuator/health` 200），重启进程会打断你正在跑的实例，按纪律没动它。

## Deviations from Assessment

1. **C4 的性质需要更正**：assess 写的是「端点上没有 `AuthUserContext.require()`」，实际 `SecurityConfig` 里 `/api/**` 统一 `authenticated()`，所以**未登录调用是 401**。真正的洞是「任何登录用户可对自己的待付订单调一次，免费到账」+「可对别人的订单调（钱记到别人账上）」。定级不变（资金），措辞已改。
2. **M8 没有按「统一拦截器」实现**：那需要一份完整的「观众允许写」白名单（建会话、发消息、标记已读、反馈…），漏一项就把观众「能提问」废掉，风险高于收益。改为**把真正有危害的写口逐个收紧**：`/admin/model-prices`（H1，已改平台管理员）、`/mcp/servers`（C3，已改机构管理员）、`/notifications/channels/**`（原本就 `requireTenantAdmin`）。统一拦截器列为 follow-up。
3. **H9 在 Windows 上无效**：`preexec_fn` 只有 POSIX 有，Windows 侧仍只靠 `timeout`（注释里已写明）。生产跑 Linux 容器，按 posix 路径生效。
4. **H5 未限制端口**：只加了「解析后判私网」，`http://公网域名:6379` 这类仍在允许范围。限制到 80/443 会误伤非标准端口的真实站点，列为 follow-up 而不是硬编码。

## Follow-ups

- **必须做**：重启后端（改的是 `aios-chat/resource/org/common/boot`，`aios-boot` 的 fat jar 需要重建）后跑一遍 HTTP 级验收：
  1. `PUT /api/v1/admin/model-prices/{id}` 用普通员工 token → **403**（改前 200）
  2. `POST /api/v1/payments/notify/mock/{别人的订单号}` → **403**（改前 200 + 到账）
  3. `GET /api/v1/workflow/orders/{他租户 orderId}/timeline` → **403**（改前 200 + 全量审批意见）
  4. `POST /api/v1/mcp/servers`（STDIO + `cmd`）用普通员工 token → **403**；管理员 + `command="cmd"` → **400**（命令不在白名单）
  5. 知识库上传、请假提交、数字员工创建：观众 403（回归上一轮成果）
- **口径衔接**：H7 之后 `quota.used` 会比历史值「多出一截」（失败 run 也开始记账）。账单页建议加一行说明「自 2026-11-28 起，失败的对话也按实际用量计入」，否则对账必被质疑。
- **H7 的估算分支未实现**：上游完全不回 `usage` 时仍记 0（`billOnly` 里 `prompt<=0 && completion<=0` 直接 return）。要真做「估算记账」得按已收内容估 token，涉及口径定义，等你拍。
- 观众只读统一拦截器（M8）、web_fetch 端口白名单（H5）、`ProductUrlGuard` 抽到 agent 侧复用 —— 三项都是「做完需要一轮完整 e2e」的活，单独排。
