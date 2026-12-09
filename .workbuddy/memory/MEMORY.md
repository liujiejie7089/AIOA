# AIOS 长期记忆（索引）

> 根 `D:\aios`。**≤3000 字节** ⇒ 只放索引；细节见 `topics/` 与日志。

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
| 向量库/Gitee/模型/部署/缺口 | `topics/` 同名 4 篇 + `known-gaps` · `git-remote` |
| 连接器/MCP·能力层/日程 | `docs/59 §10` · hub :8099 · `capabilities/` · `docs/65` |

## 最近几轮（细节见 docs + 当日 log）

- **模型不可用自愈链/降级**：`docs/122` · `llm/__init__.fallback_keys` · `upstream._fallback_candidates` · 坑 147–150
- **回答形态三道闸**：`docs/123` · `answer_sanitize` 的 `restore_markdown_structure`/`fix_headerless_tables`/`strip_leading_narration` · 坑 168–172
- **思考时长 + 去掉「本轮未完成」**：`docs/124` · `_thinkClock` · `finalize` 不再拼 `exhausted_note` · 坑 173/174
- **思考通道中文化 + 屏蔽后台信息**：`docs/125` · `scrub_think_text` 九道闸（英文/URL/规则复述/打勾/残渣）· `is_document_request` 分流三要素 · 三组真机 `ALL PASS` · 坑 175–182
- **四项优化 P0+P1 已实施**：`docs/126 §8` · 协作取消(`cancellation.py`+cancel 端点) · 墙钟后移/KB 并发/超时收紧 · `web_no_data` 判据 · 图片占位+H5 补图 · pytest 909 · 停止 6/6 / 图片 26+34 / 兜底 45+14 · 端到端 P95 8.15s ✅ 但 **TTFB P95 7.39s 未达 3s**（留 P2）；**耗时验收前先查 `tenant_quota`**（耗尽⇒403 假 30s）
- 思考开关 `docs/120`（`thinking` 三态，**None=旧行为，禁补 False**）· 提速 `docs/111`–`119`

## 最常踩（全文见 iron-rules）

- **7 / 12**：不为转绿放宽断言；「界面展示了 X」须回接口/库再取（不得同源）。
- **14 / 26**：`nohup &` 起的服务会被回收；shell 工具可能恒返空。
- **18 / 24**：看运行实例不看 mtime；**Java 改动必须重启**，打包前停进程。
- **30**：agent pytest/哨兵用 `agent/.venv/Scripts/python.exe`。
- **34**：curl 走系统代理，探活加 `--noproxy '*'`。

## 坑（见 pitfalls）

- **29 / 30**：校验失败 **≠ 400** ⇒ 200 + 信封 `code=400`，断言查 `body.code`。
- **33–41**：对话级开关同 `kb_on` · 中文提交信息禁用 `-m "中文"` ⇒ `-F`。
- **80–87**：软删复活只能裸 SQL · `java -jar` 必带 `--aios.web.h5-dir` · `nohup &` 被 SIGTERM 带走。
- **125/126**：e2e 大片失败先看 `tenant_quota`（耗尽 ⇒ 403）；优化方案 `docs/126`。
- **145–150**：清洗正则别写可选后缀 · MCP inputSchema 只给 `str` 会丢 description · `for(;;)` 内 `return` 退出整个函数 · 前端不传 `model_ref` 须显式传 `'default'` · 改函数名连 mock · `resolve()` 静默回落。
- **168–182**：回答形态 / 思考时长 / 思考通道（换行·分级·表头·计时·英文丢+说明·折叠块假绿·汇总表≠成稿·整句删只在思考），见 `topics/pitfalls.md`。
