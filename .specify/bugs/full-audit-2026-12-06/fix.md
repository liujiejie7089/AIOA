# Bug Fix: 非遗 hub 回包体积守卫、住址脱敏、身份证误伤、契约描述

- **Slug**: full-audit-2026-12-06
- **Fixed**: 2026-12-06T01:45:00+08:00
- **Assessment**: ./assessment.md
- **Status**: applied

## Summary

评估的 4 项（2 high / 1 medium / 1 low）全部按首选方案修复：把 hub 的「按条数截断」换成
「按字符预算 + 超长字符串裁剪」并下钻 dict 内嵌列表；脱敏正则补 `address`/`postcode`
（**刻意不加 `addr`**）；身份证判定加 GB 11643 校验位；修正 `inheritor_type_circular`
的契约描述。修复过程中发现评估里 C6 的判据本身有误（`isdigit()` 把末位 X 的合法身份证排除），
已在 fix 阶段一并纠正。

## Changes

| File | Change | Notes |
|------|--------|-------|
| `mcp-hub/mcp_hub/scfy/server.py` | modified | H1 体积守卫（新增 `_guard_payload` / `_clip_long_strings` / `_iter_lists` / `_set_by_path`）；H2 `_PII_KEY_RE` 补 `address`/`postcode`；M1 新增 `_is_real_id_card` + `_mask_id` 改写 |
| `server/aios-integration-scfy/src/main/java/cn/aios/integration/scfy/contract/ScfyCatalog.java` | modified | L1 `inheritor_type_circular` 的 summary/note 改为「传承人档案行」并指向分页版 |
| `mcp-hub/mcp_hub/scfy/catalog.json` | regenerated | 84 tools，summary 已更新 |
| `scripts/_verify_scfy_payload_guard.py` | added | 9 项验收（C1~C8 + C4b） |

## Diff Highlights

**H1：截断量纲从「条数」改成「字符」**（原实现只认顶层 list，dict 包裹的列表完全跳过）

```python
# 旧：data 是 dict 时整段跳过 —— 实测 inheritor_type_circular 漏出 203,692 字符
if isinstance(data, list) and len(data) > 50:
    out["data"] = data[:50]

# 新：两层处理，先裁超长字符串（项目简介类字段），再按字符预算裁列表
data, _guard = _guard_payload(data)
if _guard:
    out.update(_guard)      # truncated / totalItems / omittedFields / originalChars / resultChars
```

```python
def _guard_payload(data):
    before = _json_len(data)
    if before <= _MAX_RESULT_CHARS:      # 默认 12000，SCFY_MAX_RESULT_CHARS=0 可关闭
        return data, {}
    data = _clip_long_strings(data, _MAX_STR_CHARS, clipped)   # 默认 200 字符/字段
    if _json_len(data) > _MAX_RESULT_CHARS:
        for path, items in sorted(_iter_lists(data), key=..., reverse=True):
            allowed = max(1, budget_left // per_item)
            data = _set_by_path(data, path, items[:allowed])
            omitted.append(f"{path}:{allowed}/{len(items)}")
```

**H2：补住址脱敏，同时保住商户地址**

```python
_PII_KEY_RE = re.compile(r"(id_?card|identity|card_?no|cert_?no|phone|mobile|tel|"
                         r"contact|wechat|wx_?no|email|address|postcode|"
                         r"身份证|电话|手机|住址|地址|邮编)", re.I)
# 刻意不含 addr：shop_address_distribution / health_base_list 的 addr 是公开业务地址
```

**M1：只有校验位正确才当身份证**

```python
def _is_real_id_card(digits):
    if len(digits) != 18: return False
    if not digits[:17].isdigit() or not (digits[17].isdigit() or digits[17] in "Xx"):
        return False          # 末位允许 X —— 否则 11010519491231002X 这类合法号会漏脱敏
    birth = digits[6:14]
    ...  # 出生日期合法 + GB 11643 加权 mod 11 校验位
```

## Tests Added or Updated

- `scripts/_verify_scfy_payload_guard.py`
  - C1：`inheritor_type_circular(area=四川省)` ≤ 预算且带 `truncated`/`totalItems`/`omittedFields`
  - C2：截断后仍保留可回答字段（姓名/项目名），不是截成空
  - C3：`address`/`postcode` 必须被打码
  - C4 / C4b：`shop_address_distribution`、`health_base_list` 的 `addr` 必须**原样保留**（防误伤）
  - C5：18 位雪花 id `241917233528307712` 不得被打码
  - C6：程序生成的合法身份证（含末位 X）必须被打码
  - C7：契约 summary 含「传承人档案」且 note 指向 `nmch_project_type_circular_info_list`
  - C8：`SCFY_MAX_RESULT_CHARS=0` 时守卫整体关闭（回滚开关）

## Local Verification

- `scripts/_verify_scfy_payload_guard.py` → **9/9 通过**
  - C1：`203692 → 9528` 字符，`omitted=['data:3/37']`
  - C3：`address='************ 号'`、`postcode='****00'`
  - C4：`addr='103.113568,30.303136'`（商户经纬度地址，原样保留）
  - C5：雪花 id 原样；C6：三个合法号全部打码
- `scripts/_verify_scfy_expanded_tools.py` → 15 个新工具全部有数据；MCP `tools/list` 84 个零缺失
- 小数据量工具回归：`inheritor_list_by_area`(7049)、`project_type_data`(563)、
  `rescue_object_data`(4245)、`eco_area_top_list`(1437)、`image_stat_list`(4395)
  **均无 `truncated`/`compressed`** —— 守卫只在超预算时介入，不误裁
- `ScfyContractTest` → 5/5 通过
- `pytest agent/tests -k "intent or mcp or scfy or pii"` → 57 passed
- 端到端（重启 hub 后真机）：问「成都统计口径下有哪些非遗传承人？说出前三个人的姓名和所属门类。」
  → 模型自动选了**分页版** `mcp__scfy__inheritor_type_circular_info_list`，
  答「刘晨曦/传统技艺、雷定成/传统技艺、肖顺瑜/曲艺」，C1~C4 全 ✓
  （模型改用分页版正是 L1 描述修正的预期效果）

## Deviations from Assessment

1. **C6 判据本身有误（评估未发现）**：评估里用 `510103194303203010` 当「真身份证」样本，
   实测其校验位应为 `X`（GB 11643，余数 2 → X），是一条**脏数据**；
   而它之所以一直被遮住，靠的是字段名 `id_card_text` 命中，不是值判定。
   若照评估原样测，会误判成「修复把真身份证漏脱敏了」。
   → 已把测试样本改为程序生成合法号，并额外覆盖末位 `X` 的经典样例 `11010519491231002X`。
   同时修复了 `_is_real_id_card` 首版用 `isdigit()` 排除末位 X 的缺陷。
2. **额外增加了 `compressed` 标记**：评估只要求 `truncated`。但「只裁了长文本、没砍行」与
   「砍了行」对模型的含义不同（前者数据完整只是描述压缩，后者是真丢行），
   不区分会让模型误报「只有 N 条」。故 `truncated=False` + `compressed=True` 单独标出。
3. **`_PII_KEY_RE` 顺带包含中文 `住址/地址/邮编`**：评估只列了英文名。中文键名当前数据里没有，
   但加上不改变现有行为（键名匹配，不匹配值），可兜住未来中文命名字段。
4. **hub 重启时把 `AIOS_SCFY_BASE_URL` 从内网改回公网**：取证期间内网
   `192.168.0.205:16060` 实测 `502 upstream connect failed`（间歇断连），
   若继续指内网则全部非遗查询不可用。这是运行态处置，未改 `start-all.sh` 的默认值口径
   （见 Follow-ups）。

## Follow-ups

- **[待决策] `AIOS_SCFY_BASE_URL` 默认口径**：内网数据更全（成都传承人 666 页 vs 公网 72），
  但间歇断连；当前代码是单值无 fallback，内网一挂即全线 502。
  建议公网为默认、内网仅排障覆盖，或实现主备切换。`start-all.sh` 注释仍写「16060 仅排障时覆盖」，
  与实际使用不一致，需一并理顺。
- **[建议] agent 侧加单工具结果上限兜底**：本轮只在 hub 修（数据离开上游的第一跳）。
  agent 侧无任何结果长度限制，其他连接器（企微/邮箱）若返回大 payload 同样会爆上下文。
- **[建议] 契约层 `piiFields` 白名单**：当前脱敏靠字段名正则，跨接口通用但粗。
  更精确的做法是每个接口声明自己的敏感字段集，代价是 15+ 个接口都要维护。
- **[观察] 脏数据**：`id_card_text` 里存在校验位不合规的身份证号，属上游数据质量问题，
  不影响本轮修复（字段名规则仍然遮住它）。
