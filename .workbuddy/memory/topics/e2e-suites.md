# E2E 套件矩阵与断言纪律

> 摘自 `MEMORY.md §5`（2026-09-19 拆分）。**收口验收 / 写新套件前先读本文件**。
> 套件脚本在 `scripts/` 且已 gitignore，不入库。

## 5. E2E 套件矩阵（`scripts/e2e_*.py`，已 gitignore 不入库）
- **收口必跑**：`e2e_full_system.py` **155/155**（13 段跨层串联；`--no-browser` 跳渲染段）。跑前先 `ls scripts/ | grep -E "^e2e_"`（套件会因 gitignore 凭空消失，别照抄本表）。只改前端也必须跑 `vue-tsc --noEmit`。
- **按钮级全量 UI（2026-09-19 新增）**：`e2e_v61_h5_all_buttons.py`（H5 **27/27**，运行时枚举 `onclick`，冒烟点 93 键）· `e2e_v61_shell_all_buttons.py`（管理端 **145/145，0 JS 异常**：admin 49 · znkj_admin 45 · znkjyf_admin 19 · znsfb_ldr 17 · znsfb_m01 15）· wrapper `run_v61_shell_buttons.sh`。
  **铁律：管理端按钮级测试必须逐角色分进程**（单浏览器连跑 20+ 路由 + 上百点击 ⇒ Edge renderer 资源耗尽挂起）。稳定三板斧 = `goto(wait_until="commit")` + 越权断言用 `page.url`（免 evaluate 挂起）+ 按钮枚举单次 `evaluate`；点击 `locator.click(timeout=2000, no_wait_after=True, force=True)` + 每次 `Escape` 关弹层；只跳破坏性/真实网络/空文本（树箭头）按钮，跳过清单**过宽会「点 0 个」失去意义**。
- **基线（2026-09-17~19）**：`e2e_v48_gitee`116 · `e2e_v51_gitee_init`50 · `e2e_gitea_live`81 · `e2e_v50_tenant_org`54 · `e2e_v52_message_center`47 · `e2e_leave_flow_notify`19 · `e2e_v45_approver_modes`44 · `e2e_v45_misc_fixes`27 · `e2e_v45_config_ui`25 · `e2e_v43_dept_applicant`41 · `e2e_v43_cc_read`41 · `e2e_v41_duty_levels`48 · `e2e_v39_applicant_superior`49 · `e2e_v36_grant_expert_review`64 · `e2e_admin_personnel_scope`57 · `e2e_v32_org_scope`51 · `e2e_v36_stats_clamp`66 · `e2e_v33_roles`41 · `verify_v51_repo_urls`23 · `verify_v51_repo_urls_ui`18 · `verify_v50_ui`28 · `h5_v33_render`28 · `admin_v39_todo_badge`17 · `_check_gitea_ui_provider`17 · `_check_gitea_cfg_failure_ui`16 · `agent/tests` 42 passed · `aios-gitee` 单测 165 · **`e2e_v62_milvus_kb` 25（mysql 档；milvus 档未跑）**（以上均为 `N/N` 全绿）。
- **本地哨兵**（非 e2e 命名）：`_syntax_h5.js` · `_refaudit_h5.js`（H5 内联 `onX="fn()"` 悬空引用——单文件 H5 无打包器无类型检查）· `_check_menu_scroll.py`（27 项）。改 H5/管理端布局后顺手跑。
- `h5_v33_render` **（该套件现已不在 `scripts/`）**：本条曾把它的红写成「假红」，2026-09-22 查明**是误判**，保留原文以记住教训 ——
  原文：「其『AI 解读』段依赖 agent，若用 `agent/.venv` + `127.0.0.1` 起 agent，请求体被丢弃 → 422 假红；**必须按 `start-all.sh` 口径**（`envs/default` python + `--host 0.0.0.0`）重启 agent 后再判。」
  **真相**：那不是假红，是**真缺陷**（后端默认 HTTP/2 客户端发 h2c 升级 ⇒ uvicorn 丢请求体 ⇒ 422），见 `pitfalls.md` #55–#57。
  `envs/default` 当时「能过」只是因为它装着裸 uvicorn（落到 h11，h11 恰好保住 body），而 `agent/.venv` 与**生产镜像**都是 httptools ⇒ 会显形。
  **结论**：agent 现在由 `start-all.sh` 显式 `--http httptools` 起（与生产一致）；凡「换个启动姿势就不红了」的结论，必须先把两种姿势的行为差异查清再下判。
- **后端→agent 传输三件套（2026-09-22 新增）**：`_check_agent_httpclient.py`（静态守卫，正向 8/8 + 负向自检 4/4）· `e2e_worker_schedule_exec.py`（**18/18**：反掩盖前置 + 手动执行 + 到点执行 + 意图识别走 agent，**约 80s，含等整分**）· `_probe_agent_h2c.py`（判别 agent 在 httptools 还是 h11）。
  **前置依赖**：`e2e_worker_schedule_exec` 会先跑 `_probe_agent_h2c`，若 agent 跑在 h11（返回 200）则该用例**故意报红**并说明「本套件通过说明不了问题」——这是刻意的，别为了让红变绿去改它。
- **知识库共享可见性三件套（2026-09-21 新增）**：`e2e_kb_share_visible.py`（**31/31**，两次连跑均绿；A 权限口径 / B 共享可见性+跨租户零泄露+PERSONAL 不外泄 / B6 列表与检索同源 / C 看与改同源含 3 条反断言 / D 管理端真浏览器 / E 用户端 H5 渲染且断言 `is_visible` / **F 静默截断 5 项**）· `_check_kb_permission.py`（静态守卫，正向 6/6 + 负向自检 4/4）· 探针 `_probe_kb_accounts.py`（纯 HTTP 扫全部账号的列表/租户/机构三口径）、`_probe_kb_console.py`、`_probe_kb_share.py`。
  套件用 `finally` 保证清理；造的资料带 `KBVIS<run>` 前缀。**写「看不到数据」类缺陷先跑 `_probe_kb_accounts.py`**：只要有一个账号拿到数据，「数据/迁移」方向即为错。
  **探针注意**：`#kbList` 在 H5 的「我的」页（`#page-me`）里，先 `go('page-me')` 再操作，否则元素「读得到文本但不可见」，`click()` 会 30s 超时。

### 断言纪律（写新套件必读）
- **禁固定页长/绝对条数**：用 `len(items)==min(total,size)`。判据：数据涨 10 倍、清库后该断言还成立吗？
- **审批用例先确认「申请人所在部门」的负责人**：首节点指派 = 该部门 `org_department.leader_user_id`。`fagai_li` 在 **dept 11**，负责人是 `fagai_admin`(user 4)，**不是** dept10 的 `fagai_liu`(user 7)；用错人 → `decided=0`。
- **配额类套件必须自治**：`fagai_li` 年假仅 10 天；段首顶到「已用+10」；撤销链路用**不占额度**的事假；不传 `days` 且落周日返回「申请天数为 0」。
- **分清「口令/选择器改动」与「真回归」**：1001=口令错，1004=租户名不匹配；**按 `password_hash` 反查真实口令**再断言。
- **改权限/可见性/生效态/登录口径后必须全局搜既有套件旧口径断言并连跑两次**。历史遗留行 ≠ 代码 bug；可回填就**加 Flyway 回填迁移修数据、断言原样保留**。**绝不为转绿而放宽断言。**
- **动真实租户级配置的验收，`finally` 必须按「原字节」还原**（先登记 `(id, 原 steps_json)`）。
- **管理端配置页验收要「渲染 + 往返」**：用 **label 文本**匹配渲染出的控件，做「打开弹窗不改动直接保存 → 断言与保存前完全一致」，再种一个**页面没建模的键**确认它活下来。范本 `scripts/e2e_v45_config_ui.py`。

## 5.3 ⚠️ `_run_all_regression.sh` 在本机**不能当零回归判据**（2026-09-22 实测）

**背景**：2026-09-20「批次 4」有意把本地库收敛到与生产首启一致（Flyway 只播 tenant 0/2/3），
tenant 9 全清（5866 行 / 44 表）。当时记录了代价，本轮把它**量化为四桶**（34 个 runner 套件：通过 3 / 失败 31）：

| 桶 | 数 | 判据（怎么一眼认出来） |
|---|---|---|
| A 演示数据集换代 | 21 | 首错是 `登录失败 <t9/jyj 账号>：code=1001`。**查库定案**：`SELECT COUNT(*) FROM sys_user` = 16，且这些名字**连软删行都没有** |
| B Gitee 桩未启动 | 4 | `httpx.ConnectError [WinError 10061]`，目标 `:8090` |
| C runner 引用的套件文件已不存在 | 5 | `python: can't open file` → exit=2 |
| D 套件期望 vs 现行实现 | 1 | `_check_menu_scroll.py` 断言分组名「安全与治理」，**HEAD 版就已改名「权限与安全」**（`git show HEAD:...MainLayout.vue` 为证） |

**在这个环境里真正有效的回归面 = 面向现库的套件**（跑 `_run_all_regression.sh` **之后**补跑）：
`e2e_v59_bridge_tool_invoke` · `e2e_v59b_tool_sdk` · `e2e_v60_workflow_ext` · `e2e_v61_h5_all_buttons` 27/27 ·
`e2e_v62_default_ai` **79/79** · `e2e_v62_admin_default_ai_ui` 9/9 · `e2e_agent_orchestrator` · `verify_config_effect` 11/11 ·
`e2e_v63_single_port` 51/51 · `e2e_v64_expert_template` 25/25。
`e2e_sdk_token_origin` 红在 `E0-1 子应用 iframe`：根因是 **`app_registry` 表 0 行**（demo 子应用未注册）= A 桶。

**`e2e_v62` 的 79 项构成（2026-09-22 扩容，由 64 项而来）**：A 静态 26（新增 A6b/A6c/A9/A10/A2b，把「满屏是基样式、媒体查询只留宽屏反例」「手机壳色值 `#14181f` 与死尺寸已清零」「回答层级渲染对所有会话生效」「copyText/guide-copy 无残留」都锁住）；B 纯函数 15（**推荐精准匹配语义全在这里**：相关⇒只出命中、无关⇒只留兜底、多命中按分排序、cap 不挤兜底）；C 接口 14；D 浏览器 24。
**分层原则**：**语义（该不该推荐某位专家）放 B 用真实源码在 node 里跑；接线（DOM 是否渲染、按钮点了会不会重发）放 D**。D 组验「精准匹配」用的手法是**直接调 `guidanceBlock()` 造块**（真实源码 + 真实目录 + 造好的问句），而不是真发两次模型 —— 后者既慢又不可控。
**纪律**：向用户报回归时，**先查库/查日志把每条失败归到桶**，再决定说不说「零回归」。
把「不可运行」写成「通过」、或把「需要重建演示数据」写成「已零回归」，都是报告失真。
2026-09-28 复核一例：`e2e_login_tenant_name.py` 属**桶 A**（不是回归）。它的第 3/4 节硬编码账号
`znkjyf_admin`（tenant 9），而 t9 连同 `znkjyf_admin` 在库里**连软删行都没有**（`org_tenant id=9` 也是 0 行）；
第 1 节的租户枚举是 `id >= 2` 的**全部**租户，于是把遗留租户 30 的 `test` 账号也卷进来，
而该账号口令**不在**候选集（`User@123/Admin@123/123456`）里，`resolve_password` 静默回落到 `User@123`
⇒ 拿到的 1001 被报成「租户名被拒」。**判据**：见到 `1001`（而非 `1004`）先查库确认是口令还是口径，
别把它当口径回归。
`seed_multi_tenant.py` 能重建租户但**给不出旧的硬编码 id**（套件里写死 3142–3145）⇒ 恢复旧基线 = 改套件，
属明确不做。

## 5.4 写「校验器 + 负向自检」时的坑：替换机制必须够得到被测代码

`scripts/_check_single_port.py` 的负向自检靠 `_OVERRIDES = {rel: 替换文本}` 让 `read()/exists()/hit()` 返回假内容。
**若某段逻辑直接 `p.read_text()` 读盘，就绕过了 `_OVERRIDES` ⇒ 那段永远无法被负向自检证明「被写坏会报红」。**
真实踩到：c4（叠加文件已清理）的文本扫描就是直接读盘，加了一条针对它的突变却**不报红**，
看上去像「白名单把检查吞了」，实为机制够不到。修法：扫描也走 `read(rel_key)` + `exists(rel_key)`。
**判据：每条检查项至少要有一条突变能让它报红**；加断言时必须同步加突变，否则等于没有防线。

## 5.5 2026-09-27 复证：`_run_all_regression.sh` 的失败**仍是同一批桶**，且**必须先把外部依赖起全**

本轮（用户反馈 8 项修复后的收口）重跑，结论与 §5.3 **完全一致**，并补三条可复用事实：

1. **桶 A/B 判定照旧成立**：`jyfzyjy_admin` / `jyj_admin` / `znkj_admin` / `znkjsc_admin` 在库里**连软删行都没有**
   （`SELECT username FROM sys_user` 只有 16 个业务账号 + E2E 账号）⇒ 这些套件**不是回归**，是演示数据集换代。
   `e2e_v50_tenant_org` 还额外需要 Gitee 桩 `:8090`（桶 B）⇒ 双重阻塞，直接跳过。

2. **失败的第一归因是「外部服务没起」，不是代码**。本轮先跑了一次「有效回归面」，
   5 个套件 exit=1，**全部**落在三类外部依赖上：
   | 症状 | 缺什么 |
   |---|---|
   | `ConnectException`（`agent_health*` 工具调用失败） | agent `:8000` |
   | `httpx.ConnectError [WinError 10061]`（orchestrator） | agent `:8000` |
   | `Page.goto: net::ERR_CONNECTION_REFUSED at 127.0.0.1:5181` | H5 `serve.py` |
   | `... at localhost:5173/experts` | 管理端 `pnpm dev` |
   | `[FAIL] D11 agent(:8000) 在线` | agent `:8000` |
   **起全 4 个服务后原样重跑，5/5 转绿**（v59_bridge ✅、orchestrator ✅、single_port **44/44**、v62_default_ai **79/79**、v62_admin_default_ai_ui **9/9**）。
   ⇒ **判「零回归」之前，先确认 8080/8000/5181/5173 都在监听**；否则会把环境当回归，或更糟——把回归当环境。

3. **`&` 起的服务会随 bash 调用结束被杀**（子进程组一起走），现象与「被外部回收」一样是**静默消失**。
   本会话内应急用后台任务（`run_in_background`）能活得久些，但要长期跑仍须用户在自有终端执行 `start-all.sh`。

### 5.5.1 一个**未解释**的环境现象（写下来避免下次重踩）

`POST /api/v1/admin/content-reviews/expert_config/{id}/review` 在**某些脚本上下文里稳定 401**
（`未认证或令牌无效`），而**同一令牌**紧邻的 `GET /api/v1/admin/roles` 返 200。已排除：
- 令牌吊销（`revoked_token` 无新增行，最近一条是 09-24）
- 令牌为空（debug 打印过 `tok_is_none=False`）
- 权限不足（那是 403；用租户管理员打确实返 403，说明鉴权链本身正常）
- 请求体编码（ASCII note 与中文 note 都复现）
同款代码在**另一个脚本里 3/3 通过**，说明是**间歇性**的。⇒ 收口时改用**确定性路径**：
临时把 `sys_config` id=59（`approval.tenant.content`）置 `false`（写库即生效、finally 原字节还原），
让租户管理员的团队层配置**直接 APPROVED**，**绕开这个放行调用**。
若日后要动审核链路，**第一件事是把这个抖动查清**（它是真缺陷还是环境所致，目前不敢定）。

## 5.6 本轮新增/更新的验证件（面向现库，可直接复用）

- **`scripts/e2e_org_types_and_credit.py`（docs/38 批次 B 正式套件，47/47，连跑两次）** ——
  机构类型收敛 + 信用代码校验。**P0** 前置（账号可用、字典端点可达、记录机构总数基线）/
  **A** 字典是唯一权威（5 类、顺序、标签、只回吐 code+label）/ **B** 五类都能建且**直连库**断言落库值是 canonical /
  **C** 编辑侧同样收口（非法值被拒且**原值不变**）/ **D** 信用代码三道（17/19 位、禁用字母 O/I/Z、行政区划段非数字、
  含中文 全部被拒且不留行；重复被拒；编辑自身允许、编辑成他人值被拒）/ **E** 按 code 前缀清理 +
  **机构总数回基线**（`22 → 22`）。
  ★ **最关键的一条是 B9**：旧前端取值 `STATE_OWNED`/`PRIVATE` **必须 400** —— 不写它，
  「枚举收敛」就可能只是"前端不显示了、后端照收不误"。
  ★ **别按 HTTP 状态码断言**：本仓业务校验失败 = HTTP 200 + 信封 `code=400`（见 `pitfalls.md` #76），
  第一版写成 `st == 400` 导致 8 条假红。
- **`scripts/_check_org_types_and_credit_guards.py`（批次 B 静态守卫，正向 9/9 + `--selftest` 11/11，无 SKIP）** ——
  O1 清单只由 `OrgInstitution` **定义**（判据是定义、不是"出现过"）/ O2 五类标签与规格一致 /
  O3 写入侧一律经 `requireOrgType`（`setOrgType` 的实参只允许"已校验局部变量"或"内联 requireOrgType"）/
  O4 信用代码字符集判定只在 `CreditCode.java` / O5 唯一性在建行之前且排除自身 /
  O6 字典端点存在且与机构端点同权限口径 / O7 前端不得硬编码类型选项与标签表、必须用字典渲染 /
  O8 前端不得自写信用代码正则 / O9 种子脚本不得再发旧取值。
  ★ 自检的 `[SKIP]`（突变锚点漂移、未生效）**计入失败**（见 `pitfalls.md` #77）；`.vue`/`.ts` 断言前同样**先剥离注释**。
- **`scripts/e2e_tenant_domain_quota.py`（原 `e2e_v66_tenant_hierarchy.py`，2026-09-28 改名，44/44 连跑两次）** ——
  改名原因：用户决定**去掉子租户**后，该文件已无法再测「租户层级」，名字与实际不符即失真。
  覆盖：**P** 前置防恒真（域名已分配 + 池 > 0 + 席位非零 + 已排出配额 > 0）/ **A** 租户登录域名
  （格式非法拒 / 重复拒 / **改成自身原值允许**（唯一性校验必须排除自身）/ **可清空且必须真落库** / 还原）/
  **B** 平台调整租户资源上限（回执 before-after、周期取服务端权威值、不得低于已分配到机构的量、
  **只提交词元则席位不动**、显式提交席位才改且真落库）/
  **R** 「子租户已移除」的运行时证据（四个 `/api/v1/tenant/sub-tenants*` 端点一律 **404**、被拒请求不留行、
  库层无 `parent_id/level` 列且 `idx_tenant_parent` 已删、`domain`/`uk_tenant_domain` 仍在、
  ★ **对照**：同租户域 `/api/v1/admin/tenants` 仍 200+code=0 —— 否则 404 可能只是「服务坏了」）/
  **F** 精确还原（域名/词元/席位/租户数全部回基线 + 无残留行与账号）。
  基线一律**运行时读取**（不写死常量），故演示库漂移不会假红。
  **基线采样纪律（V66 时代踩过，仍适用）**：额度基线必须**紧邻**被测操作采样 —— 首跑 `B12` 假红，
  因为基线取在更早的 P0，中途 A 段"扩额度又还原"与"子租户 −100 万"**互相抵消**，差值恒为 0。
  ⇒ 判据加严为：**采样点与被测操作之间不得夹任何会改动同一量的操作，哪怕它最终还原了**。
- **`scripts/_check_v66_tenant_guards.py`（2026-09-28 重写，正向 13/13 + `--selftest` 29/29）** ——
  ★ **编号方案已换**：原 V1–V12 里 V1–V5/V7/V9/V10/V12 断言的都是**已被删除的子租户代码**，
  代码没了就无法再断言 ⇒ 改为两类，语义一眼可辨：
  **`K1–K7` 保留能力仍在**（被误删 = 能力丢失）：K1 平台调额度仅平台管理员且回执带前后值 /
  K2 域名归一化只有 `TenantDomain` 一处 / K3 `V66` 仍保留 `domain`+`uk_tenant_domain`（别把保留能力一起回退）/
  K4 前端调额度入口与域名控件齐备（**从 `@/api/tenantQuota` 引入**，拆分 api 时未被误删）/
  K5 平台停用租户仍同步冻结账号 / **K6 编辑租户用显式 `set` 写域名为 NULL**（见 `pitfalls.md` #84）/
  **K7 调额度弹窗预填席位当前值**（见 `pitfalls.md` #85）。
  **`R1–R6` 子租户真的不在**（被动复活 = 能力边界无声变化，这类改动不会有编译错误）：
  R1 后端产物已删（两文件不存在 + 全仓 Java 无 `SubTenant`）/ R2 `SysTenant` 不再映射 `parentId/level`
  （列已删，实体残留 ⇒ 查询直接 500）/ R3 `OrgStatMapper` 无 `parent_id` 与子租户方法名，且
  `selectTenantWithHierarchy` 仍在（平台调额度依赖它）/ R4 `TenantController` 不再回吐 `level/parentId/subTenantCount` /
  R5 `V68` 真删三样且不碰 `domain` / R6 前端入口已清除（视图/api/路由/菜单/常量）。
  ★ **断言前必须剥离 Java 注释**（`_strip_java_comments`）：`pitfalls.md` #75 同型 ——
  注释里为说明纪律必然复述关键字，连注释一起数 = 禁止解释。`.ts/.vue` 同理要剥注释与 `import`
  （`_ts_code_body`：否则 `import { unwrap }` 一行就让「真调 unwrap」恒真，见 `pitfalls.md` #87）。
  ★ **断言要限定在单个方法体内**（`_method_body`）：K6 断言「`update()` 不许用 `updateById`」，
  而同类 `changeStatus()` 合法地用了它 —— 不限定范围就是假红，还会逼后人删掉正确代码。
- **`scripts/_verify_v68_ui_removal.py`（真机 Edge headless，2026-09-28 修正后 18/18）** ——
  第三层证据：静态守卫（源码）+ `e2e_tenant_domain_quota.py`（接口/库）之外，补**真机 DOM**。
  考两件事：① 侧栏无「子租户」且**旧路由 `/sub-tenants` 不再渲染子租户页**（路由级，不只靠文案），
  同时**对照**「租户与机构」分组仍在且五个兄弟入口（租户管理/机构管理/入驻进度/资源授权/费用分摊）都还在
  ——否则「整块菜单被删」会被当成通过；② 「租户管理 → 调整资源」弹窗**预填当前席位**
  （DSJ-DEMO 实测 `统计期 2026-09 / 词元上限 20000000 / 专家席位 12 / 技能席位 18`，按
  `.el-form-item__label` 精确定位而非按 input 下标），证明 K7 的源码修复**真的在浏览器里生效**。
  ★ 本套件首版假红 6/13，两条**都是测试自身缺陷**（不是产品缺陷），已写成 `pitfalls.md` **#89/#90**：
  （a）用 `btns.first.click()` 点第一行 ⇒ 点到没有资源池的 `id=1 默认租户`，回吐 `0/0/0` 本就正确；
  **必须按业务键定位行**（`tr:has-text("DSJ-DEMO")`）并先查库确认该行该有值；
  （b）用 `inner_text()` 查折叠子菜单的子项 ⇒ 折叠态文本不可见，`innerText` 取不到，五项全假红；
  **先展开分组或改读 `text_content()`**。
  附带核实：运行中的 `--aios.web.web-dir` 指向 `%TEMP%\aios-webroot`，其 `index.html` 与入口 bundle
  与当次构建（`%TEMP%\aios-shell-v68c`）同时间戳，且 webroot **已无任何 `SubTenant*` chunk** ⇒
  「陈旧产物未清理」这条假设被排除（排查顺序：先证载体，再怀疑代码）。
- **`scripts/e2e_v65_expert_visibility.py`（50/50，连跑两次 + `--selftest` 通过）** ——
  把「专家可见范围必须在**用户端目录**真实生效」（#6 的行为半边）从探针固化成回归套件：
  四档维度（`INSTITUTION`/`DEPT`/`USER`/`TENANT`）× 目标在/不在清单 × **空清单** × 大小写 × **未知枚举** × 管理员豁免
  × 落库位置 × 精确还原 × 无残留，共 **50** 条；`A9/A10` 静态断言「H5 调的确实是 `/v1/experts`」。
  **防恒真三件套**：写配置**之前**先证两位成员都看得见（A7/A8）+ 每条"看不见"都配对照组（另一位仍看得到**别的**专家、目录非空，B6）
  + 清单翻转后必须反转（B7/C3/D3）。**负向自检**（`--selftest`）：对**可见的**专家断言"不可见"，要求**必须报红**。
  **取证路径**：平台管理员写 `TENANT#<租户>` 片段在 `needsReviewForConfig` 里被 `isPlatformAdmin` **豁免** ⇒ 天然 APPROVED，
  所以这条套件**不需要动 `sys_config` 审核开关、也不用过"审核放行"接口**；`G11` 断言开关前后同值，把这条纪律锁死。
  （踩过的坑：基线值若在写完 `visibleScope='all'` **之后**才采样，`G4` 会假红 —— **基线必须在施加任何干预之前采样**。）
- `scripts/_probe_v65_changes.py`（**25/25**）—— 本轮 8 项修复的**直连接口证据探针**：
  P1 `GET /org/members` 回吐 `username`+`departmentName`；P2 `GET /tenant/scope` 带 `currentPeriod`；
  P3 `/admin/roles`(`roleName`/`name`/`dataScope`)、`/admin/permissions`(`permName`/`name`)；
  P4 专家配置 `visibleTargets` 无损往返（PUT 要 `scopeType` 包裹，DELETE 精确还原）；
  **P5 可见范围在用户端目录真正生效**（`INSTITUTION` targets=[1] → 机构1 可见/机构2 不可见，翻转后相反，
  管理员豁免，全部精确还原）—— 这是 #6 的**行为半边**，已由上面的正式套件固化。
  注意：本探针写入方是**租户管理员** ⇒ 仍需「临时关 `sys_config` id=59 + finally 原字节还原」的旧路径（新套件已不再需要）。
- `scripts/_check_v65_scope_and_field_guards.py`（正向 **18/18** + 负向自检 **18/18**）—— 新增
  **B5**（判定实现必须在 `ExpertSettings.visibleTo`）、**B6**（用户端目录必须用同一判据）、
  **B8**（管理端 `visible()` 只能转发，不得再自行实现 `switch`）。
- 面向现库的有效回归面（本轮实测全绿）：`e2e_v59b_tool_sdk` · `e2e_v60_workflow_ext` · `verify_config_effect`
  · `e2e_v63_org_feedback` **56/56**（原 55/55；09-27 补了「收尾软删自建账号」断言，见下）
  · `e2e_v64_fixes` · `e2e_v64_expert_template` · `e2e_v65_expert_gate` **50/50**
  · `e2e_v65_expert_visibility` **50/50** · `e2e_tenant_domain_quota` **44/44**（原 `e2e_v66_tenant_hierarchy`，子租户移除后改名） · `e2e_org_types_and_credit` **47/47** · `e2e_v63_single_port` **44/44** · `e2e_v62_default_ai` **79/79**
  · `e2e_v62_admin_default_ai_ui` **9/9** · `e2e_v59_bridge_tool_invoke` · `e2e_agent_orchestrator`
  · `e2e_member_accounts` **35/35**（V67 批次 C：建档即主账号 / 多对多 / 主账号不可解绑 / 解绑后可重绑 / 虚拟账号判据 / 精确还原）
  · `_check_member_account_guards.py`（正向 **11/11** + 负向自检 **11/11**；M8 前端真接出、M10 旧文案、M11 候选池不被残留反噬）
  · `reset_e2e_account_residue.py`（**清理工具**，非套件：软删 `e2e%` 残留账号，`--dry-run` + 整行 JSON 备份）

**造数据的套件收尾纪律（09-27 新增，见 `pitfalls.md` #78）**：收尾必须让自建数据**退出业务可见面**
（账号要软删/停用，不能只把机构置 `CLOSED`）—— 否则残留会涌进租户级查询的业务 UI；
且「数量回到基线」的断言要能指出基线里**每条**是什么，否则残留会被当基线长期隐身。

**另**：校验器的白名单（如「允许提及已删文件名」）必须是**显式集合 + 每条写明理由**，
不能写成前缀/目录级通配 —— 那是把洞开成门。


## 2026-09-28 新增验证件

- **`scripts/e2e_worker_grant.py`（资源授权 / 数字员工，**33/33**，连跑两次 33/33，零残留）** ——
  目录（5 类含 WORKER、每类都有候选分组键）/ 授权（成功、幂等 upsert、清单可读）/
  **机构侧真的生效**（`/org/grants` 的 `byType.WORKER` 出现 → 停用立刻不可见 → 恢复）/
  收尾回基线 / 白名单负向（未知类型被拒且提示含 WORKER）/ 权限（401·403）/
  **跨租户目录无交集**（A7–A9 钉 `selectWorkers` 的租户过滤）。
  ★ 含 `KNOWN_MISSING_CAT = {"KB"}` + **A5b**：KB 目录键缺失是**已登记缺口**，缺口一变就报红。
- **`scripts/_check_onboarding_step_guards.py`（入驻 8 步，正向 **9/9** + 自检 **10/10**）** ——
  S1 STEPS==TOTAL_STEPS==8 且步骤号连续 / S2 每步有 route+routeLabel /
  S3 定义接口与进度接口同源 / S4 unlocked 由「通过或已确认」累积 /
  S5 满 8 步 currentStep=null / S6 **前端不得复刻路由字面量** / S7 前端处理 null /
  S8 每步 route 在前端路由表真实存在 / S9 未解锁给「需先完成第 N 步」。
- **`scripts/e2e_onboarding_8steps.py`（入驻 8 步端到端，**29/29**，只读）** ——
  定义/状态/当前位置与顺序/目标页面/权限/只读无副作用。
- **`scripts/_check_worker_grant_guards.py`（授权类型清单与租户隔离，正向 **13/13** + 自检 **13/13**）** ——
  W1/W1b 类型清单唯一权威 · W2 白名单同源 · W3 目录同源 · W4 byType 同源 ·
  W5/W6 `selectWorkers` 租户过滤（含「有参数不传=仍全表」）· W7/W8 前端目录驱动 ·
  W9 分组键覆盖全部类型码 · W10 TS 声明 · W11 套件收尾防残留 · W12 下拉标签不拼 undefined。

**真实机（agent-browser）登录要点（09-28 实测）**：管理端登录页**没有 placeholder/id**，
`fill`/`click "… >> nth=0"` 这类选择器**不可靠**（会报 Done 但值没进 Vue）；
可靠做法是 `agent-browser eval --stdin` + 原生 value setter + `input` 事件：
```js
var ins=document.querySelectorAll('.el-input__inner');
var setter=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;
function set(v,el){setter.call(el,v);el.dispatchEvent(new Event('input',{bubbles:true}))}
set('DSJ-DEMO',ins[0]); set('dsj_admin',ins[1]); set('User@123',ins[2]);
```
（租户名可用**租户编码 `DSJ-DEMO`**，不必输中文全称。）
另：**每次 bash 调用之间浏览器上下文不保留**（localStorage/页面都会丢），
所以「登录 → 导航 → 点按钮 → 截图」必须写在**同一个 bash 调用**里；
且每条 `agent-browser` 命令都要 `timeout N … > 文件 2>&1`，否则会被 SIGTERM 掉。
Element Plus 的下拉选项要 `querySelectorAll('.el-select-dropdown__item')` 再按
`offsetParent !== null` 过滤可见项后 `click()`。

## 2026-09-28 二批新增验证件（配额租户切换 / 知识库授权 / 员工开户口令）

- **`scripts/e2e_quota_kb_fix.py`（**46/46**，需 8080 起来）** ——
  A 配额随租户切换（A1–A13：带/不带 tenantId、t2 与 t3 成员集合无交集、跨租户 404、
  租户管理员越界 404、企业管理员被拒）；B 知识库授权（B1–B17：目录 `kb` 键存在、
  授权→机构侧生效→停用/启用→撤销、幂等、跨租户负向）；C 专线一致性（C1–C6：
  `/org/kb` attach/detach 与 `resource_grant` 账本同源）；D 收尾回基线（D1–D5 无残留）。
  ★ 两条踩坑记录（已写进套件注释）：① 负向用例必须挑**本租户独有**资料 ——
  第一次用平台级共享资料（`tenant_id=0`，对谁都合法）⇒ 误判通过；
  ② 占用守卫用例必须在**授权前**取第三方目录 —— 授权后该资料已从目录消失。
- **`scripts/_check_scope_kb_guards.py`（无需起服务，正向 **18/18** + 自检 **15/15**）** ——
  Q1–Q6 配额作用域（前端声明 / 后端接参 / 走 `ResourceTenantGuard` / 回执带 `tenantId` / 前端同源展示）；
  K1–K12 知识库（catalog `kb` 键、`institution_id=0` 筛选、grant/setEnabled/revoke 的 KB 分支、
  占用守卫、存在性判据、`/org/kb` 专线同步账本、前端读 `catalog.kb`、套件含负向+基线）。
  ★ 工具：`_seg` / `_before` / `_between` 三个切片器 —— **MyBatis 的 SQL 注解写在方法签名上方**，
  只向后切会切到空段，必须用 `_before` 向前切。
- **`scripts/_probe_v67_member_password.py`（P1–P9，需 8080 起来；会新建再软删自建账号）** ——
  指定口令 / 留空回落统一口令 / 错误口令负向 / 重置后新口令生效且旧口令立即失效 /
  **账号已存在时不得回吐 initialPassword** / 批量导入回吐 `newAccounts`+统一口令 / 收尾回基线。
  ★ 收尾用 `soft_delete_accounts()`（软删，让账号退出 `/org/accounts` 候选池）—— 见 pitfall M11。
- **`scripts/_check_member_login_credential_guards.py`（无需起服务，正向 **12/12** + 自检 **12/12**）** ——
  C1 明文与哈希同一决策点 · C2 回显分支与写库分支同源 · C3 表单口令真被传递 ·
  C4（**判据必须取反**：`!usernameExists`）· C5 导入也回吐 · C6 mapper 方法声明唯一（重复=编译失败）·
  C7 重置走唯一写入口且不静默 · C8 重置端点权限 · C9 前端有入口且不复刻常量 ·
  C10 口令只写不读 · C11 口令不进审计 · C12 角色授权先 revive 再 insert（软删占唯一键 ⇒ 500）。
  ★ 切片辅助 `_method_body(src, name)`：同一关键字会在多处出现（`Vals.str(body,"password")`
  在新建与重置各一次），**全文匹配会被别处顶替而误判通过**（自检 C3 第一版即如此）。

**真机（agent-browser）踩到的三条新细节（2026-09-28 二批实测）**：
1. 管理端登录页提交按钮的文案是 **`登 录`（中间有空格）**：按 `textContent.indexOf('登录')` 匹配会
   直接落空（现象是"找不到按钮"）。一律用 `b.textContent.replace(/\s+/g,'') === '登录'`。
2. **每次 bash 调用开头必须重新 `open` 目标 URL**：上一轮结束时 daemon 可能停在导航错误页，
   此时 `eval` 读 `localStorage` 会抛 `SecurityError: Access is denied for this document`，
   `document.querySelectorAll('.el-input__inner')` 返回 **0**（假象是"页面没有输入框"）。
   注意这条与"页面没渲染完"长得一样，别误判成前端缺陷。
3. 登录页三个 `.el-input__inner` 的顺序 = **[租户/机构名, 用户名, 密码]**（与 LoginView 模板一致），
   可用 `DSJ-DEMO`（租户编码）填第一格，不必输中文全称。
4. 验证"值真进了 Vue"的**唯一可靠判据**：原生 setter 派发 `input` 事件后**回读 `el.value`**。
   本次新增员工弹窗回读得到
   `[{姓名:'真机探针466781'},{登录账号:'zz_ui_466781'},{初始口令,type=password,value:'UiPw#2026466781'}…]`，
   保存后 `ElMessageBox` 文案为「登录账号：… / 初始口令：… / 请立即留档…」⇒ 白名单外的字段也能验。
   证据图：`logs/proof/v67-member-password-ui.png`（弹窗回显 + 名册行新增「口令」按钮）。
5. `agent-browser screenshot` 落在 `C:/Users/<u>/.agent-browser/tmp/screenshots/`，
   该目录会被清理 ⇒ 要留证就 `cp` 到 `logs/proof/`。


## 2026-09-28 新增验证件（级联删除：前置校验 + 逐级审核）

- **`scripts/e2e_cascade_delete.py`（**76/76**，连跑两次，零残留）** —— 四层各一组：
  **A 机构**（18）· **B 租户**（13）· **C 部门**（14）· **M 员工直删**（13）· **P 前置**（8）· **F 还原**（10）。
  前三层各自覆盖：**无直删端点**（配对照断言）→ 有下级时**精确拒绝**且不落审批单 →
  申请 ≠ 删除 → **审批人 = 申请人的上一级**（不是兜底 `ORG_ADMIN`）→ 驳回保原状且可再申请 →
  批准**真删** → **审批期间前置条件被破坏 ⇒ 拒绝开启删除**（TOCTOU）。
  租户组另有：批准后**冻结该租户全部账号** + 已签发令牌**立刻 401**（配「平台管理员仍可用」对照）。
  前置组先证「有下级对象存在 + 流程定义已播种」，否则后续断言会恒真。
  **M 组（2026-09-28 下午补）** 反向守界：员工层**不走审核** —— 直删成功、**一张审批单都不产生**
  （全库单数前后相等）、账号绑定被清、对已删员工再删不静默成功（证明「直删成功」不是接口恒真）、
  企业管理员被拒且行仍在、用别家机构 institutionId ⇒ 404 且未误删。
  ★★ **F10 = 全库在册员工数回基线**：这是「套件自己误删了演示数据」的兜底断言。
  M1 首版把探针打成 `DELETE /org/members/1`（**真删端点**而非申请端点），当场删掉演示员工
  「刘敏」，而因为当时没有这条基线断言，损伤在套件里是**静默**的（只报一条看似「断言写错」的 FAIL）。
  ⇒ 纪律：**任何会写库的套件都要给被保护对象的总数建基线**；负向「端点不存在」断言只打
  申请/只读子路径（`…/{id}/delete-request`），永不打可能生效的写端点。
  恢复手法见 `pitfalls.md` #91 + `scripts/_diag_member1_restore.py --fix`（`_diag_*` 不入库）。
- **`scripts/_check_delete_guards.py`（正向 **12/12** + 负向自检 **35/35**，无 SKIP）** ——
  D1 无直删端点 · D2 申请入口不删（**只扫写动作**，不能拿 `deleted_at` 一概而论：
  申请里有「同一对象只允许一条在途申请」的去重查询，那是读）· D3 `onApproved` 重校验且**抛错** ·
  D4 取不到业务对象 id 必抛错 · D5 **先冻账号再软删租户**（顺序反转会留下「租户查不到、账号仍可登录」）·
  D6 顶端不当申请人 · D7 V69/V70/播种器**三处口径一致** · D8 新建租户必播种 ·
  D9 前端只有申请入口 · D10 三处 api 都 unwrap · D11 部门判定**只在一处** ·
  **D12 员工层保持直删**（端点仍在 / `deleteMember` 无审批调用 / 受审层级**恰为**三层 /
  播种器与迁移无 `MEMBER` 流 / **界面真的调用了 `deleteMember(`** / api 走 unwrap）。
  ★ D12f 专打一种最阴的形态：**api 函数存在但没有任何视图调用（死代码）** ——
  能力事实上不可用，而所有既有套件仍全绿（接口层套件不经过界面）。
  ★ 三条容易写错的断言（自检抓出）：① 突变锚点里**不能带注释**（`_strip_java_comments` 已去过标注，
  注释会留下只剩缩进的空白行）② 突变 key 必须与 `load()` 的键名一致（写错不会被判「突变未生效」，
  而是**静默不报红**，比报错更难发现）③ 突变体里**不能靠注释保留原调用**（`checks()` 收到的是
  已去注释的文本，突变阶段再写注释不会被再去一次 ⇒ 断言照样通过 = 假绿）。
- **口径联动改动**：`scripts/verify_v39_provisioner.py` 的默认流期望值由**写死 4** 改为
  `len(DEFAULTS)` 推导（本轮 `DEFAULTS` 4 → 7，新增三条删除流）。写死数字在下次加流时**假红**，
  而「把 4 改成 6」又看不出是「口径变了」还是「为了让红变绿」。
  ★ 该套件依赖 tenant 9（`znkj_admin`），现库已清除 ⇒ 本地**不可运行**（桶 A），不是「已通过」。
- **新增三层「直接删除」端点的禁令**：`DELETE /api/v1/org/departments/{id}` 已**下线**
  （原本就有级联前置校验，缺的是审核闸门）。注意断言要看 **404 或 405 都算通过**：
  部门路径上还挂着 `PUT`（编辑），Spring 会回 **405 而非 404**；只认 404 会把正确实现判红。

## 2026-10-11 更新：`_e2e_oa.py` **仍 106 项**（E 组改口径「无尾巴」）+ `_verify_oa_action_popup.py` **15 项**

- **口径反转**（用户口径「去掉对话框的三角」）：`_oa_app.js` 的 `oaPushBub()` 不再拼 `<svg class="tail">`。
  E 组原 5 条「三角存在 / 指向数字人」→ 改为 5 条「无尾巴」，**条目数不变**：
  - **E1** 坞内所有气泡无尾巴：`tail_count()` 返回 `.bub .tail` 子节点数 = 0 **且** `.bub` 的 `::after/::before` 无「可见形状」伪元素 = 0（同时抓「子节点三角」与「伪元素三角」两类回归）；
  - **E2** ★**判据自检（in-suite、每次运行都跑）**：就地给某个 `.bub` 注入 `<svg class="tail">` + `::after` 三角样式 → 断言两项都 ≥1 → **撤净** → 断言回到 0。判别力实测：把选择器改坏成 `.bub .taill` 后 **E1/E3/E4/E5/H6 全假绿、只有 E2 变红**（见 pitfalls **124**）。
  - **E3** ★产物静态口径：`index.html` 不含生成串 `<svg class="tail"`（**不能**断言全文无 tail —— `.bub .tail` 的 CSS 是有意保留的）。
  - **E4/E5** 场景不变（切视图往返 / 320px 窄屏），期望改为「仍无尾巴」；**H2b / H6** 同步改「无尾巴」。
- **区分力证明（lead 复验）**：临时把 `oaPushBub` 改回追加三角 ⇒ **E1 + E3 变红**；改坏选择器 ⇒ **E2 变红**；两次均字节级还原（`index.html` md5 复原为 `17b30f5d83a1ae85fb4ef02c5a6bd747`）。
- **`_verify_oa_action_popup.py`：14 → 15 项**。G9 原断言「`UPLOAD_FILE` 一调就唤起选择器」在旧实现下**其实恒假**（老实现从异步续段里 `input.click()`，手势已失效被静默忽略）⇒ 新口径拆为：
  - **G9a** 弹出**可见**上传窗（`.notif-mask` 新增恰 1 层、含 `#upFile`、标题「上传项目文档」）；
  - **G9b** ★弹窗那一刻**不**自动唤起选择器（旧延迟 `click()` 才会立刻触发 ⇒ 定点抓回退）；
  - **G9c** 点击窗口内 `#upFile` 才唤起；**G9d** 桩生效：`#upFolder` 已载入文件夹（证明控件真被解锁，非空壳）。
  - ⚠️ 该脚本走 `file://` **无后端**，而 `#upFile` 初始 `disabled`、只在 `/docs/tree` 的 `.then()` 里解锁 ⇒ **必须桩掉 `API.req`**（**裸 `API`**，不是 `window.API`，见 pitfalls **123**）。
- **上传链路另有一个更严重的真缺陷（顺带挖出）**：H5 **从来没传 `folderId`**，而 `source=UPLOAD` 强制要求它（`_verify_pm_doc_upload.py` **VN2** 钉着）⇒ 该链路在本次修复前**从未真正走通**。现已先拉 `docs/tree` 填「存放位置」下拉、再放开文件控件。接口侧 `_verify_pm_doc_upload.py` **21/21** 仍绿。
- 运行前置：E 组需后端 **:8080**；**H 组需 agent :8000 在线**（不在线则 H 组 14 项红，且归因文案会**明说是环境**）。
- **2026-10-12 补：`_e2e_oa.py` 与 `_check_oa_visual.py` 的真实前置**（曾被人**误记成需要「KB 上传 / 项目夹具」而整段 SKIP**，实跑后全绿）：
  - 两者都**只需要**：静态服务 **:5181**（`user-client/serve.py`）+ 登录账号 **`wjj_xu / User@123`**。与 KB、与项目夹具**无关**。
  - `_e2e_oa.py` 的 **H 组**另需 agent **:8000** 在线（本次在线）。
  - 实测：`_check_oa_visual.py` **失败 0 项**（A–F 全 OK；`.task-card` 本页未出现 → 记「未验」，不算红）；`_e2e_oa.py` **失败 0 项**（A–H 全绿，31 图）。
  - ★**跑之前必须先核「:5181 供的就是磁盘上那份产物」**：`curl -s -o C:/tmp/x.html http://127.0.0.1:5181/` 后比 md5 与 `user-client/index.html`（Windows `curl.exe` **不认** `/c/...` Git-Bash 路径，要用 `C:/...`，否则报 `No such file or directory` 而 HTTP 码仍是 200）。本次 md5 `004d6f42…` 一致才算数。
  - ★**纪律**：SKIP 行必须写出**可复核的具体前置项**（端口 / 夹具 / 账号）；**「我以为它跑不动」不是 SKIP 的理由** —— 先读脚本头部 docstring 的前置声明，或实跑一次看它报什么。否则报告写着「如实 SKIP」，实际是把上百项回归证据**无声丢掉**。

## 2026-09-30 更新：OA 套件 **106 项**（H 组「职责推荐 / 换人 / 表单直出」共 19 项）

- 现基线：**`scripts/_e2e_oa.py` 连跑两次 106 通过 / 0 失败**（改的是可见性与表单发放口径，
  按铁律 8 必须连跑两次）。截图 31 张。
- **H 组断言（19 项）**，全部基于真实发送（非 mock）：
  - 语料先用后端分类器**离线复核**过（`from app.core.worker_intake import classify`）：
    「我想请假三天…」→ `LEAVE_APPROVER / matched=['请假'] / conf=0.825`；
    「帮我把这句话写得更正式一些：明天开会」→ `GENERAL / 无命中`。⇒ 正负向语料确实分属两侧。
  - `H2a–H2e` 推荐块出现 + 带三角 + 含「换「请假助手」」+ 理由 `识别为「请假审批数字人」` + 每行带「换他重答」；
  - `H2f` / `H4a` **两个负向**：数字人不具请假职责 / 问句不是请假 ⇒ 都**不**发表单；
  - `H3/H3a` 点名称即换人 + **换会话**（`convId=null`，顶部条「与「请假助手」对话中」）；
  - `H5a–H5c` 表单落在**对话坞内**（不跳转）、假种下拉 3 项来自后端（首项「年假」）、文档内恰好 1 份；
  - `H5d` **「不把当前对象推荐给自己」**：见下方「三条新纪律」第 2、3 条；
  - `H6` 带表单时三角几何仍成立（10 气泡）；`H7/H8` **跨形态 id 双向断言**（切回经典 0 份 / 经典自发放后 1 份）。

### 三条新纪律（写 H 组这类断言时照抄）

1. **跑之前先确认环境额度**。`wjj_xu` 的 `tenant_quota` 剩余会随 E2E 反复跑归零，
   表现为会话返回 `请求失败：今日免费额度已用完…` ⇒ `answered=false` ⇒ 收口函数不执行 ⇒
   **H2a–H2d 全红 + H3 TypeError 崩流程**，看着像功能回归。
   ⇒ 跑套件前先 `python scripts/reset_demo_quota.py --dry-run`，需要就补。
   另：`chk_answered()` 专门判「这轮到底有没有正文（且不是错误文案）」，命中时 detail 会写
   `【环境】…先修环境再看后面各条`，**看到这句就不要去翻业务代码**。
2. **追加型容器（对话流 / 日志 / 事件队列）的判据一律取「快照差分」**：
   发问前记 `gpre = 全部推荐块`，答后 `gpost`，被测集合 = `gpost[len(gpre):]`。
   只看「当前状态里没有它」**永远不能证明它没被生成**（旧块会一直留在页面上）。
3. **每条「不该出现」的断言都要配阳性对照**，否则退化成恒真：
   H5d 要求「本轮新块不含请假助手」的**同时**要求「更早的块里确实命中过请假助手」
   （证明这个问句本来就推得出它）。验证方式：突变 `oaWorkerHit` 的自排除条件为 `if(false && …)`
   → 重建 → **只有 H5d 报红（1 项）**，其余仍绿。

- 等待策略（上一轮固化，照抄）：
  - 回答收口要等一次 intent 调用才落地 ⇒ **正向断言一律等明确的 DOM 条件**
    （`wait_for_function` 等 `.bub.guide` / `#leaveForm` 计数增加），**不猜毫秒数**；
  - **负向断言没有可等的条件，只能给足窗口**（`settle_ms=4000`）——负向唯一的失败模式是「等太早」，
    等太早 = 假绿，等太久不会造成假红，所以窗口给宽是安全的。
  - `page.wait_for_function` 传字符串表达式时**不要用 `arg=`**（语义不稳），把计数直接内联进 JS。
  - `ask()` 量「正文」要取**本轮新增的第一个 `ai` 气泡**，不能取「最后一个 `ai` 气泡」——
    请假那轮的最后一个 `ai` 气泡是**表单**，等于把「有没有正文」问错了对象。
- 关联：`verify_closed_institution_surfaces.py` 27/0/1（同轮复跑，确认注销租户级联改动无回退）。

## 2026-09-29 新增验证件（用户端 OA 双形态 · 原 69 项）

- **`scripts/_e2e_oa.py`（入库）· 69 项全绿 / 0 失败**，Playwright + msedge headless，
  390×844 @2x，账号 `wjj_xu`（普通成员 ROLE_MEMBER）。21 张截图落 `scripts/_shot_oa/`（**已 gitignore**）。
  分段：**A** 经典形态回归（五 Tab + 横向溢出 0）· **B** 双形态切换与 localStorage 记忆（含刷新往返双向）·
  **C** OA 五主视图 + 导轨四面板互斥 + **C7 部门筛选器** + **C8 审批详情** + C5/C6 联系方式默认隐藏且不入本地存储 ·
  **D** 数字人→选择卡→数字员工清单→**原地对话坞（不跳经典 page-chat）** ·
  **E** 气泡三角几何（逐气泡比对「计算方向角 θ+90°」与实测 `--tail-angle`，**最大误差 0.004°**）
  + **E3 每个气泡都保留 `.tail` 节点**（流式写入曾把三角抹掉）· **F** 抽屉/定时任务/插件技能子页 + F3b 子页左键语义 ·
  **G2 全文档图标自洽**（37 个 `<use href="#i-*">` 唯一引用，解析不到符号的 = 0）+ **G1 console error 0**。
- **`scripts/_negtest_timers_field.py`（入库）**：负向测试，证明 F3a 断言**会红**。做法：把 `on` 改名 `enabled`
  复现旧缺陷后走 UI 重进页面触发重绘，基线绿 / 复现红。★ 首版判据读 `state.workers` ⇒ 复现态**仍然绿**
  （判据与渲染器同源）—— 已改为拿 `await API.workers()` 的接口真值比对。**详见 pitfalls 92。**
- **`scripts/_check_dto_fields.py`（入库的长期口径哨兵）**：按**真实响应**核对「渲染层实际读的字段」是否存在。
  已实测敏感（把期望字段 `on` 改成 `enabled` 立刻 `缺失=['enabled']` 报红）。
  ★ 必须先切到 OA 形态再采样：OA 的懒加载 `loadOaExtras` 才补齐 `conversations` 等集合，
  **留在经典形态采样会把「未加载」误判成「接口无数据」**（首版就误判过，报 0 条）。
- **运行**：`"C:/Users/刘尖尖/.workbuddy/binaries/python/envs/default/Scripts/python.exe" scripts/_e2e_oa.py`
  需先起：后端 8080 + 静态服务 5181（`BASE` 在脚本头部，默认 `http://127.0.0.1:5181/`）。
- **`scripts/_e2e_oa_approve.py`（入库，唯一会写库的 OA 套件）· 0 失败**：补验 `_e2e_oa.py` 覆盖不到的正向
  ——普通成员 `wjj_xu` 的「待我审批」恒为空，只能验负向「非该范围不出现决策按钮」；
  换审批人 `wjj_admin`（`ROLE_TENANT_ADMIN`+`ROLE_ORG_ADMIN`，实测 `state.canApprove=true`）三段独立取证：
  ① `wjj_xu` 调 `API.leaveSubmit` 造夹具（**事假 CASUAL：`quotaDaysPerYear=0`/`needProof=false`/`advanceDays=1`
  ⇒ 零额度成本**，不动年假那 4 天余额）② `wjj_admin` 在 **OA 形态**内 待我审批→详情（断言通过/驳回**出现**）
  →点通过→意见框确认 ③ 回申请人会话用 `API.workflowMine()` **独立读回** `status=APPROVED`。
  ★ 夹具收尾纪律：为取证另建的挂起单必须用**同一决策点** `commitApprovalDecision(id,'APPROVE',…)` 结掉，
  再用 `workflowTodo()` 复核剩余 0 —— 否则留下悬空待办。
  ★ 写脚本的坑：`login()` 里自己 `new_page()` 会把调用方的 page 留在「从未导航的空白页」⇒ `API is not defined`；
  **登录助手必须复用调用方传入的 page**。
- **未验项（诚实标注，勿当成已通过）**：① 知识库**文档列表**未验（该账号 `kbDocs` 为空，
  渲染分支靠静态核对 `DocView`/`KbService` 得来）；② OA 只覆盖普通成员 `wjj_xu` 与机构管理员 `wjj_admin` 两角色，
  部门负责人（`znsfb_ldr` 等）本机库已无 ⇒ 未覆盖。
- **本轮顺带发现（未修，登记 `known-gaps.md`）**：审批人「待我审批」把**同一张单显示两遍**
  ——`loadTodoApprovals()` 无去重地合并 `workflowTodo()` + `approvalList('todo')`，
  而请假链路会在两引擎登记同一 `orderId` ⇒ 同 id 两行 + 待办徽标双计。**共用经典加载器，两形态都有。**

## 收口技巧：判断「前端改动到底有没有部署上线」（避免假阴性，2026-09-29 实测踩到）

背景：改完管理端后想确认 `:8080` 服务的是不是新构建，**只 grep 主 chunk 会得出错误结论**。

- **坑 1 · 管理端按视图代码分割**：产物形如 `dist/assets/AdminView-CUEu7nqD.js`
  / `InstitutionView-CXrC1NYa.js`；`index-<hash>.js` **只是壳**。在壳里查视图内字串
  （`filterOptions` / `未归属机构` / `全部在册`）必然 0 命中 ⇒ 会误判「产物过期、改动没上」。
  **正确做法**：先在 `dist/assets/` 里按 `<View>-*.js` 找到**对应分包**，再在分包里查。
- **坑 2 · 同名中文串可能来自别的载体**：`组织与员工` 在主 chunk 命中 1 次，但那是
  **路由 `meta.title`**（`meta:{title:"组织与员工",allowRoutes:…}`），**不是菜单项**。
  命中数 ≥1 不等于「我改的那处生效」——必须看**命中上下文**再下结论（呼应铁律 #12：
  判据不得与被测对象同源；这里是判据选错了**载体**）。
- **坑 3 · 判新旧用 mtime，不要用提交时间**：本次 `dist` mtime 22:00、源文件 21:46–21:49
  ⇒ 产物**比源码新**（正常）；而 commit 时间 22:34 晚于两者，拿它判会得出反的结论。
- **一步到位的判据**：把服务端取的 JS 与本地 `dist` 同名文件做 **md5 比对**（本次一致），
  再在**对应分包**里查该改动的关键字 ⇒ 两条同时成立才算「已部署」。
- 附：`curl -o /tmp/x` 在本机 Git Bash 会因 Windows 路径解析写出 0 字节（`bytes=0` 是假象），
  用管道 `curl … | head -c N` 或显式写到仓库内相对路径再删。

## 2026-10-03 更新：新增「菜单/信息架构」哨兵 + 一条**跑不了**的老哨兵（桶 A 增补）

**新增（已入库，长期哨兵）**：`scripts/_verify_repo_menu_merge.py`（**19 项**）——
核「代码仓库并入开发项目、撤掉独立菜单」这件事。要点：
- 只读**侧栏容器 `.layout-menu` 的 `textContent`**（不是整页 body）：侧栏子菜单默认折叠，
  `inner_text()` 对不可见文本静默返回空 ⇒ 必须**先展开**再读，否则全体假红。
- 判「菜单项已撤」带**对照**（同组「成果沉淀」「项目管理」仍在、别组「系统参数」仍在），
  避免「整组菜单被删 / 页面没渲染」被当成通过。
- 含 **BR-01 负向对照**：业务项目详情**不得**有「代码仓库」页签，且**反向守卫**
  「业务项目页签数 ≥3」（否则白屏会假绿）。
- 切页签后再断言页签内容（详情页默认停在「概览」）。证据截图落 `logs/proof/`。

**⚠️ 跑不了的哨兵（桶 A 增补）**：`scripts/verify_v48_ui.py` **在本环境跑不了**，
  **且不是被 2026-10-03 的改动弄坏的**：账号绑 `znkj*` 租户
  （`SELECT COUNT(*) FROM sys_user WHERE username LIKE 'znkj%'` = **0**，同 5.5 的桶 A 成因），
  入口写死 dev `:5173`（现形态是 8080 单端口产物）。症状是**登录即 `用户名或密码错误`**。
  ⇒ 可跑的同类替代：`_verify_repo_menu_merge.py`(19) · `_e2e_pm_ui.py`(18) · `_check_menu_scroll.py`(28)。
  ⇒ **登录失败先查账号是否存在（桶 A），别先怀疑自己刚改的代码。**

**同日复跑（webroot 重建后，同一 bundle 覆盖 PM 页与仓库页）**：
  `_verify_repo_menu_merge` 19/19 · `_check_menu_scroll` 28/28 · `_check_pm_guards` 12/12 ·
  `_smoke_pm` 15/15(+M7 SKIP) · `_e2e_pm_ui` 18/18 ·
  `_e2e_pm_simulated_project --clean` 33 PASS/0 FAIL/1 KNOWN-BUG(B1)。
  跨套件互证：`_e2e_pm_ui` 的侧栏清单里已无「项目与仓库」、有「仓库配置」。

**用真实浏览器驱动 H5（2026-10-11 实操补充）**：把后端当静态宿主即可 —— **无需另起静态服务**：
  `http://127.0.0.1:8080/aios/h5/`（管理端 `/aios/web/`，同一端口三块，见 `runtime-env.md §2`）。
  登录可**跳过 UI**：先 `POST /api/v1/auth/login` 拿 token，再
  `localStorage.setItem('aios_session', JSON.stringify({token, user}))` 后 `reload()`，
  然后 `document.body.classList.add('auth'); oaState.mode='oa'; oaBoot();`。
  ⚠️ **`oaSend` / `oaGo` / `renderWorkers` 没有挂到 `window`**（只有 `oaBoot` `oaSetMode` `oaLayoutTails`
  `oaState` `oaMaybeProjectAction` `oaEnterProject`），所以必须用**真实交互**：
  发消息 = `fill('#oaInput', ...)` + `click('#oaSendBtn')`；
  进数字员工视图 = `click('#oaRobot')` → `click('.sheet-opt[data-target="workers"]')`。
  用 `window.oaSend()` 会被 `try/catch` 静默吞掉，现象是「脚本没报错但什么都没发生」（我因此白跑一轮）。
  判据取 `#oaDockList .bub` 的 `innerText`；隐藏视图的 `innerText` 为空串，**要读卡片就先把视图切过去**。

## 2026-10-11 增补：两个新哨兵入 `_run_all_regression.sh`

- **`scripts/_check_boot_jar_fat.py`（12 项）** —— 可执行产物哨兵：`aios-boot` 必须是**胖 jar**。
  起因是本轮真踩到「可执行 jar 被换成瘦 jar ⇒ 运行中的实例一律 500」（§八）。
  J1 合法 zip · J2 `BOOT-INF/lib` 内嵌 jar ≥ 50 · J3/J3b MANIFEST 可执行 · J4 入口类进包 ·
  J5 五个模块内嵌且非空（含**定点回归** J6：故障类 `RunCreatedResponse` 能在内嵌 `aios-chat` jar 里解析）·
  **N1/N2 负向对照**（合成瘦 jar / `repackage` 前的 `.original` 必须被判「不是胖 jar」）。
  跑前判据：`python scripts/_check_boot_jar_fat.py`，期望 **12 通过 / 0 失败**。

- **`scripts/_verify_oa_intent_e2e.py`（11 项）** —— **用户真打一句话 → 分类器 → 真窗口** 的端到端哨兵，
  堵的是一条**真实覆盖缺口**：`_verify_oa_action_popup.py` 只用 `page.evaluate(...)` **手工构造 intent**、
  且跑在 `file://` + 打桩 `API.req` 上，证明不了「真语句 → `await API.workerIntent(q)`（POST `/v1/workers/intent`，
  agent `:8000` 真分类器）→ `oaMaybeProjectAction` → 真窗口 → 真拉 `GET /v1/pm/projects/{id}/docs/tree`」这条链。
  **前置**：本地静态 `:5181` + 后端 `:8080` + agent `:8000` 都要在线；
  账号**必须可见至少 1 个项目**（`UPLOAD_FILE`/`REPORT_EXPENSE` 都要求先进入项目）。
  ⚠️ **账号坑（已实测）**：首版用 `wjj_xu`（`_e2e_oa.py` 同款）当时**可见项目数=0**
  ⇒ 脚本会**诚实地 SKIP + 非 0**（不伪装 PASS），但「覆盖缺口已堵」是**假的**。
  已改用 fixture 成员 **`fagai_li`**（T1008 两项目成员，fixture 与 `_verify_h5_pm_contacts.py` 同源）
  ⇒ 实测 **11 通过 / 0 失败 / 0 SKIP**。断言全部回到事实源头（`window.oaState.currentProject` 为真值源，
  不读界面文案；文件夹契约看 `#upFolder` 的 `options>=1` 且选中 `value` 非空）。
  I3 是负向对照：「请简单介绍一下你能做什么」全程不得出现任何 `.notif-mask`。
  无可见项目 / 分类器离线 ⇒ **SKIP + 非 0**，不伪装 PASS。

- **`scripts/_run_all_regression.sh` 两处收口（2026-10-11）**：
  1. **除名 5 条「幽灵条目」**：`SMOKE_v48.py` · `check_org_structure_render.py` · `h5_v33_render.py` ·
     `admin_v39_todo_badge.py` · `admin_v34_review_render.py`。它们早在 **2026-09-20** 的
     `f370fdd chore(repo): 仓库清理` 里就作为「一次性诊断/渲染校验脚本」被删（备份在项目外
     `%TEMP%/aios-cleanup-backup-20260920/scripts/`），**但当时没同步改本清单** ⇒ 此后每次矩阵
     都为这 5 条凭空产出 `exit=2 can't open file`。**清单 46 → 41**；
     非零 28 → 23（5 条纯噪声消失）。⚠️ 它们依赖早已移除的 **tenant 9** 与 `:5173` 管理端 shell
     ⇒ 即便还原也只会再加 5 条假红，故选择「除名」而非「还原」。
  2. **新增 preflight 闸门**：清单里列了、`scripts/` 下没有 ⇒ **跑前 `exit 2` 大声报错**，
     不再让幽灵条目静默制造假红（负向对照已验：注入一个不存在的套件 → exit=2 且在任何套件开跑前中止）。
  3. 顺带更正 `_check_kpi_cards.py` 上方的**过期注释**：原写「四张浮动卡的三角必须指向数字人」，
     而脚本实际断言的是「**卡内不得有任何尾巴**」（2026-09-29 口径变更）—— 注释与断言相反（铁律 1）。
  判据：`_run_all_regression.sh` 现在 **41 套件、全部在磁盘上**。

- **表单闭环新增两套（2026-10-17，`docs/54`）**：
  - **`scripts/_verify_form_confirm.py`（28 条）**：`file://` 载 `user-client/index.html` + `page.route` 打桩 submit，**不需要后端**。
    断言两段式提交（点「提交」时 `.lf-confirm` 出现且 **submit 计数=0**；「确认提交」后=1 且请求体逐键一致）、
    「返回修改」零请求、汇总回显中文名（C2b：`annual`→「年假」且**不含**裸值）、
    负向对照 C2c（不在 options 里的值要原样显示，**不能吞成「—」**）、
    规则 40090 选项回填（C5 点选项后第二次提交 `leave_type=annual`）、C6（options 空 → 0 个按钮）。
  - **`scripts/_check_form_contract.py`（8 条）**：跨 Java/Python/H5 **键名**对齐，**必须用 `agent/.venv` 的 python**（要 pydantic，托管 python 没装）。
    钉 `@JsonProperty("available_forms")` == `RunRequest.available_forms` == 提示词注入；
    K2 负向：驼峰 `availableForms` 解析后必为 `None`（键名写错就真收不到）；K5：H5 读的键 ⊆ Java 输出的键。
    **已做变异验证**（改 `contracts.py` 字段名 → K1/K2/K3/K4 立即红，还原后逐字节一致）。
    ⚠️ 教训：三层各测各的时，**键名可以不一致而测试全绿** —— 这类跨层字段必须有「同一字符串比对」的哨兵。

- **`scripts/_verify_form_autocall_live.py`（5 条，真实 LLM）** —— 2026-10-17 新增，**唯一能回答「数字人会不会自己请求表单」的哨兵**。
  前面两套表单哨兵都**伪造 need_form 帧**，只证明「帧到了前端怎么渲染」；本套登录 → 建会话 → 发 run → 读**真实 SSE**。
  判据：P1 「办公用品报销」必须出现 `need_form`；P2 `form_code/fields/title` 齐全；P3 `reason` 非空；
  N1 寒暄「你好」**不得**触发表单（负向对照，防恒真）。
  `--worker-id <id>` 可测绑定数字人的会话（用户真实路径）。前置：`:8080` + `:8000` 在线；会自建并删除临时会话。
  ⚠️ **跑之前先确认 `agent/.env` 有 `AIOS_HITL=true`**，并在 `logs/agent.log` 里看 `tools=` 是否为 **9**
  （7 业务 + ask_user + request_form；为 7 说明内置工具没注入，本套必红）。



## 5.9 企微 / 连接器相关套件现状（2026-10-30 旧通道**删码**后的最终态）

旧的两条企微通道（`wechat_work` / `wecom_group`）已于 2026-10-30 物理删除（docs/64 §9.7），
围绕它们的 3 个套件随之删除。**下表是删码后逐个实跑的结果**。

| 套件 | 项数 | 前置 | 备注 |
|---|---|---|---|
| `_verify_wecom_cli.py` | **18** | Java:8080 + hub:8099 + 已 trust + 一份**已授权目录**（`AIOS_WECOM_CLI_SHARED_PROFILE`，用于复制成 fixture） | 扫码端到端：目录即身份 / QR 四端点 / manifest 闸门 / 真 MCP 调 5 工具 / 断开收回 / 收尾重绑。**S6 未扫码必须 false · S6b 未扫码 bind 必被拒 · S6c 落凭据后转 true · S16 删图后必须能重出图** |
| `_verify_oa_qr_modal.py` | **13** | 无后端（file:// + 打桩，需 playwright） | 二维码弹层：出图 / 白底 / 轮询 / bind 定成败 / 失败不关 / 关弹层停轮询。**Q3b 真下载出 PNG · Q4b authorized 恒 false ⇒ bind 零调用** |
| `_verify_connectors.py` | **25** | Java:8080 + 本机 mysql（C10b 第二源读库） | C1 期望 `['qq_mail','wecom_cli']`；C9a/C9b 已下线 code 必须 **404 不存在**；C10a 回调匿名 401 / C10b 带 token 404；C15/C15b 工具目录 |
| `_verify_connectors_registry.py` | **15** | 无后端（自起 uvicorn，mock 身份） | 主体换成运行期登记的 `provider=vault`；S13 明文扫描在清除之前跑并先解出真值 |
| `_verify_mcp_registry.py` | **14** | Java:8080 + hub:8099 + mysql | M1 期望 retired=0；M1b 保留行+不可信+无工具；M13 反向断言 hub 无残留 |
| `_verify_kb_nonheritage.py` | **23** | Java:8080 + Python312(pymysql/openpyxl) | 240 行真表 → 切片/摘要/聚合/参考块（docs/74） |
| `_verify_kb_grade_sheet.py` | **31** | Java:8080 + Python312 | 真实 PDF 成绩单 id=249：解析 8 / 切片 6 / 检索 3 / 聚合 6 / 参考块 3（docs/75） |
| `_verify_kb_grade_enum.py` | **19** | Java:8080 + agent:8000 | 枚举类：切片 8（总数/正文块/汇总整表/明细 20 行）+ 分页 8（50+12=62 不重不漏、sheet 切表）+ 端到端 3（回答里 62 行课程）（docs/76） |
| `_verify_kb_grade_answer.py` | **5** | Java:8080 + agent:8000 | **端到端问答**：回答里必须出现 2.69 / 80.26 / 134，且不是「未取得」（LLM 非确定，只断言数字与拒答） |
| `_verify_mcp_hub.py` | 全通过 | hub:8099 | 真 MCP 客户端连 `/mcp/wecom_cli`（5 工具，required 逐字对齐） |
| `_verify_connector_state_sync.py` | **7** | Java + 服务令牌 | 主体 wecom_cli（验同源机制，与主体无关） |
| `_verify_connector_tenant_config.py` | **8** | Java + hub | **整体换主体**：验「不需要管理员配凭据」的形态（清单空 / 视图拒绝 / PUT 不静默成功 / 已下线 404） |
| `_verify_agent_mcp_wiring.py` | **6** | 本地桩 MCP :8098 | 与连接器无关 |
| `_verify_agent_textual_toolcall.py` | **12** | agent/.venv + Java:8080（E 段真跑一轮） | 伪调用兜底：U 段用**库里真实坏样本**单测解析器 + 4 种不该救；E 段不变量「正文写出的调用必须都真执行过」 |
| `_verify_oa_connector_ui.py` / `_verify_oa_mcp_panel.py` | **17 / 19** | 无后端（打桩） | 桩数据第二张卡已换成 `wecom_cli` |
| `_verify_h5_oa_5fix.py` | **15** | Java:8080（H5 由 `/aios/h5/` 提供）+ agent:8000 | H5/OA 五项：P1 新任务落人（真接口 + 真员工；含「不乱派」反向）· P1b 选完人原句回填 · P2 我的四统计跳转（collab 导轨要对）· P3 日程 datetime-local + 倒挂拦下 · P4 模块 9 组 43 卡无空组 · P5 键盘收底栏（body.kb-on）。脚本自己 abort `POST .../runs`，白名单只放 `/asr/status` 401（docs/77） |
| `_verify_h5_inputbar.py` | **53** | 无后端（自起静态站 + 打桩，需 playwright） | 语音手势/输入栏 + 2026-10-30 四项交互：**6 组**输入框自增高 · **7 组**气泡内停止（真点、真 cancel）· **8 组**滚动渐隐（离底判据）· **3(OA) 组**「＋」浮层与连接器开关（开关真值=status/断开先确认） |
| ~~`_verify_wecom_dual_mode_p0.py`~~ / ~~`_verify_wecom_group.py`~~ | 已删（24 / 7） | — | 被测能力本身被删，无法换主体；覆盖损失已在 docs/64 §9.7.3 记账 |

**纪律**：连接器下线后，围绕它写的套件**不许直接删或跳过**——
能换主体就换（state_sync→wecom_cli、tenant_config→「无需配置」形态、registry→provider=vault），
换不了才删，且**必须在 docs 里记账覆盖损失**（本次：24+7 项随能力消失）。

## 5.6 2026-11-06 评审 11 项后的回归面（可直接照跑）

**一、修复自带单测（全绿，秒级）**
`agent/tests/test_mcp_tool_errors.py` 8 · `agent/tests/test_kb_query_variants.py` 9 ·
`McpRegistrySyncToolsTest` 4 · `ConnectorConnectionServiceTest` 3 · `KbTableQueryPagingTest` 11 ·
`KeywordScorerTest` 10 · `GradeSheetExtractorTest` 6 · `AsrControllerTest` 5；`agent` 全量 **369 passed**。

**二、近两天功能域（对现库，逐条已跑）**
`_verify_h5_oa_5fix` **15/15** · `e2e_p0a_worker_intake` **41/41** · `_verify_kb_grade_sheet` **31/31** ·
`_verify_kb_grade_enum` **19/19** · `_verify_kb_grade_answer` **5/5** · `_verify_kb_nonheritage` **23/23** ·
`_verify_connector_state_sync` **7/7** · `_verify_mcp_registry` **14/14** · `_verify_mcp_e2e` **11/11**（需 agent/.venv）·
`e2e_worker_schedule_exec` **17/18** · `_verify_project_isolation` **24/25+1skip**（需改口令，见下）。
截图归档：`docs/assets/regression-2026-11-06/`（`_shot_regression_1106.py` 采 5 张，其余来自 `_shot_oa5/`）。

**三、跑这一轮踩到的三条环境前提（缺一个就假红）**
1. 后端必须带 `--aios.web.h5-dir=D:/aios/user-client`（否则 `/aios/h5/` 404，H5 套件全卡在 `#oaRoot`）。
2. `mcp-hub` 必须 `WECOM_MOCK=1` + `WECOM_CONNECTOR_KEY` 起（否则 `/health` 503 `init_failed` ⇒ M13 红）。
3. `_verify_mcp_e2e` 要用 `agent/.venv/Scripts/python.exe`（System Python 没有 `langchain_mcp_adapters`）。

**四、两条已定性的「非回归」，别当红修**
- `_verify_project_isolation` **G4**：读的 `user-client/_oa_app.js` **已不存在**（H5 合并为单文件 `index.html`）
  ⇒ `appjs=""` 必失败；产物里 `projectConvWorker` 9 处、禁止的无条件复用 0 次 ⇒ 语义成立。
  该套件还用 `dsj_admin/User@123` 登录，**真实口令已漂成 `Admin@123`**（查库 `sys_user` 有该账号）。
  跑法：临时副本改口令（原套件不动），得 24/25 + 1 skip。
- `e2e_worker_schedule_exec` **18 项里的探针那条**：agent 的 `/internal/v1/*` 已强制服务令牌，探针没带票 ⇒ 401，
  不是「agent 跑在 h11」。前提用进程命令行独立确认（`--http httptools`）。**别为了让这条变绿去放宽它。**

## `_verify_h5_conv_menu.py`（28 项，2026-11-06 起）

「最近」会话列表：标题=问题总结 / 续聊 / 长按四项（置顶·重命名·查找·删除）+ 空壳会话不入口径。
前置：后端 :8080 带 `--aios.web.h5-dir=D:/aios/user-client`；agent :8000（发 run 只为触发首轮标题，不等回答）。
分段：T 系（接口）T1/T2/T3/T4/T5/T6/T7/T8；U 系（浏览器）U0/U0b/U0c/U1~U5/U6/U7。
截图落 `docs/assets/regression-2026-11-06/20~26`。
自纠记录：T7b 曾用「默认列表第一页还在不在」判「没被删」⇒ 假红，见 pitfalls 88。

## `_verify_handler_confirm.py`（21 项，2026-11-06 起，docs/80）

负责人确认环节：输入栏固定入口已删 / 发起后可选「默认负责人」或「指定负责人（多选，依次审批）」/ 回执含 handlers+dataFlow。
前置：后端 :8080 带 `--aios.web.h5-dir=D:/aios/user-client`；Python312（要 pymysql，清理段直接改 `leave_balance`）。
分段：**A** 接口·请假 A1 / A1b / A2 / A2b / A2c / A3 / A4 / A5 / A6 / A7（默认口径、指定两人顺序、指定人 seq 小于配置流、自审 400、非在职 400、重复去重、字段完整性）；
**B1** 表单链 `notice_publish`（APPROVAL 类）同口径；**U** 浏览器 U1 / U2 / U2b / U3 / U4 / U4b / U5 / U5b / U6 / U7（入口已消失、核对面板、两选项默认选 DEFAULT、未选人拦截且零请求、选 2 人 chips 带序号且真 body 带 `assigneeUserIds`、回执渲染）。
截图落 `docs/assets/regression-2026-11-06/30~34`。
★ 造数据必须用 `quotaDaysPerYear=0` 的假种（CASUAL），否则每跑一次压 1 天 `pending_days` 把额度跑满 ⇒ 见 pitfalls 91。
★ 请假提交路径是 `/v1/leave/requests`（**不在** `workflow` 前缀下）⇒ 见 pitfalls 90。

## `_verify_worker_suggest.py`（16 项，2026-11-06 起，docs/82）

越界建议：当前数字人说「超出我的职责」时，把一句话变成**可点跳转**（不是只剩文案）。
前置：后端 :8080 带 `--aios.web.h5-dir=D:/aios/user-client`；`agent/.venv` 的 python（有 playwright）；agent **不必在线**（SSE 打桩）。
分段：**P** 前置（523 请假助手 / 1314 文档管理数字人都在位）· **A** 越界+点名真人 ⇒ 直达卡
（A1 卡片点名 / A2 只一张不叠关键词推荐 / A2b 会话已建 / A2c 改绑前库里是 523 / A3 真发 `POST …/handoff` /
**A4 回库核 `worker_id` 123→1314** / A4b 没新建会话 / A5 原问题原样重发且同一会话 / A6 顶部已切人）·
**B** 越界但名字库里不存在（截图原文「文档解读数字员工」是模型编的）⇒ 挑人卡
（B0 新对话清旧卡 / B1 卡文案 / B2 点「去看看」进 `#v-workers` / B3 选人后原问句自动回填）· **C1** 无 JS 异常。
截图落 `docs/assets/regression-2026-11-06/40~43`。
★ **两层证据分工**：判定逻辑（该不该给卡、给谁）在 `RunServiceSuggestWorkerTest` **11 例纯函数**里；
本套件只验**前端契约 + 真改绑**（handoff 请求、库里的 `worker_id`、原问题重发全走真后端）。
★ 会话 id 取自**请求 URL**（`oaState` 虽挂在 window，但被测状态不要拿来当判据 —— 见铁律 14）。
★ 等待必须用 `pg.wait_for_timeout` 轮询，**不能用 `time.sleep`** ⇒ 见 pitfalls 97（本次差点误判成「重发没触发」）。


## `_verify_form_order_stop_fields.py`（19 项，2026-11-06 起，docs/83–84）

三件事：**表单先于换人** / **填表无法停止** / **内部字段外露**。
前置：后端 :8080（H5 在 `/aios/h5/`）；`agent/.venv` 的 python；agent 不必在线（SSE 打桩），
字段定义取真实 `GET /v1/forms/leave_request`（不手搓 schema）。
分段：**S** 起手在 1314 文档管理数字人说「我要请假」⇒ S1 用 `MutationObserver` 记录
「表单出现那一刻 `.oa-who` 是谁」/ S2 已切人 / S3 同句自动重发 / **S4 回库核 `worker_id=523`** /
S5 转对人才出表 / S6 字段名是人话 / **S7 同时只有一张卡**（防经典卡与后端卡并存）·
**F** 核对面板（F1/F3 纯函数 + 真实面板双证，无 `假种/请假天数/证明材料/leave_type`）·
**T** 停止（T1 卡片收起 + `S.busy=false` + 停止键已摘 + 输入框可用；T2 真发 `/runs/{id}/cancel`）· C1 无 JS 异常。
★ 判据避坑：**别拿「发送键可见」判输入栏可用** —— 它本就随输入框有无文字显隐（空值是话筒）。
★ 停止后要断言「**没有**补发经典请假卡」的现场：截图 `docs/assets/regression-2026-11-06/52-form-stopped.png`。


## `_verify_leave_form_real_chain.py`（12 项，2026-11-06 起，docs/85）

验「后端 need_form 卡提交的请假**真的走进请假业务链**」：建 `leave_request` 行、
占在途额度、天数由后端按 WORKDAY 算、审批单号三处一致。
前置：后端 :8080；`agent/.venv` 的 python；**agent 不必在线**（纯接口 + 回库）。
分段：**P0** 找可用额度 ≥3 天的假种（COMP）· **P1** `POST /forms/leave_request/submit` ·
**P2a** 天数 == 工作日数（区间选「周四~下周一」⇒ 工作日 3 / 自然日 5，且提交时故意传 `days=99`，三值必须互不相同）·
**P2b** 回执带 `leaveRequestId`+`approvalOrderId` · **P3** 回库核 `leave_request` 行 / 天数 / `order_id` ·
**P4** `form_submission` APPROVING 且同单号 · **P5** pending `+N`、可用 `−N` · **P6** 幽灵码 `PERSONAL` 被拒 ·
**P7** 缺必填按中文名报错 · **P8** 撤销后 pending 归零（反向证明额度真被占过）。
★ 工作日数由**脚本自己按日历算**，不采信接口/DB 的输出（避免自证）。
★ 跑完自动 `cancel` 释放额度，并删掉本次 `run_id like 'e2e-leave-chain%'` 的 `form_submission`。
★ 会留下 `leave_request` 的 CANCELED 行（真实撤销记录，属正常）。

## `_verify_leave_form_split.py`（15 项，2026-11-06 起，docs/80·85）

验「对话里说请假 ⇒ 渲染的是**后端表单库定义**，字段不漂移、负责人单独一步、不挤在一张表里」。
三方对照：页面 / 接口 / `form_template.schema_json`，互不同源。**不打 SSE 桩**（要走真实链路，需 agent 在线）。
分段：V1 出的是 `.leave-form[data-code]` 而非自造字段卡 · V2/V2b 接口字段 == DB 定义 ·
**V2d 接口字段顺序 == required 业务顺序**（不能拿接口自己的顺序反筛自己）· **V2c 页面字段名 == 接口字段名 − 系统派生字段**（有序）·
**V2c'' `system=true` 的字段页面无控件** · V2c' 不再出现「假种」· V4/V5 无负责人字段 + 假种是下拉 ·
V6/V6b 负责人环节独立弹层且是选择器 · V7 取消负责人不发提交 · V8 无 JS 异常。
★ 2026-11-06 判据升级过两次：先「label → 字段名+顺序」，再加「去掉 x-system 字段再比」。

## `_verify_agent_loop_delivery.py`（20 项，2026-11-06 起，docs/86）

验「帮我写一份周报」不再只给导语。A 段 8 项不消耗额度：判别力证明（把库里现场旧导语
`chat_message#2966` 原文喂 `assess_delivery` 必须判红）、交付意图识别、确定性路由、
补齐轮上下文、活体系统提示词、聚合素材块、诚实兜底。B 段 12 项走 `:8080` 真机全链路：
SSE `message.completed` + delta 拼接同源 + **回库核 `chat_message.content`**（pymysql，
见坑 108）+ 正文 ≥140 字 / 成稿结构 / **三要素齐全** / 无「待续」类收尾 / 周报实体内容 /
判绿 / 引用卡与落库 / `agent_run.status`。
★ 默认 deepseek 余额耗尽（`402 Insufficient Balance`）时用 `--model dashscope`（qwen-plus），
只作用于本轮 run，不改全局配置；脚本会逻辑删除测试会话。
★ 判据解析坑见 106/107；跑法 `agent/.venv/Scripts/python.exe scripts/_verify_agent_loop_delivery.py --model dashscope`。

## `_verify_error_reporting.py`（22 项，2026-11-07 起，docs/87）

验「错误编号 / 分类 / 不外发原文 / 暂停帧排版」。A 段 17 项不消耗额度：码表、
402→余额不足、404 双措辞→模型下线（判别力，坑 112）、401/429/408/503 零回归、
所有兜底载荷带编号、suggestion 与 errorId 同值、默认文案不空口承诺编号、
异常按类型分类、`_describe_upstream` 不外发 request_id、facade 不再用 `getattr(exc,"trace_id")`,
resume 段不再引用未定义 `req`、check 端点不拼 `resp.text`、H5 三个新码 /
AGENT_STREAM_ERROR 屏蔽原文 / 两形态暂停帧即时排版 / formatAnswer 仍在。
B 段 5 项真机：agent 健康、resume 非空 SSE 且带编号、管理端三通道校验、
「请假」暂停帧与 `WAITING_INPUT` 回库一致、「安康的汉水长歌怎么样？」成稿且
delta / 完成帧 / 落库三者同源（含真实换行）。
★ 跑法 `agent/.venv/Scripts/python.exe scripts/_verify_error_reporting.py`；
`--static-only` 只跑 A 段。额度耗尽时 B4/B5 如实 SKIP（坑 108 回库须用 pymysql）。

## 2026-11-21 新增验证件（非遗按租户接入，docs/93）

- **`mcp-hub/_verify_scfy_access_gate.py`（hub 自包含，28 项 PASS，`RESULT: ALL PASS`，日志 `_result.txt`）** ——
  本地起 HTTP stub 同时扮 Java 接入校验端点与非遗 `/show/*` 上游，不需要真 Java/hub/外网，
  直接调 `scfy.server` 工具函数。T1 回滚开关关闭无 token 也放行 · T2 无 token 被拒且未发非遗 GET ·
  T3 未接入租户被拒且回带 reason · T4 已接入 + 租户 baseUrl 覆盖放行 · T5 Java 不可达 fail-closed
  且文案明确「接入授权环节异常，不是上游接口返回错误」（不误报数据源故障）· T6 两次调用各自实时回源 ·
  T7 69 工具注册完整且 `ctx` 不进 `inputSchema` · T8 校验响应异常也 fail-closed ·
  T9 deny 未缓存（启用后立即放行）· T10 allow 未缓存（停用后立即被拒）。
  ★ 首版假红两条都是**测试自身缺陷**：stub 判 `startswith("/show/")`，真实 URL 是 `/scfy/show/...`
  或 `/tenant/show/...` ⇒ 改 `"/show/" in self.path`；hub 文案含「这不代表非遗数据源故障」，
  断言抓「数据源故障」四字误判 ⇒ 文案改写为明确指向授权环节。
- **`scripts/_verify_scfy_tenant_access.py`（真机端到端，28 项 PASS，`RESULT: ALL PASS`，日志 `_result.txt`）** ——
  真 Java（Flyway V115 + MySQL）+ 真 hub :8099 + 真登录 JWT + 真 MCP Streamable HTTP + 真非遗公网接口。
  覆盖 docs/92：A1 停用后 manifest/直调双通道被拒 · A2 启用后立即恢复 · A3 基线可见且能调真数据 ·
  A4 未接入租户 B 被拒而同刻租户 A 仍可见（隔离）+ B 自行启用后立即可见 · A5 机构白名单 ·
  A6 用户白名单 · A7 审计按 tenant=0 落库（rows=8）且 B 被拒也按 tenant=2 留痕（rows=1）·
  A10 判别力（停用即原 A3 转 FAIL）· A11 既有连接器工具数不变 · S1 check 端点匿名 401 ·
  R1/R2 现场恢复。
  ★ 两条口径坑：`dsj_admin` 本机口令是 **`Admin@123`**（500 用户名或密码错误时先查库确认，别照抄文档）；
  A11 判据要用 **hub `/health` 工具数对照**（`wecom_cli=25 / qq_mail=6 / scfy=69`），
  不能去 manifest 里找 `qq_mail`/`wecom_cli` —— 那两个本就要求用户 CONNECTED，admin 从未连接。
  ★ A7 原断言 `"scfy" not in audit` 几乎恒真 ⇒ 新增 `_count_sql()` 精确查
  `mcp_tool_audit WHERE server_code='scfy' AND tenant_id=...` 行数，判别力才成立。
- 回归面：agent 全量 **414 passed** · `scripts/_check_answer_table_render.js` `[STATUS] PASS` ·
  管理端 `pnpm typecheck` `TSC_EXIT=0` + `vite build` `BUILD_EXIT=0`（产物同步 webroot `REF_OK=True`）·
  用户端内联 JS `scripts=2 ok=2 bad=0`。

## 回答前思路预览（2026-11-27）
- `scripts/_verify_think_before_answer.py`：**10/10 PASS**（OA 5 + 经典 5）。
  前置：Java :8080 / agent :8000 / hub :8099 / H5 :5181 同时在线；admin/Admin@123。
  判据：T1 思路块三角度 · T2 真实模型名（页面内包装 `thinkSetModel` 同步留痕，规避同帧移除）
  · T3 正文到达思路块消失 · T3b 正文非空 · T4 模板文字不泄漏。
  经典形态须先点 `.tab[data-page="page-chat"]` 才可见 `#chatInput`。
  截图 `docs/screenshots/think-before-answer-2026-11-27/`。

## 词元单价修正（2026-11-27）
- agent 全量 **418 passed**（含 `test_mcp_tool_intent_filter.py` 4 项）；
  后端 `aios-resource` + `aios-chat` `-am test` **98 tests** 通过；
  管理端 `pnpm typecheck` `TSC_EXIT=0`、`pnpm build` 成功并同步 webroot。
- 真机口径：非遗问答 agent 日志 `tools=93→33`（`keep=scfy/scfy:project`）；
  SSE usage `prompt=28556 / cache_hit=14080 / cache_miss=14476 / completion=327`；
  `token_ledger.amount_yuan=0.032131`、`price_source=MODEL`。
  `GET /prices/default` 返回 2/8/0.04（元/百万）；`PUT /admin/model-prices/1` 同值更新成功。

## 已校验模型置顶（2026-11-27）
- `scripts/_verify_verified_model_first.py`：**12/12 PASS**。前置 Java :8080（V117 迁移）+
  agent :8000 + H5 :5181；管理端 `admin/Admin@123` 仅用于校验/读列表，
  真 run 必须用有额度的 `zhangsan/User@123`。
- 判据：A0 至少一个启用模型校验通过 · A1 `lastCheckOk/lastCheckAt` 落库 ·
  A2 管理端列表已校验优先 · B1 用户端目录已校验全排未校验前 · B1b 目标模型标记 `verified` ·
  B2 H5 首组「已校验平台模型」 · B2b/c/d 目标行可见+徽标+首位 ·
  B3 点击后 `aios_model` 与顶栏 chip 同步 · C0 run 创建成功 · C1 SSE `run.started.model`
  等于配置 `modelName`。截图 `docs/screenshots/verified-model-first-2026-11-27/`。
- 本轮真机：`dashscope` 校验 533ms，`deepseek` 标「校验未通过」，`minimax` 未校验；
  `run.started.model=qwen-plus`，与 `model_config.model_name` 一致。

## 新增模型表单（2026-11-27）
- `scripts/_verify_add_model_form.py`：**13/13 PASS**。前置 Java :8080 + 管理端 dev :5173，
  admin/Admin@123；用 pymysql 直查 `model_config.api_key`。
- 判据：A1 默认厂商带出 Base URL/模型/标识/名称/环境变量 · A2 切厂商刷新四项+清旧 Key+
  候选列表随厂商变 · B1/B2 两类必填错误 · C0 新行出现 · C1 接口只回掩码且 source=DB ·
  C1b 响应无明文 · C2 DB 里 `ENC1:` 密文且 Base URL/modelName 正确 · C3 重复 key code=400。
- 截图 `docs/screenshots/add-model-form-2026-11-27/`；测试模型脚本末尾自动删除恢复现场。

## 生成失败保留思路 + 上游重试哨兵（2026-11-27）
- `scripts/_verify_think_on_error.py`：**6/6 PASS**。前置 Java :8080 + H5 :5181；
  真实 H5 + 真实建 run，route 拦截 SSE 注入 `error` 帧。
  判据：OA/经典各验 T1 `.think.failed` 标题「分析已完成，但本次生成中断」·
  T2 三角度原文未被覆盖 · T2b 错误原因独立行。截图 `docs/screenshots/think-on-error-2026-11-27/`。
- `scripts/_check_model_upstream_retry.py`：**28/28 PASS**（纯本地桩，不花 token）。
  R1 500,500,200 重试成功 · R2 持久 500 试满 3 次 · R3 401 只 1 次 ·
  R4 中途断流不重试 · R5 HTTP200+base_resp 错误 · R6 文案可读 · R7 次数可配 ·
  **R8 新增：429+suspended 只 1 次且码为 MODEL_BALANCE_INSUFFICIENT** ·
  S1 静态契约（统一载荷整包外发、原始串只进日志、无 `detail`）。
- `agent/.venv/Scripts/python.exe -m pytest agent/tests/test_error_reporting.py -q`：10 passed。
- 速度口径：非遗问题工具定义 `92→32`（keep=scfy/scfy:project），有效模型 dashscope 约 7.3s；
  47.4s 那条是旧会话 `model_ref=minimax` 的失效路由，agent 重启后已回落。

## 模型配置全预设化 + 历史无回答（2026-11-27 收口）
- `scripts/_verify_add_model_form.py`：**26/26 PASS**（原 13 项扩到 26，实测数）。
  前置 Java :8080 + 管理端 dev :5173，admin/Admin@123；pymysql 直查 `model_config.api_key`。
  判据：A1/A1b 五项都是 combobox · A2 候选 ≥8 · A3 六个数值下拉 + A3b 3 个 radio-group ·
  **A4 无独立文本框（按来源判，不按 readonly 属性）** · **A4b 手输不生效（值不变 + 关掉清空）** ·
  B1 默认厂商带出五项 · B2/B2b 切厂商联动 · B3/B3b 火山方舟地址+`ARK_API_KEY`+豆包候选 ·
  B4 清旧 Key · C1-C4 加密落库/只回掩码/判重 · D1 自建网关可手输模型名 · D2 云厂商仍不能手输。
- `scripts/_verify_h5_model_form_preset.py`：**8/8 PASS**。前置 Java :8080 + H5 :5181，
  `zhangsan/User@123`。判据：H1 高级参数内无文本输入框 · H2 地址下拉含自建网关候选 ·
  H3 模型候选来自当前供应商 · H4 切 Kimi 后地址/模型联动且无旧厂家模型 ·
  H4b 私有部署(custom)可手输模型名、切回云厂商又变纯下拉 · H5 五个调优项都是下拉 ·
  H6 档位真落库（temp 0.70 / topP 0.900 / 2048 / 60 / 3）· H6b 密钥加密。
  末尾按 `name` 查回 id 删除，恢复现场。
- `scripts/_verify_history_no_answer.py`：**4/4 PASS**（历史「只有提问没有回答」提示）。
- `scripts/_e2e_model_account.py`：**46/46 PASS**——但**必须先确认作者与邀请者额度都有余量**
  （坑 126），否则前 6 项会因准入闸 403 级联失败。
- 诊断脚本（只读，可留）：`_diag_history.py`、`_diag_dialog_inputs.py`、
  `_diag_select_typing.py`、`_diag_select_residue.py`。
