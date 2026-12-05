# Bug Verification: 非遗 hub 四项缺陷修复验证

- **Slug**: full-audit-2026-12-06
- **Tested**: 2026-12-06T01:55:00+08:00
- **Assessment**: ./assessment.md
- **Fix**: ./fix.md
- **Result**: verified

## Summary

四项缺陷（H1 上下文爆炸 / H2 住址漏脱敏 / M1 雪花 id 误伤 / L1 契约描述错误）全部修复并验证：
H1 实测 `203,692 → 9,528` 字符且带完整截断标记；H2 住址与邮编已遮、商户地址未被误伤；
M1 雪花 id 原样保留而真身份证仍打码；L1 端到端表现为模型自动改用分页版工具。
回归未见任何破坏（agent 655 项全通过、84 工具全部可用、族过滤 5 用例全通过）。

**复现确已实际执行**：H1/H2/M1 均对真实上游数据实调取证（非仅跑单测）。

## Checks Performed

| Check | Command / Action | Result | Notes |
|-------|------------------|--------|-------|
| Reproduction (H1 复现) | `server._call('inheritor_type_circular', area='四川省')` | pass | 修复前 203,692 字符 / `truncated=None`；修复后 9,528 字符 / `omitted=['data:3/37']` |
| Reproduction (H2 复现) | 原始回包 vs 脱敏回包逐字段 diff | pass | 修复前 `address='成都市浣花南路268号'` 明文；修复后 `'************ 号'` |
| Reproduction (M1 复现) | `_mask_id('241917233528307712')` | pass | 修复前 `241917********7712`；修复后原样 |
| Reproduction (L1 复现) | 端到端问答，观察模型选哪个工具 | pass | 模型自动选分页版 `inheritor_type_circular_info_list` |
| New tests | `scripts/_verify_scfy_payload_guard.py` | pass | 9/9（C1~C8 + C4b） |
| Regression (84 工具) | `scripts/_verify_scfy_expanded_tools.py` | pass | 15 个新工具全部有数据；MCP `tools/list` 84 个零缺失 |
| Regression (族过滤) | `scripts/_verify_scfy_family_filter.py` | pass | 5 用例全通过（含防误伤） |
| Regression (agent 全量) | `pytest agent/tests -q` | pass | **655 passed** |
| Regression (Java 契约) | `mvn -pl aios-integration-scfy -am -o test -Dtest=ScfyContractTest` | pass | 5/5 |
| 小数据量不误裁 | 实调 5 个工具量体积 | pass | 均无 `truncated`/`compressed`（守卫仅在超预算时介入） |
| 端到端真机 | `scripts/_verify_scfy_e2e_call.py` ×2 | pass | C1~C4 全 ✓ |
| Lint / syntax | `python -m py_compile server.py` | pass | — |

## Output Excerpts

**H1 体积守卫**
```
✓ C1 结果不超预算且标记截断  [203692 -> 9528 字符, omitted=['data:3/37']]
✓ C2 截断后仍保留可回答字段  [保留行姓名样例=['严昌武', '刘晨曦', '降巴其扎']]
```

**H2 住址脱敏 + C4 防误伤**
```
✓ C3 住址/邮编已脱敏  [明文残留={}]
    address 样例=['************ 号', '*********8号']
    postcode 样例=['****00', '****72']
✓ C4 商户地址未被误伤  [addr 明文样例=['103.113568,30.303136', ...]]
✓ C4b 中医药基地地址未被误伤  [addr 明文样例=['103.113568,30.303136', ...]]
```

**M1 身份证判定**
```
✓ C5 雪花id未误伤  [241917233528307712 -> 241917233528307712]
✓ C6 真身份证仍脱敏  [{'51010319430320301X': '510103********301X',
                       '11010519491231002X': '110105********002X',
                       '510104199003078295': '510104********8295'}]
```

**小数据量未误裁**
```
inheritor_list_by_area: 字符=7049  truncated=None compressed=None
project_type_data:      字符=563   truncated=None compressed=None
rescue_object_data:     字符=4245  truncated=None compressed=None
eco_area_top_list:      字符=1437  truncated=None compressed=None
image_stat_list:        字符=4395  truncated=None compressed=None
```

**端到端（L1 预期效果）**
```
问：成都统计口径下有哪些非遗传承人？说出前三个人的姓名和所属门类。
scfy 工具：['mcp__scfy__inheritor_type_circular_info_list']   ← 自动选了分页版
答：刘晨曦/传统技艺、雷定成/传统技艺、肖顺瑜/曲艺
✓ C1 ✓ C2 ✓ C3 ✓ C4
```

**回归**
```
655 passed, 15 warnings in 31.01s        ← agent 全量
Tests run: 5, Failures: 0, Errors: 0     ← ScfyContractTest
tools/list 返回 84 个工具，新工具缺失：无
```

## Residual Risks

- **`AIOS_SCFY_BASE_URL` 仍是单值无 fallback**：取证期间内网 `192.168.0.205:16060` 实测
  `502 upstream connect failed`（间歇断连）。当前 hub 已改回公网默认，但这只是运行态处置，
  代码层没有降级能力 —— 若将来把默认指到内网，一断仍会全线 502。**未修，列为待决策**。
- **字符预算会牺牲长尾**：`inheritor_type_circular(area=四川省)` 37 行只保留 3 行
  （其余以 `omittedFields` 显式告知）。这是有意的取舍 —— 该接口每行含数千字项目简介，
  保行数必然爆上下文。要全量请用分页版接口。
- **脱敏仍靠字段名正则**：跨接口通用但粗。若某接口把个人住址放在 `remark`/`note` 这类
  自由文本字段里，字段名判据抓不到（值判据只认身份证与手机号）。
- **脏数据**：`id_card_text` 存在校验位不合规的身份证号。它靠字段名规则仍被遮住，
  但若同类脏号出现在自由文本里，值判定会漏（校验位不过关）。
- **agent 侧仍无单工具结果上限**：本轮只守 hub 这一跳。其他连接器（企微/邮箱）返回大
  payload 时同样会爆上下文，本轮未覆盖。
- **本次验证基于公网 base**：内网不可达，未能在内网口径下复测（数据量与字段一致性
  在上一轮已双环境验证过）。

## Recommendation

Close the bug —— 四项缺陷均已按评估修复并**对真实上游数据复现验证**，agent 655 项单测、
Java 契约 5 项、84 工具回归、族过滤 5 用例全部通过，端到端真机确认用户侧行为正确。
三项 Follow-up（`AIOS_SCFY_BASE_URL` 降级口径、agent 侧结果上限、契约层 `piiFields`）
为非阻断项，建议另立条目跟踪，不进本轮范围。
