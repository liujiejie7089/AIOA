# AIOS 长期记忆（索引）

> 根 `D:\aios`。**≤3000 字节**⇒只放索引；铁律 `iron-rules.md`，故事 `YYYY-MM-DD`。

## 索引

| 主题 | 文件 |
|---|---|
| **铁律 1–36（引用只报编号）** | **`topics/iron-rules.md`** |
| 功能域要点（H5/OA/表单闸/HITL/多租户） | `topics/features.md` |
| 结构·打包·起服务·端口·账号 | `topics/runtime-env.md` |
| 编码·排查（已修坑勿回退；禁删清单） | `topics/pitfalls.md` |
| 跑套件·验收（项数/前置） | `topics/e2e-suites.md` |
| 接口·登录·角色·权限链 | `topics/api-permissions.md` |
| 向量库/Gitee/模型/部署 | `vector-store-milvus` · `repo-provider-gitea` · `model-config` · `production-deploy` |
| 缺口/git/进度 | `known-gaps` · `git-remote` · `docs/28 §6` |
| 连接器/MCP·企微扫码态 | `docs/59 §10` · hub :8099 · V97 · `docs/64 §九` |
| 能力层/日程会议 | `aios_ai/capabilities/` · `docs/65` |
| **对话级开关/渐隐/连接器** | `2026-10-31.md` 第七~九轮 · pitfalls 33–48 |
| **模型配置/热更新/回滚/目录** | `docs/72` · V106 · `model_config_snapshot` |
| **依赖/落盘（禁 /opt）** | `docs/67` · deps(28)/reap(26)/sandbox(21) · `deploy/ops/` |
| **知识库检索** | `docs/74–76` · pitfalls 67–75 |
| **H5/OA 五项交互** | `docs/77` · pitfalls 76–79 |
| **评审 11 项/会话列表** | `docs/78`·`docs/79`·pitfalls 80–89 |
| **越界建议/表单/同型/真链路** | `docs/81`–`85`·pitfalls 90–105 |
| **agent loop 完成判定闭环** | `docs/86`·`graph/delivery.py`·`_verify_agent_loop_delivery.py`(20)·pitfalls 106–110 |
| **错误上报/模型校验/回答排版** | `docs/87`·`errors.py`·`_verify_error_reporting.py`(22)·pitfalls 111–116 |
| **spec-kit/全项目审查** | `specify-cli`+bug 扩展·`.codebuddy/commands/speckit.bug.*`·`.workbuddy/skills/speckit-bugfix`·报告 `.specify/bugs/full-audit-2026-11-17/`（18 项，fix+test 全 verified；C1 沙箱绕过实跑确认）·`full-audit-2026-12-07/`（15+新4项 verified，700fcf3）·`2026-11-17/12-07` |
| **提速提质方案** | `docs/111`（模型无关/词元腰斩）·`docs/112`（零改码）·`docs/113`（六方面×短长期，A应用层/B推理栈/C训练层边界，2026-12-08）·`docs/114`（短期落地：S1 分层接线 + S2 答案缓存默认关 + S5-S7 守卫；pytest 702/Java 全绿，2026-12-08）·`docs/115`（HITL 续跑墙钟跨等待累计 + 非遗实体词漏识别致 111 工具全量，两处修复；pytest 704，2026-12-08）·`docs/116`（模型拉取超时分层 45s/20s + trust_env=False + 错误分类；候选三处同源；参数语义化只改 label；pytest 719，2026-12-08）·`docs/117`（连接器不可用→联网兜底：撤 no-web 闸门 + 提示词强制标注来源/无法确认；真机三轮收敛；pytest 724，2026-12-08）·`docs/118`（TRUST 免凭据连接器 V123 修 scfy 关闭再打开报错；严谨数据分析口径写系统提示词，占比必须同句分母；pytest 730，2026-12-08）·`docs/119`（四项提速提质：提示词按需注入 −27%/−45%、答案缓存命中 0.2s、非遗并发 4×、出口质量硬校验；6 个真机缺陷：available_forms 挡缓存 / citations 一刀切 / 14 字碎片进缓存 / 工具轮用尽幻觉调用丢正文 / 空括号 / 接口字段名与裸参数泄漏；pytest 774，2026-12-08） |
| **思考开关双模式** | `docs/120` · `RunRequest.thinking` 三态（**None=旧行为，禁补 False**）· `<thinking>`≡think 通道（不落地字面标签，否则被 strip_dsml 删）· 快速四件事：禁 think / 768 tokens / 8s 截断 / 不补齐 + `AIOS_FAST_MAX_TOOL_ROUNDS=1` · 缓存键带 `think` · 残表剪除 `trim_truncated_tail` · pytest 791 · `2026-12-08` |
| **非遗 MCP/按租户接入** | `docs/89–93` · V113–V115 · scfy 69 工具 · `connector_tenant_access` · `_verify_scfy_access_gate(28)` · `_verify_scfy_tenant_access(28)` · `2026-11-20/21` |
| **非遗 MCP 扩到 84 + 族过滤** | `docs/106` · `ScfyCatalog` 唯一事实源 · 导出**必须传绝对路径** `-Dscfy.mcp.catalog=` · 族过滤改显式查表 `_SCFY_FAMILY_PREFIXES` · agent 漏 `AIOS_MCP_HUB=true` ⇒ 工具全空 · `2026-12-06` |
| **hub 体积守卫/脱敏** | `.specify/bugs/full-audit-2026-12-06`（4 项 verified）· `_guard_payload` 按**字符**预算(12000) · `_is_real_id_card` 校验位且允许末位X · `_PII_KEY_RE` 加 address/postcode 但**禁加 addr** · `_verify_scfy_payload_guard.py`(9) |
| **回答前思路预览** | `user-client/index.html` · `docs/91 §10` · `_verify_think_before_answer.py`(10) · `2026-11-27` |
| **词元单价/缓存计量** | `docs/71 §12` · V116 · `model_price` · `intent_filter.py` · `2026-11-27` |
| **已校验模型置顶** | `docs/72 §8` · V117 · `last_check_ok` · `_verify_verified_model_first.py`(12) · `2026-11-27` |
| **新增模型表单** | `docs/72 §9` · `applyPreset` 整组联动 |
| **配置界面全预设化（管理端+H5）** | `docs/94` · `PlatformConfigView.vue` · `modelCreateHtml()` · `_verify_add_model_form(24)` · `_verify_h5_model_form_preset(7)` · `2026-11-27` |
| **历史只有提问没有回答** | `docs/95` · `RunService.markInterruptedIfRunning` · `_verify_history_no_answer(4)` · `2026-11-27` |
| **搜索图片/最近记录/AI图展示** | `docs/104` · `web_image_search`(/images/search) · `images/original/sourceUrl` · `ANS_IMG_LINE_RE` · `loadOaExtras(force)` · `_check_web_image_and_recent(32)` · `2026-11-29` |
| **非遗平台直调/租户分配（已实现）** | `docs/106 §12` · V120 · `ConnectorGrantService/Controller` · `/connector-grants` 菜单 · `_verify_scfy_platform_grant(22)` · 截图 `scfy-platform-grant/` · `2026-11-29` |
| **非遗多维查询/联网兜底** | `docs/105` · `heritage_query.py` · `_verify_scfy_multi_query(14)` · `mode=web_fallback/denied/error` · `2026-11-29` |
| **模型异常分层/多Key/熔断/降级** | `docs/102` · `llm/resilience.py` · `_check_model_resilience(29)` · `2026-11-29` |
| **回答富文本（图片/图表/思考）** | `docs/103` · `ansInline` 图片语法 · `pickThinkModelRef` 假 key · H5 打进 server 镜像须 `--build` · `_check_answer_rich_render(17)` · `2026-11-29` |
| **门控/菜单/思考三问题/正文 DSML** | `docs/96`–`100` · V119 RESTRICTED · 菜单 60/60 · `_verify_think_scroll_and_clar.py`(11) · `dsml_sieve.py` 函数式判据 · `_drop_dsml_blocks` · `_verify_dsml_body_clean.py`(9) · `_verify_dsml_body_screenshot.py`(5) · pytest 443 · `2026-11-28` |
| **泸州 254vs68 口径/MCP 参数描述丢失** | `docs/109` · `_param_annotation`(Annotated+Field) · `_hint_city_total`+`cityTotal`/`notice` · `_dedupe_city_rows`(23→21) · `levelInert()` · 「权威」正则去`?` · `_verify_scfy_city_count_caliber.py`(9) · `2026-12-06` |
| **纵轴刻度/接口话术三漏点/回包行数优先** | `docs/108` · `niceAxis`·`LiveTextSieve`·`ThinkJargonSieve` · scfy `_slim_columns`+预算模式(keep/core)·预算24000 · `_verify_answer_no_api_jargon.py`(10)·`_verify_scfy_payload_guard.py`(11，98/98行) · pytest 655 · `2026-12-06` |
| **全项目功能清单/逐页截图（256 张）** | `docs/107` · `_shot_full_feature_audit.py`(42×3 身份) · `_shot_tab_audit.py`(35) · `_shot_h5_feature_audit.py`(32×2) · `_extract_page_outline.py` · 三角色 0 报错 · `2026-11-30` |
| **test 租户非遗查询修复** | `heritage_query.py` 市州正式名+计数必填 area · `WorkerIntakeService` 非遗不派 OA_PROJECT · `user-client/index.html` 来源组件收口 · `_verify_scfy_test_tenant_ui.py` · pitfalls 129/130 · `2026-12-02` |
| **跨租户非遗闸门绕过修复** | `intent_filter.py` scfy 不可用时撤 web 三工具 · `nodes.py` 未开通提示 · `_verify_scfy_cross_tenant.py` · 截图 `scfy-cross-tenant-2026-12-02/` · pitfalls 131 · `2026-12-02` |
| **MCP 接口层信息不展示** | `client.py` `_sanitize_mcp_payload()` · `sources.py` scfy 中文名/数据查询 · 提示词禁过程说明 · 截图 `scfy-no-debug-2026-12-02/` · pitfalls 132 · `2026-12-02` |
| **四川非遗租户 UI 改版** | `user-client/index.html` 熊猫形象(assets/feiyi-panda.webp 27KB)+CSS 富动效 · 四卡隐藏改连接器场景卡 · `applyTenantTheme._origSrc/_waveTimer` · `_verify_feiyi_ui_revamp.py`(14) · 截图 `feiyi-ui-revamp-2026-12-02/` · pitfalls 133/134 · `2026-12-02` |
| **本地非遗租户重建+统计口径bug** | `scripts/_seed_feiyi_tenant_local.py` tenant5(主键66)+机构+部门+scfy/000000 · `TenantController.list()` 用 getTenantId 非 id · `_verify_tenant_list_stats.py`(10) · 截图 `feiyi-tenant-rebuild-2026-12-03/` · pitfalls 135/136 · `2026-12-03` |
| **回答内部术语出口清洗** | `answer_sanitize.py::strip_internal_jargon()` 删工具名/参数/接口话术 · `nodes.py` 流式出口无条件调 · 前端 onCompleted 用完成帧覆盖 · `_verify_no_internal_jargon.py`(4) · 截图 `no-internal-jargon-2026-12-03/` · pitfalls 137 · `2026-12-03` |
| **租户重置密码/登录失效（主键≠tenant_id）** | `resetAdminPassword`/`changeStatus`/`AuthService.tenantNameOf` 三处把 sys_tenant 主键当业务号 ⇒ 404重置失败/停用账号没冻结/租户名"未知" · 统一 `resolveTenantId`+按 tenant_id 列查 · `_verify_tenant_id_mixup_fix.py`(10) · 截图 `tenant-reset-pwd-fix-2026-12-05/` · pitfalls 139 · commit 7e500ea · `2026-12-05` |
| **非遗首页 v3 水墨栖熊猫+生产素材漏包** | `user-client/index.html` 九寨沟背景(assets/feiyi-jiuzhaigou.jpg)+熊猫92%瘦身(原105%突兀)+脚下三圈水面涟漪(idle呼吸/waving扩散)+「四川非遗 数字推广大使」竹简题签+金线回纹角花 · **已删熊猫四周四卡**(查询入口保留底部 chips) · `Dockerfile.server` 补 COPY assets(原来只 COPY index.html⇒生产图全404) · `_verify_feiyi_ui_revamp.py`(17) · 截图 `feiyi-ui-revamp-2026-12-02/` · pitfalls 138 · commit 2410653/4024214 · `2026-12-03` |
| **蜀锦风 UI 统一（本地+生产同源）** | 结构/熊猫位置/按钮数/导航顺序/比例全不变，只换视觉 · 标题宋体深墨棕→朱砂渐变 · 副标题「四川非遗数据一键查 ・ 项目/传承人/工坊/保护区」 · 4 胶囊「查非遗/找传承人/看手工作坊/了解生态保护」加权 grid 单行 · 云纹/竹叶/芙蓉 6 装饰+宣纸纹理 · 输入栏暖金描边+蜀绣暗纹 · `_verify_feiyi_ui_revamp.py`(21) · 截图 `07-shujin-390/07-shujin-pc` · commit d320e22 · `2026-12-05` |
| **题签移除 + 花纹 1:1** | 删 `.panda-nameplate` · `_build_feiyi_shujin_assets.py` 从用户设计图提取素材（SIFT 对齐+线性配色抹熊猫，保留纹理）· 顶角花/输入栏织锦/手机导航花纹全用原图像素 · 主图手机 cover；**PC 红框指定整块内容区铺满**（screen 背景 cover + 宣纸渐层，stage 透明；推翻 contain 方形构图）· PC 三次反馈再补四角对称+菱格无缝平铺贯穿背景/侧栏、快问按内容收窄、思考/知识库蜀锦胶囊化（仅 ≥1024px）· **v2 重做清晰纹样**：`_build_feiyi_pattern_v2.py` 3× 矢量式绘蜀锦菱格/回纹/竹叶/芙蓉/云纹，弱化四角贴片，背景直接用用户指定 jiuzhaigou161.jpg 原图 · **全站令牌级主题覆盖**（抽屉/协同/知识库/部门/我的白蓝组件自动跟随，含 --brand）+ PC 对比度提升 + 熊猫 112% 上移贴水面 + 竹枝/飘叶动效 · `_verify_feiyi_ui_revamp.py`(33，含抽屉/协同/熊猫断言) · 截图 `01/08/09-drawer-theme/10-collab-theme` · pitfalls 140–144 · `2026-12-05` |
| **非遗 UI 重设计（象牙金流线）** | `docs/121` · 6 切片（背景 1920×1080 补边 + 端帽 104×71 各一 + 中段 240×71 原图切片 + 侧栏云纹/牡丹）· 删 11 旧素材 + 2 废弃脚本 · 设计原图入 `docs/design/feiyi-ivory/` 脚本 md5 可复现 · 端帽 `aspect-ratio:104/71` 防压扁 · 中段色 numpy `[0,-2,-3]` 对齐端帽内侧 · PC 侧栏必须带 `#oaTabs` · 窄屏断点 560 · **`.phone.oa-mode` 必须 `display:flex` + `.oa` `overflow:clip`**（block 下 flex:1 空转 + 浮层撑 scrollHeight 1200 ⇒ 点 tab 滚 129px 露淡蓝底）· `_verify_feiyi_ui_revamp.py`(45，负向自检 4 组) · pitfalls 157–162 · `2026-12-09` |
| **三轮修复截图复验** | 非遗 45/45 · 思考双模式 3/5（T3/T4 因 DeepSeek 402 余额不足未验证，`_verify_thinking_mode.py` 34/34 兜底）· 快速模式新建 `_verify_fast_mode_shot.py`(5) · 5 个新缺陷：悬空引导句/引用从句/悬空顿号/`finish_reason=length` 不标记/极短残句 · 出口质量：禁「这是一个…查询」定级 · **涉港澳台红线无条件注入**（禁「实际管辖」） · pytest 799 · pitfalls 163–167 · `2026-12-09` |

| **模型不可用自愈链/自动降级** | `docs/122` · `verified`(last_check_ok) 由 Java 下发 · `_VERIFIED_KEYS`/`fallback_keys()` · `_fallback_candidates`(≤3，默认优先) · 流式/非流式各判 `emitted` · Java `wantClearModel` 清会话绑定 · 前端 `aios_think_fail` 30min 冷却 · `_verify_think_model_fallback(8)` + `_verify_model_auto_fallback(6)` · pitfalls 147–150 · commit 3945df5/11e659c · `2026-12-09` |

## 最常踩（全文见 iron-rules）

- **7 / 12**：不为转绿放宽断言；「界面展示了 X」须回接口/库再取（不得同源）。
- **14 / 26**：`nohup &` 起的服务会被回收；shell 工具可能恒返空。
- **18 / 24**：看运行实例不看 mtime；**Java 改动必须重启**，打包前停进程。
- **34**：curl 走系统代理，探活加 `--noproxy '*'`。
- **30**：agent pytest/哨兵用 `agent/.venv/Scripts/python.exe`。

## 新增坑（见 pitfalls）

- **29 / 30**：校验失败 **≠ 400** ⇒ 200 + 信封 `code=400`，断言查 `body.code`；Java 用 `BizException.badRequest`。
- **31 / 32**：起后端加 `-Dspring.flyway.validate-on-migrate=false`；e2e 期望值按真实 uid 动态算。
- **33–41**：对话级开关同 `kb_on` · `.cbtn` 写全 `flex:0 0 auto` · `--hd` 渐隐在 scroll 监听器（容器 `#oaDockList`）· 遮罩让位只移 `.dock` 视口 · 中文提交信息禁用 `-m "中文"`（argv 编码坏）⇒ heredoc/`-F`。
- **80–87**：软删复活只能裸 SQL（wrapper 也够不到）· MCP 适配器默认吞 isError · `sitecustomize` 不自动加载 · `503` 落 502 · `java -jar` 必带 `--aios.web.h5-dir` · hub 缺密钥 `/health` 503 · `nohup &` 被 SIGTERM 带走 · 守卫计扫描行。
- **125 / 126**：`el-select` 内部 input 无 `readonly` 属性（判「自由输入」看来源+行为）· e2e 大片失败先看 `tenant_quota`（额度耗尽 ⇒ 403 ⇒ 级联）。
- **145 / 146**：清洗正则别写可选后缀（`权威(?:统计|数据)?` ⇒ 裸词被删，「最权威」变「最」）· MCP inputSchema 由 `__signature__` 生成，只给 `str` 会丢 description/enum/example（`Annotated[..., Field(...)]` 才带得出去）。
- **147 / 148**：`return` 在 `for(;;)` 循环体内会**直接退出整个函数**，写在循环之后的收口永不执行（`_sse` 冷却名单恒为 `{}`）⇒ 改 `try/finally` · 前端不传 `model_ref` ≠ 后端不用旧模型：`subscribe` 按会话残留下发，必须**显式传 `'default'`** 才能清。
- **149 / 150**：改函数名要连测试 mock 一起改（`_fallback_provider`→`_fallback_candidates` 直接 AttributeError）· `resolve()` 对未注册/停用 key **静默回落默认**，降级候选过滤必须挡住，否则「写 A 跑回 B」看起来成功其实没换。
- 散项：哨兵快照复位 · trust V104 · mock 掩盖真机差异 · H5 生效 `user-client/index.html` · 禁编禁外发。
