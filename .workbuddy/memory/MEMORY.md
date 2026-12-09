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

- 模型自愈/降级：`docs/122` · `fallback_keys` · `_fallback_candidates` · 坑 147–150
- 回答形态：`docs/123` · `answer_sanitize` 三函数 · 坑 168–172
- 思考时长/去「本轮未完成」：`docs/124` · `_thinkClock` · 坑 173/174
- 思考中文化+屏蔽后台：`docs/125` · `scrub_think_text` 九道闸 · 坑 175–182
- 四项优化 P0+P1：`docs/126 §8` · 协作取消 · 墙钟后移/KB 并发 · `web_no_data` · 图片占位 · P95 8.15s ✅；**TTFB 7.39s 未达 3s**
- **关思考提速**：`docs/126 §8.7` · `fast_provider` + `thinking:disabled` · 12s/2 轮/1536 · 十类 5.6s、工坊 9.8s；深度仍 ~70s
- 删演示假系统：`docs/126 §9`（:5174/5175）
- 思考开关：`docs/120`（`thinking` 三态，**None=旧行为，禁补 False**）· 提速 `docs/111`–`119`

## 最常踩（全文见 iron-rules）

- **7/12**：不为转绿放宽断言；界面「展示了 X」须回接口再取。
- **18/24**：看运行实例不看 mtime；**Java 改动必须重启**。
- **30/34**：pytest 用 `agent/.venv/Scripts/python.exe`；curl 加 `--noproxy '*'`。
- **14/26**：`nohup &` 起的服务会被回收。

## 坑（见 pitfalls）

- **29/30**：校验失败 ≠ 400 ⇒ 200 + 信封 `code=400`；查 `body.code`。
- **33–41**：对话级开关同 `kb_on` · 中文提交信息禁用 `-m "中文"` ⇒ `-F`。
- **80–87**：软删复活只能裸 SQL · `java -jar` 必带 `--aios.web.h5-dir`。
- **125/126**：e2e 大片失败先看 `tenant_quota`（耗尽 ⇒ 403 假 30s）。
- **145–150**：清洗正则别写可选后缀 · MCP inputSchema 只给 `str` 会丢说明 · `for(;;)` 内 `return` 退整函数 · `model_ref` 传 `'default'` · 改函数名连 mock · `resolve()` 静默回落。
- **168–182**：回答形态/思考时长/思考通道（换行·分级·表头·计时·英文丢+说明·折叠块假绿·汇总表≠成稿）。
- **186–189**：关思考≠关推理（换非推理模型 + `thinking:disabled`）· 思维链计入 `max_tokens` · 正文清洗会删图片 URL · 贴图前探活并清悬空标题。
