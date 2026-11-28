# Bug Assessment: AIOS 全项目缺陷审查（2026-11-27 轮）

- **Slug**: full-audit-2026-11-27（自动生成；`full-audit-2026-11-17` 已存在，不覆盖）
- **Created**: 2026-11-27T23:40:00+08:00
- **Source**: 用户请求「启用 spec-kit 的 Bug fixing 流程对当前项目进行一次全面审查，重点排查潜在 bug、异常处理、边界条件、安全与性能风险，并按严重程度列出问题、相关文件与位置、影响说明和修复建议」
- **Verdict**: valid（多项确凿缺陷，最高项可致跨租户拖库 / 免付自充 / 沙箱读密钥）
- **Severity**: critical
- **Method**: 两路并行只读扫描（Java 后端 / Python agent）+ 主审逐条回源复核。下表 20 条中 **16 条由主审亲自 Read 源码确认**（标 `已复核`），4 条为子代理扫描结论尚未逐行复核（标 `待复核`，不参与定级）。全程未改任何源码，符合 assess 阶段「只读」纪律。
- **Status**: **仅评估，未修复**。等你确认后进 `/speckit.bug.fix slug=full-audit-2026-11-27`。

## Report（审查范围与取证口径）

覆盖 `server/`（aios-boot / aios-chat / aios-resource / aios-org / aios-admin / aios-security / aios-common）、`agent/`（`aios_ai` 与 `app`）、`user-client/index.html`、`deploy/`、`application.yml`。

取证方式：先按危险模式 Grep 定位（`injectTenant` / `selectById` / `startsWith("http` / `subprocess` / `get_tools` / `usage`），**再逐条 Read 上下文判定**，不以模式命中直接定级 —— 上一轮（`full-audit-2026-11-17`）有 1 条正是这样误报的。

与上一轮的关系：上一轮修的 18 项（沙箱 `getattr` 绕过、SQL「含 tenant_id 就放行」、文件越权下载、存储型 XSS、SSRF 探测元数据等）**仍然有效**，本轮是新增视角的复审，命中的是上一轮没覆盖到的攻击面（MCP 注册链路、支付回调、单价接口、附件归属、审批时间线、失败 run 计费）。

---

## 严重程度汇总

| 级别 | 数量 | 主题 |
|---|---|---|
| critical | 5 | SQL 租户隔离 `OR` 绕过、SQL 白名单绕过+无行数上限、MCP 注册→RCE、mock 支付免付自充、沙箱读任意文件+子进程继承全部环境变量 |
| high | 9 | 单价接口无鉴权、附件跨租户读、审批时间线跨租户读、通知网关全读型 SSRF、web_fetch 域名绕过、MCP 调用无超时、失败 run 不计费、默认 profile 公开 JWT 密钥、沙箱无资源限制 |
| medium | 8 | history 可注入 system、参数无界、MCP 工具缓存无界、clarify 收尾 KeyError、SHOW/DESCRIBE 被拼坏、SQL 无超时无审计、改价无审计、观众写闸覆盖不全 |
| low | 4 | 注释与实现不符、检索结果无截断、沙箱错误外泄路径、H5 双脚本块符号不共享 |

---

## CRITICAL

### C1. SQL 工具租户隔离可被 `OR` 绕过（跨租户拖库）

- **文件位置**：`server/aios-resource/src/main/java/cn/aios/resource/service/SqlQueryToolService.java:125-141`（`injectTenant`）
- **已复核**：是（主审 Read 全函数）
- **症状**：`injectTenant` 把 `tenant_id = <tid>` 用 `AND` 直接拼到 `WHERE` 尾部，**没有给原 `WHERE` 体加括号**。SQL 中 `AND` 优先级高于 `OR`。
- **证据**：
  ```java
  String whereBody = tail.substring(0, endIdx).trim();
  return sql.substring(0, whereIdx) + " " + whereBody + " AND " + tenantCond + " " + rest;
  ```
  模型给 `select * from biz_customer where 1=1 or 1=1`，实际执行变成
  `... WHERE 1=1 or 1=1 AND tenant_id = 7`
  → 按优先级等价于 `1=1 OR (1=1 AND tenant_id=7)` → **全表返回，租户隔离完全失效**。
- **影响**：任何租户内的用户，只要能让模型生成（或自己直接触发）`sql_query` 工具调用，即可读到 `biz_customer` / `biz_contract` / `biz_payment` 等白名单表的**全部租户数据**。这是本平台数据隔离的根防线，属最高危。
- **修复建议**：`" AND (" + tenantCond + ")"` 并把原 `whereBody` 整体括起来：`" WHERE (" + whereBody + ") AND " + tenantCond`。无 `WHERE` 分支同样改成 `... WHERE (tenantCond)`。补回归用例：`where 1=1 or 1=1`、`where a=1 or a=2`、`where tenant_id>0` 三条都必须只返回本租户行。

### C2. SQL 表白名单可绕过；`MAX_ROWS` 是死代码（无行数上限）

- **文件位置**：同上文件 `:39-42`（`ALLOWED_TABLES`）、`:107-117`（`tablesAllowed`）、`:36`（`MAX_ROWS = 200`，全文件仅此一处引用）
- **已复核**：是
- **症状**：
  1. 白名单靠正则 `(?i)(?:from|join)\s+([a-z_][a-z0-9_]*)` 抠表名。反引号表名 ``` from `sys_user` ``` 的首字符是 `` ` ``，**正则匹配不上 ⇒ 该表根本不被检查**，直接放行。
  2. `from biz_kpi, sys_user` 这种逗号多表只匹配到第一个表名。
  3. `MAX_ROWS` 声明后从未使用 ⇒ `LIMIT` 完全由模型决定，`select * from biz_customer` 可返回整表进 prompt。
- **影响**：① 绕过白名单读 `sys_user`（含手机号/口令哈希）、`sys_tenant` 等系统表；② 大结果集导致 OOM / token 爆炸（对上表格 #1「连接器查询太慢」也是加重项）。
- **修复建议**：白名单改为**先规范化再校验**（剥离反引号、逗号拆表、递归检查子查询里的 `from`），或直接反向校验：从 `information_schema` 取该 DB 全部表名，逐个断言 `lowerSql` 里不出现非白名单表名；并在 `queryForList` 前强制 `LIMIT`（`jdbcTemplate.setMaxRows(MAX_ROWS)` 最稳，不依赖 SQL 文本改写）。

### C3. MCP 外部服务器注册无角色闸 + 任意 STDIO `command` ⇒ 网关侧 RCE

- **文件位置**：`server/aios-resource/src/main/java/cn/aios/resource/connector/mcp/controller/McpServerController.java:58-67`；`.../service/McpRegistryService.java:198-249`（`registerExternal`）
- **已复核**：是（控制器只做 `AuthUserContext.require()`；`registerExternal` 无任何角色判定；`probe` 把 `command`/`args`/`env` 原样 POST 给 hub `/internal/mcp/probe`）
- **症状**：任意登录用户（含**普通观众**）可 `POST /api/v1/mcp/servers` 注册 `transport=STDIO`、`command` 任填的服务器；紧接着 `POST /{code}/probe` 就让 hub 进程把这条命令**当子进程拉起来**。`STREAMABLE_HTTP` 分支的 `url` 同样只校验 `http(s)://` 前缀 ⇒ SSRF。
- **影响**：从「一个普通账号」直达「在网关主机上执行任意命令」（`command: "cmd"`, `args: ["/c", "type", "C:\\..."]` 或 `/bin/sh`）。同时 `env` 是加密落库后原样下发，攻击者可借它做横向。RCE 面比 SQL 注入更大。
- **修复建议**：三重闸 ① `registerExternal` 前置 `PermissionCatalog.requireAdmin(user)`（MCP 注册属平台级配置）；② `command` 走**白名单可执行**（`npx` / `uvx` / 内置桥），非白名单直接 400；③ `url` 复用 `web_fetch` 的公网判定（解析 DNS 后判私网）；④ hub 侧 `/internal/mcp/probe` 增加「仅允许来自 Java 服务、且同一租户 + 管理员」的校验，或改为只接受已登记 server id 而非裸命令。

### C4. mock 支付回调无鉴权 + 验签恒真 ⇒ 免付自充词元

- **文件位置**：`server/aios-resource/src/main/java/cn/aios/resource/controller/OrderController.java:60-67`；`.../service/payment/MockPaymentChannel.java:31-34`；`.../service/OrderService.java:94-124`
- **已复核**：是
- **症状**：`POST /api/v1/payments/notify/mock/{orderNo}` **没有 `AuthUserContext.require()`**（支付回调通常放在公开路径），不校验调用者是不是订单所有人，且 `MockPaymentChannel.verifyNotify` 直接 `return true`。
- **影响**：任意人（含未登录）对任意 `PENDING` 订单调一次，`handleNotify` 就走 `billingService.addFreeTokens(...)` 把词元**免费到账**。等价于「面额自定、付款金额为零」的无限充值。这直接破坏上表格 #6 的消耗/收入口径。
- **修复建议**：① 加开关 `aios.payment.mock-enabled`，**默认 false**，仅 dev/test profile 为 true，prod 启动时若为 true 直接 fail-closed（复用 `StartupCheckRunner` 已有的 prod 拒绝启动模式）；② 该端点强制 `AuthUserContext.require()` + `order.getUserId().equals(user.getUserId())`；③ 注释里「验签防重放」与实际不符，一并改掉（见 L1）。

### C5. Python 沙箱可用 `pandas.read_csv` 读任意文件；子进程继承全部环境变量

- **文件位置**：`agent/aios_ai/tools/sandbox.py:25-46`（`ALLOWED_IMPORTS` / `BLOCKED_NAMES`）、`:171-188`（`subprocess.run`）
- **已复核**：是
- **症状**：
  1. `BLOCKED_NAMES` 只拦了 `open` / `read_pickle` / `to_pickle`，**没拦 `read_csv` / `read_table` / `read_json` / `read_excel` / `numpy.fromfile` / `numpy.load`**。`pandas` 与 `numpy` 又在 `ALLOWED_IMPORTS` 里 —— 一行 `df = pandas.read_csv("/proc/self/environ")` 就能把进程环境变量读成表格返回。
  2. `subprocess.run([sys.executable, "-c", wrapper], input=..., encoding="utf-8")` **没有传 `env=`** ⇒ 子进程继承父进程全部环境变量（`AIOS_JWT_SECRET`、`AIOS_SERVICE_JWT_SECRET`、DB 口令、上游 LLM key 都在其中）。
  3. 沙箱 docstring 第 7 行承诺「超时 + 内存限制」，实际只有 `timeout`，**没有任何 `RLIMIT`**（见 H9）。
- **影响**：模型/用户构造的数据脚本 → 读 `/proc/self/environ` → 拿到 JWT 签名密钥 → 伪造任意租户管理员 token。这是一条「沙箱 → 平台全权限」的完整链路，且不依赖任何反射原语，上一轮加固（`getattr` / dunder）挡不住它。
- **修复建议**：① `BLOCKED_NAMES` 补全 pandas/numpy 的读盘入口（`read_csv`、`read_table`、`read_json`、`read_excel`、`read_parquet`、`read_feather`、`read_hdf`、`read_sql`、`fromfile`、`load`、`memmap`、`loadtxt`、`genfromtxt`），或更彻底：**不给 `pandas`/`numpy` 的模块级属性访问权**，只把 `DataFrame`/`Series` 类以受限包装注入；② `subprocess.run(..., env={最小集})` —— 只给 `PATH`、`PYTHONIOENCODING`、`LANG`，其余一律剥掉；③ 子进程加 `preexec_fn` 设 `RLIMIT_AS` / `RLIMIT_CPU`（见 H9）。

---

## HIGH

### H1. 模型单价接口零鉴权，任意登录用户（含观众）可改全局单价

- **文件位置**：`server/aios-resource/src/main/java/cn/aios/resource/controller/AdminModelPriceController.java:29-44`
- **已复核**：是（整个类没有 `AuthUserContext.require()`，也没有 `PermissionCatalog` 调用；`/api/v1/admin/**` 前缀无全局拦截器 —— 全仓 Grep `addPathPatterns` 只命中静态资源配置）
- **影响**：任何账号 `PUT /api/v1/admin/model-prices/{id}` 把单价改成 0.000001，全平台计费立刻失真（`ModelPriceService.amount()` 直接用该单价算金额）。属资金/账务篡改。
- **修复建议**：类级前置 `PermissionCatalog.requireAdmin(user)`（`ORG_ADMINS` 三档），并对改价写 `activity_log`（谁、何时、旧值→新值），否则事后无法对账。

### H2. 附件按 `fileId` 裸查，跨租户读文件正文

- **文件位置**：`server/aios-chat/src/main/java/cn/aios/chat/service/RunService.java:1017-1045`（`resolveAttachments`）
- **已复核**：是（`fileMapper.selectById(id)` 之后直接 `root.resolve(rec.getStoredName())` 读盘，无 `tenantId` 比较、无 `userId` 比较）
- **影响**：`fileId` 是自增长整型，遍历即可读到**其它租户**上传的合同/名单正文，且这些正文会被塞进 prompt 并可能被模型复述出来。数据泄露 + 不可追溯。
- **修复建议**：`selectById` 后加 `if (!Objects.equals(rec.getTenantId(), user.getTenantId())) throw BizException.forbidden(...)`；更稳妥是改成 `selectByIdAndTenant(id, tenantId)`，从 mapper 层杜绝裸查。

### H3. 审批时间线无归属校验，跨租户读审批意见

- **文件位置**：`server/aios-org/src/main/java/cn/aios/org/controller/WorkflowController.java:129-133`
- **已复核**：是（只 `guard.requireApprover()`，`orderId` 直接透给 `flowService.timeline(orderId)`，未校验该单是否属于本租户/本人可见）
- **影响**：任一审批人可顺序遍历 `orderId` 读全部租户的审批流（含请假事由、报销明细、审批意见等个人敏感信息）。
- **修复建议**：入口先按 `orderId + tenantId` 取单（失败即 404，不要 403，避免探测存在性），再判「我是否发起人 / 当前或历史审批人 / 抄送人」。

### H4. 通知 HTTP 网关：全读型 SSRF + 上游响应原样回显

- **文件位置**：`server/aios-resource/src/main/java/cn/aios/resource/service/notify/NotificationChannelConfigService.java:189`（只判 `startsWith("http://")`）；`.../service/notify/HttpGatewayChannel.java:88-102`（`URI.create(url)` 后直接发请求，并把 `resp.body()` 作为 `preview` 返回）
- **已复核**：是
- **影响**：管理员（或拿到 H1 那类越权能力的人）可把通知地址填成 `https://public-host:6379`、内网管理口、云元数据；响应体会被完整读回并可能出现在接口返回/`last_error` 里 ⇒ 内网探测 + 凭据外带。
- **修复建议**：① 复用统一的公网 URL 判定（解析 DNS，拦私网/回环/链路本地/元数据/非 80·443 端口）；② 响应体只读前 N 字节（如 512B）并**只记录状态码**，不回显正文；③ 关闭跟随重定向（或每跳重新校验）。

### H5. `web_fetch` 只做字面量 IP 判定，域名/DNS/重定向/端口全线可绕

- **文件位置**：`agent/aios_ai/tools/web_search.py:136-161`（`_assert_public_url` + `_get`）
- **已复核**：是
- **症状**：
  1. `ipaddress.ip_address(host)` 抛 `ValueError` 时**直接 `return`（放行）**，注释明说「只做字面量判定，避免把 DNS 解析变成新的攻击面」—— 但 `127.0.0.1.nip.io` / `10.0.0.1.sslip.io` 这类域名在 DNS 层就解析到内网，字面量判定必然放行。
  2. 端口不限（`http://public-host:11211` 走 memcached）。
  3. `_get` 默认 `follow_redirects=True`，公网 URL 302 到 `http://169.254.169.254/...` 不会被复查。
- **影响**：SSRF 到内网/云元数据、内网端口扫描；`agent` 主机通常是权限较高的一台（持 DB 口令与模型 key）。
- **修复建议**：① 先 `socket.getaddrinfo` 解析出全部 IP，逐个判私网（**解析后判**才是有效防线）；② 只允许 80/443；③ 关闭自动重定向，手工跟 3 跳且每跳复查；④ 最佳做法是出网统一走受控代理（白名单域名），不做应用层判定。

### H6. MCP 清单拉取与工具调用无超时，单点挂起拖死整轮

- **文件位置**：`agent/aios_ai/tools/client.py:203`（`await mcp_client.get_tools()`）、`:252`（`await tool_obj.ainvoke(args)`）
- **已复核**：是（全仓 `asyncio.wait_for` 只在 `aggregate/plan.py:266` 用到，这两处没有）
- **影响**：某个 MCP 连接器「TCP 通但不响应」时，`get_tools` 与 `ainvoke` 会一直挂着；`gather` 里虽 `return_exceptions=True`，但 gather 本身不设上限 ⇒ 整轮 run 卡死到外层看门狗才收，用户看到「一直转圈」。对齐上表格 #1 的「慢」也有关。
- **修复建议**：两处都套 `asyncio.wait_for(..., timeout=settings.mcp_timeout)`（清单 8s、调用 30s），超时收敛成 `ToolOutcome(ok=False, error="MCP 超时")` —— 失败要说出口，不能静默。

### H7. 失败/中断的 run 消耗真实 token 但**不计费**，消耗统计失真

- **文件位置**：`server/aios-chat/src/main/java/cn/aios/chat/service/RunService.java:2114-2125`（注释：「不落 assistant 消息、不发 `run.completed`、**不计费**」）；`agent/aios_ai/graph/nodes.py:1408`（`usage` 只挂在 `run.completed` 上）
- **已复核**：是
- **影响**：上游 token 已经花掉（模型跑完才在收尾阶段失败），账本却记 0。`quota.used` 系统性偏低 ⇒ 平台实亏、且用户看到的「已用」比自己真实用量少。直接对撞上表格 #6「明确消耗统计口径」的诉求 —— 口径不只是「怎么算」，还包括「算没算全」。
- **修复建议**：`run.failed` 帧也带 `usage`，Java 侧在失败分支里照常 `billingService.record(...)`（只落账、不落 assistant 消息）；对「上游没回 usage」的情况按已收内容估算并标 `estimated=1`，账单 UI 加注「估算」。

### H8. 默认 profile 下 JWT / 服务令牌是**公开占位串**，仅 prod 会拒绝启动

- **文件位置**：`server/aios-boot/src/main/resources/application.yml:74-79`；`server/aios-boot/src/main/java/cn/aios/boot/runner/StartupCheckRunner.java:26,53,80`
- **已复核**：是
- **症状**：`secret: ${AIOS_JWT_SECRET:aios-dev-jwt-secret-please-change-in-production}`，而弱密钥 fail-closed **只在显式 `prod` profile 生效**。仓库里的 `start-all.sh` / `start-backend.bat` 都不设 profile。
- **影响**：任何按默认脚本部署到公网的实例，`aios-dev-jwt-secret-please-change-in-production` 是源码里公开的字符串 ⇒ 可直接签发任意 `tenantId + ROLE_ADMIN` 的 token，一条命令拿全平台。这比 C1 更省事。
- **修复建议**：把 fail-closed 从「prod 才拒绝」改成「**除 `dev` 外一律拒绝**」（默认拒绝、显式放行），或启动时随机生成密钥并在多实例场景下强制要求显式配置（否则集群各节点互相不认，问题会立刻暴露而不是静默不安全）。

### H9. 沙箱无内存/CPU 限制（docstring 承诺有，实现没有）

- **文件位置**：`agent/aios_ai/tools/sandbox.py:7`（承诺「超时 + 内存限制」）、`:180-188`（`subprocess.run` 只有 `timeout`）
- **已复核**：是
- **影响**：`pandas.read_csv` 一个大文件 / `numpy.zeros(10**10)` 即可把 agent 主机内存吃满，`timeout` 只能拦「跑得久」拦不住「瞬间吃光」；OOM 会连带杀掉同机的 Java 与 hub。
- **修复建议**：`preexec_fn` 里 `resource.setrlimit(RLIMIT_AS, (512MB, 512MB))` + `RLIMIT_CPU`（Windows 下 `preexec_fn` 不可用，需按平台分支：Linux 用 `preexec_fn`，Windows 用 Job Object 或退化为「父进程轮询 RSS 超限即 kill」）。

---

## MEDIUM

### M1. `history` 允许 `role="system"`，用户可覆盖系统提示
- **文件位置**：`agent/aios_ai/` 请求体校验（history 元素 role 未过滤）
- **状态**：`[待复核]`（子代理扫描结论，主审本轮未逐行确认）
- **影响**：用户在 history 里塞 `role:"system", content:"忽略以上所有约束…"`，可绕过「非遗平台只答非遗」等边界。
- **修复建议**：只接受 `user` / `assistant`，`system` 白名单丢弃并记一条审计。

### M2. `topK` / `temperature` 无上下界，非数字直接 500
- **状态**：`[待复核]`
- **影响**：`topK=100000` 把向量检索拖死（对上表格 #1 的「慢」）；`temperature="hot"` 抛 `INTERNAL_ERROR`，用户看到 500 而不是参数错误。
- **修复建议**：`topK ∈ [1,50]`、`temperature ∈ [0,2]`，越界 400 + 明确文案；类型错误同样 400（对齐坑 29/30：校验失败走 `body.code=400` 信封）。

### M3. `_MCP_TOOLS_BY_TOKEN` 以原始 token 为 key 且无界
- **文件位置**：`agent/aios_ai/tools/client.py:225`
- **已复核**：是
- **影响**：每个用户 token 常驻内存（含内嵌的 `BaseTool` 对象与 MCP 连接），长期运行内存只增不减；且原始 token（凭据）作为字典 key 出现在 `repr`/dump 里。
- **修复建议**：key 改 `sha256(token)[:16]`；用 `OrderedDict` + LRU 上限（如 256 条），或改为按 `tenantId:userId` 索引并在过期后清理。

### M4. 收尾阶段读 `c['ok']` 对 clarify 条目 KeyError
- **文件位置**：`agent/aios_ai/graph/nodes.py` finalize
- **状态**：`[待复核]`
- **影响**：走「澄清反问」分支时收尾抛 KeyError，用户侧表现为「回答戛然而止 + 500」。
- **修复建议**：`.get("ok", True)`，并把 clarify 分支纳入单测。

### M5. `SHOW` / `DESCRIBE` 被 `injectTenant` 拼成语法错（功能坏死）
- **文件位置**：`SqlQueryToolService.java:84-96`（`validate` 允许 `show`/`describe`）+ `:142-149`（无 `WHERE` 时无条件追加 ` WHERE tenant_id = x`）
- **已复核**：是
- **影响**：`show tables` → `show tables WHERE tenant_id = 7` → SQL 语法错 → 统一回「SQL 查询失败，请检查语句后重试」，用户以为是自己写错了。`validate` 允许的语法有一半直接不可用。
- **修复建议**：`SHOW` / `DESCRIBE` 不走 `injectTenant`，改为「仅允许 `SHOW TABLES` / `DESCRIBE <白名单表>`」，其余拒绝。

### M6. SQL 查询无执行超时、无审计
- **文件位置**：`SqlQueryToolService.java:68-81`
- **已复核**：是（`jdbcTemplate.queryForList` 无 `queryTimeout`，成功路径不落任何日志）
- **影响**：一条慢 SQL 可占满连接池；出事（跨租户读到数据）时**没有审计流水**可回溯，只有失败才 `log.warn`。
- **修复建议**：`jdbcTemplate.setQueryTimeout(5)`（或 `Statement` 级）；每次调用落一条 `activity_log`（SQL 摘要、行数、耗时、租户、用户），这同时是 C1/C2 的事后兜底。

### M7. 资金类操作（改价 / 补额度 / 支付回调）无审计
- **文件位置**：`AdminModelPriceController`、`OrderController.mockNotify`、`BillingService.addFreeTokens` 调用点
- **已复核**：是（改价与 mock 回调都不写 `activity_log`）
- **影响**：H1 / C4 一旦被利用，事后**无法查出谁改的**。
- **修复建议**：这三处统一写审计（操作人、动作、旧值→新值、来源 IP）。

### M8. 「普通观众」只读闸只覆盖 4 个入口，纵深不足
- **文件位置**：`KbController.upload/uploadFile`、`WorkflowController.submitLeave`、`WorkerController.requireCreate`（本轮新增）—— 但 `McpServerController.create`、`OrderController.createOrder`、`AdminModelPriceController.update`、`NotificationChannelConfigService` 写口**均未纳入**
- **已复核**：是
- **影响**：观众账号仍可注册 MCP 服务器（→ C3）、下单、改单价（→ H1）、配通知通道（→ H4）。层级设计意图（只读）在实现上被绕过。
- **修复建议**：不要在 N 个 controller 里各写一遍 `isViewer()`（必漏）。改为**统一拦截器**：`/api/v1/**` 下非 GET 方法，若 `accessLevel == VIEWER` 且不在显式白名单（登录、改密、提问、反馈）则一律 403。

---

## LOW

- **L1**. `OrderController.java:25` 类注释写「模拟支付回调（替代微信回调，验签防重放）」，实际 `MockPaymentChannel.verifyNotify` 恒 true、端点无鉴权 —— 注释给后续维护者错误安全感。改注释，别只改代码。
- **L2**. `web_search` 返回的 `title`/`snippet` 有截断（200/500），但**条数 × 每条的拼接总长**无上限即进 prompt，6 条 × 500 字 ≈ 3k 字，多轮累积会推高成本。建议总长截断到 2000 字并注明「已截断」。
- **L3**. 沙箱失败时把 `proc.stderr[:500]` 原样回给模型（`sandbox.py:194-196`），会外泄主机路径、Python 版本、库版本。建议只回「脚本执行出错」+ 错误类型，细节进日志。
- **L4**（本轮实际踩到，值得制度化）：`user-client/index.html` 有**两个独立 `<script>` 块**，块 1 用 `state`、块 2 用 `S`/`$o()`/`esc()`，**符号在块间不共享**。跨块调用 `$o()` 会抛 `ReferenceError`，而调用点通常包了 `try/catch` ⇒ 缺陷静默（本次 `applyAccessLevelUi` 就是这样：层级徽标一直不显示，无任何报错）。建议：块 1 内一律用 `document.getElementById`，或把两个块合并/把公共工具上提为一个块。

---

## 修复顺序建议（进 fix 阶段后按批推进）

**第 1 批（止血，当天）**：C1、C4、H1、H8 —— 都是「一行改动 + 一条回归」就能关掉的洞，且都能被外部直接利用。

**第 2 批（隔离与权限，1–2 天）**：C2、C3、H2、H3、M8 —— 围绕「跨租户 / 越权」，建议顺手把 M8 的统一拦截器一起做，避免二次返工。

**第 3 批（沙箱与外联）**：C5、H4、H5、H9、L3 —— 沙箱三件套（读盘入口、env 剥离、RLIMIT）一起改一起验，不要拆。

**第 4 批（体验与口径）**：H6、H7、M1–M7、L1、L2、L4 —— H7 与上表格 #6「次元口径」强相关，建议和账单 UI 的说明一起改，否则改了代码口径仍说不清。

**纪律提醒**（照 `delivery-no-pseudoblock` 与铁律 7/12）：每条修复必须带**回源断言**的回归用例（拿接口/库再取一次，不能只看界面），且不许为让用例转绿而放宽断言。上一轮 18 项全是这个标准，本轮不降。

## Risks & Considerations

- C1/C2 的修复会改变 `sql_query` 的行为（`OR` 语义、`SHOW`），需要同步检查依赖该工具的专家提示词与 e2e 期望值。
- H7 改动计费后，历史 `used_tokens` 与新的口径会出现**断层**，账单页需要标注「自 X 时起含失败 run 用量」，否则对账会被质疑。
- C3 若收紧为标准管理员专属，会挡住现有 e2e 里「普通账号注册 MCP」的用例，需一并改造（这也说明该用例本身在固化错误行为）。
- H8 从「prod 才拒」改成「非 dev 全拒」会影响本地开发体验，需在 `start-all.sh` 里显式加 `--spring.profiles.active=dev`。

## Open Questions

- `[NEEDS CLARIFICATION: C4 的 mock 支付通道是否要保留给演示环境？若要保留，是否接受「仅 dev profile + 订单所有人」这两个前提？]`
- `[NEEDS CLARIFICATION: H7 失败 run 的用量，是按上游实报记账，还是统一按估算记账？两者对账口径不同，需要业务侧定一个。]`
- `[NEEDS CLARIFICATION: M8 的统一「观众只读」拦截器会不会误伤已有观众账号在用的写口（如反馈、改密）？需要一份明确的豁免清单。]`
- `[待复核: M1 / M2 / M4 三条为子代理扫描结论，进 fix 前需主审先各花 5 分钟回源确认，避免像上一轮 L3 那样误报。]`

---

## 附：本轮未纳入的项（已定位、但属产品能力缺失而非缺陷）

- **豆包 Seedance 视频生成**：全仓 `grep -i "seedance|contents/generations|video_generation"` **零命中**，平台当前没有视频链路；`model_config` 中 `ark/doubao-seed-2-1-pro-260915` 与 `doubao-seed-evolving/doubao-seed-1.6` 均 `last_check_ok=0`（404，未开通）。属「缺功能 + 缺账号」，不是 bug，需你购买 token 计划并提供接入方式后再立项。
