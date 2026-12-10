# AIOS 长期记忆（索引）

> 根 `D:\aios`。≤3000 字节；细节见 `topics/`、docs 与当日日志。

## 索引

| 主题 | 文件 |
|---|---|
| **铁律 1–36（引用只报编号）** | **`topics/iron-rules.md`** |
| 编码·排查（已修坑勿回退；禁删清单） | `topics/pitfalls.md` |
| **功能域条目（文档/实现点/验收/坑号）** | **`topics/feature-index.md`** |
| 功能域要点 | `topics/features.md` |
| 结构·打包·起服务·端口 | `topics/runtime-env.md` |
| 跑套件·验收 | `topics/e2e-suites.md` |
| 接口·登录·权限链 | `topics/api-permissions.md` |
| 向量库/模型/部署/缺口 | `topics/` 4 篇 + `known-gaps` · `git-remote` |
| 连接器/MCP·能力层/日程 | `docs/59 §10` · hub :8099 · `capabilities/` · `docs/65` |

## 最近几轮（细节见 docs + 当日 log）

- 模型自愈/降级：`docs/122` · `fallback_keys` · 坑 147–150
- 回答形态：`docs/123` · `answer_sanitize` 三函数 · 坑 168–172
- 思考时长/中文化：`docs/124`–`125` · `_thinkClock` · `scrub_think_text` 九道闸 · 坑 173–182
- 四项优化 P0+P1：`docs/126 §8` · P95 8.15s ✅；**TTFB 7.39s 未达 3s**
- **关思考提速**：`docs/126 §8.7` · `fast_provider` + `thinking:disabled` · 12s/2 轮/1536
- 删演示假系统：`docs/126 §9`（:5174/5175）
- **深度耗时定位**：`docs/126 §10` · 最终轮思考 65~80s 占 90% · 快速 7.1s 同质 · 缓存 0.1s
- 口径断句：`docs/126 §11` · `_DENOM_RE` 认「占…N 家」+ 粗体 · 括号含 `%` 整块删
- 思考开关：`docs/120`（`thinking` 三态，**None=旧行为，禁补 False**）· `docs/111`–`119`
- **工坊口径旁路**：`intent_filter` 屏蔽内置工具的 5 个原料工具 · hint `workshop-builtin-only`
  · 验收 `scripts/_verify_workshop_shadow.py` 45/45 · 坑 207–209

## 最常踩（全文见 iron-rules）

- **7/12**：不为转绿放宽断言；界面「展示了 X」须回接口再取。
- **18/24**：看运行实例不看 mtime；**Java 改动必须重启**。
- **30/34**：pytest 用 `agent/.venv/Scripts/python.exe`；curl 加 `--noproxy '*'`。
- **14/26**：`nohup &` 起的服务会被回收。

## 坑（见 pitfalls）

- **29/30**：校验失败 ≠ 400 ⇒ 200 + 信封 `code=400`。
- **33–41**：对话级开关同 `kb_on` · 中文提交信息用 `-F`。
- **80–87**：软删复活只能裸 SQL · `java -jar` 必带 `--aios.web.h5-dir`。
- **125/126**：e2e 大片失败先看 `tenant_quota`（耗尽 ⇒ 403 假 30s）。
- **145–150**：清洗正则别写可选后缀 · `for(;;)` 内 `return` 退整函数 · `resolve()` 静默回落。
- **168–182**：回答形态/思考时长/思考通道。
- **186–193**：关思考≠关推理 · 思维链计入 `max_tokens` · 清洗删图片 URL · 贴图前探活 ·
  测非遗必用接了 scfy 的账号 · 手起 agent 丢 `AIOS_MCP_HUB` · 口径守卫删有分母的百分比 ·
  答案缓存是进程内的。
- **199–202**：清洗删句后 `$` 不带 `re.M` 只管全文末尾（行尾悬空标点漏网）·
  并列连词不在 `_CONTINUATION_RE` 里 · 端到端判据分不清正常并列与删句残留 ·
  连接器关 + 零数据时硬要求「给表」会逼模型编数据。
- **207–209**：编排工具的**原料工具**不能同时暴露给模型（提示词是软约束，要在工具可见性上
  做硬闸）· hub `catalog.json` 的 `required` 与 description 自相矛盾（模型无法查全省 ⇒
  静默覆盖不全；**已修**：12 个 shop 工具 cityName 改可选，只有 area_map_chart 必填）·
  验收脚本遇 `cacheHit` 判无效轮次重跑，不是 FAIL。
