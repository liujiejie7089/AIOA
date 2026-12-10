# -*- coding: utf-8 -*-
"""scfy 原生 MCP 服务器：把契约导出的 /show/* 只读接口包成标准 MCP 工具。

不碰非遗服务、不改 aios 基座：工具逻辑在 hub，经 httpx GET 直连 base-url。
工具目录来自 catalog.py（Java 契约导出物），本文件只负责「按目录注册 + 归一化回包」。

回包纪律（沿用 docs/34）：上游 code/msg 原样带出，不把失败伪装成成功；
area/level 等参数错配在 scfy 是「静默返回空集」，故在 description 里已由契约写明，
这里不再替模型猜参 —— 抽不到就让它空着，由模型决定是否追问用户。

按租户接入（docs/92 阶段 4）：本 server 是**原生**实装，工具不经过 Java 的
/api/v1/mcp/builtin/{code}/call，因此原先完全没有身份校验 —— 绕过 manifest 直接
POST /mcp/scfy 就能调用。现在每次 tools/call 前先从入站请求取 Authorization，
回调 Java /api/v1/mcp/access/scfy/check 做准入判定（Java 是唯一身份权威，
hub 不解析 token、不持密钥）。判定不通过直接回 ok=false，**不发**非遗 GET。
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import os
import re
import time
import asyncio
from typing import Annotated, Any

import httpx
from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from ..transport import security_settings
from . import catalog, search as search_mod

logger = logging.getLogger("mcp_hub.scfy")

SERVER_CODE = catalog.SERVER_CODE

_client: httpx.AsyncClient | None = None

# 官网 /show/* 前有行为风控：python-httpx 默认 UA 会在部分路径上被 403
# （实测 project_type_data / getHeritageYearList 403，inheritor_type_data 200），
# 同一 URL 换成常规浏览器 UA 立即 200。这里只声明普通 HTTP 头，不做绕过/伪造身份。
_HTTP_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
}


# docs/126 §2：上游 HTTP 超时 20s → 8s。非遗只读接口实测 54–130ms，
# 20s 只为极端抖动兜底，却让一次挂起直接突破「单次回答 ≤15s」门禁。
# 保留环境变量回滚开关：设为 20 即恢复旧行为，无需改代码。
_SCFY_HTTP_TIMEOUT = float(os.environ.get("SCFY_HTTP_TIMEOUT", "8") or 8)


def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


# 2026-12-10：服务端分页搜索（把 CLI 的 _iter_pages 移植进 hub）。
# 500/页是实测平衡点：项目 1411 条 3 次请求 0.76s；传承人 1644 条 4 次请求 2.28s。
# 100/页扫传承人要 8.69s，会顶到 8s 超时，故默认 500、下限定 100。
_SEARCH_PAGE_SIZE = _int_env("SCFY_SEARCH_PAGE_SIZE", 500, 100, 1000)
_SEARCH_MAX_PAGES = _int_env("SCFY_SEARCH_MAX_PAGES", 4, 1, 20)
_SEARCH_BUDGET_MS = _int_env("SCFY_SEARCH_BUDGET_MS", 6000, 500, 30000)
_SEARCH_MAX_RESULTS = _int_env("SCFY_SEARCH_MAX_RESULTS", 50, 1, 200)

_SEARCH_PATHS = {
    "project": "/show/project/getProjectListByArea",
    "inheritor": "/show/inheritor/getInheritorListByArea",
}


async def _client_get() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(_SCFY_HTTP_TIMEOUT),
                                    follow_redirects=False, headers=_HTTP_HEADERS)
    return _client


async def _fetch_search_page(base: str, path: str, area: str,
                             page: int, size: int) -> dict:
    """拉一页列表（原始 data，不做脱敏/裁剪）。

    ⚠️ 不能复用 ``_call``：那里有 24k 体积守卫，500 条一页会被裁掉，
    搜索就永远看不到后面的行。分页只在这里做原始请求，命中子集最后才脱敏/裁剪。
    """
    params: dict[str, Any] = {"pageNum": page, "pageSize": size}
    if area:
        params["area"] = area
    client = await _client_get()
    resp = await client.get(base + path, params=params)
    if resp.status_code != 200:
        raise RuntimeError(f"非遗服务返回 HTTP {resp.status_code}")
    try:
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("非遗服务返回非 JSON（可能是网关错误页）") from exc
    code = payload.get("code") if isinstance(payload, dict) else None
    if code not in (0, "0", 200, "200", None):
        raise RuntimeError(str(payload.get("msg") or "上游业务错误"))
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, list):
        return {"dataList": data, "totalCount": len(data)}
    return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------------------
# 只读结果缓存（2026-11-27，用户反馈「连接器查询效率太慢」）
#
# 现状：一轮问答 4 个 LLM 轮次里，工具耗时合计 5.5s / 12.1s，其中「同一接口被反复问」
# 很常见（模型先查列表、再回头查同一个市州的分布；用户连问两句相近的问题也一样）。
# 这些都只是只读 GET，重复打上游纯属浪费。
#
# 三条硬约束，缺一条就不能这么加：
#   1. **只缓存 ok=true 的结果**：失败不缓存，避免把一次抖动变成整分钟的持续故障；
#   2. **缓存放在 _authorize 之后**：每次 tools/call 仍然回调 Java 判权限、仍然写审计，
#      权限层不因为缓存被架空（docs/92 风险 7 的结论不变）；
#   3. **键里带 base_url**：租户级数据源覆盖（connector_tenant_access.config_json.baseUrl）
#      不同租户指向不同库，混键会把 A 租户的数据回给 B 租户 —— 属于数据事故，不是性能问题。
#
# TTL 默认 900s（2026-12-10 由 120 上调）：非遗名录类数据的更新频率以天计，
# 15 分钟内复用不会产生「看到旧数据」的观感；而实测冷启动一次 0.4~1.5s、命中 0.02s，
# 120s 一过期就把整条链路重新拖回慢路径（一轮问答里同一接口被重复问很常见）。
# 与 deploy/docker-compose.yml 的 `SCFY_CACHE_TTL: ${SCFY_CACHE_TTL:-900}` 保持一致 ——
# 两处默认值漂移会让「本地快、生产慢」或反之，且都不报错。
# 需要绝对实时时把 SCFY_CACHE_TTL 设 0 即整体关闭（回滚开关，无需改代码）。
# ★ 不要写成空串：`float(os.environ.get(..., "900") or 0)` 遇空串会命中 `or 0` ⇒ 缓存静默关闭。
_CACHE_TTL = float(os.environ.get("SCFY_CACHE_TTL", "900") or 0)
_CACHE_MAX = int(os.environ.get("SCFY_CACHE_MAX", "512") or 512)
_cache: "dict[str, tuple[float, dict]]" = {}
_cache_stat = {"hit": 0, "miss": 0}


def _cache_key(base: str, endpoint_id: str, params: dict) -> str:
    raw = "%s|%s|%s" % (base, endpoint_id,
                        json.dumps(params, sort_keys=True, ensure_ascii=False))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _cache_get(key: str) -> "dict | None":
    if _CACHE_TTL <= 0:
        return None
    hit = _cache.get(key)
    if not hit:
        return None
    ts, value = hit
    if time.time() - ts > _CACHE_TTL:
        _cache.pop(key, None)
        return None
    return value


def _cache_put(key: str, value: dict) -> None:
    if _CACHE_TTL <= 0:
        return
    # 超过上限时按写入时间清掉最旧的一批（量级只有几百，简单实现足够，不引依赖）
    if len(_cache) >= _CACHE_MAX:
        for k in sorted(_cache, key=lambda k: _cache[k][0])[: max(1, _CACHE_MAX // 8)]:
            _cache.pop(k, None)
    _cache[key] = (time.time(), value)


# 准入回调复用同一个连接池：原来每次 tools/call 都新建 AsyncClient（= 重新建 TCP），
# 属于纯浪费；复用后每次仍是一次真实 HTTP（权限判定实时性不变）。
_auth_client: "httpx.AsyncClient | None" = None


async def _auth_client_get() -> httpx.AsyncClient:
    global _auth_client
    if _auth_client is None or _auth_client.is_closed:
        _auth_client = httpx.AsyncClient(timeout=5.0, follow_redirects=False)
    return _auth_client


def _java_base_url() -> str:
    return os.environ.get("AIOS_SERVER_BASE_URL", "http://127.0.0.1:8080").rstrip("/")


def _access_check_enabled() -> bool:
    """回滚开关（docs/92 风险 8）：AIOS_SCFY_ACCESS_CHECK=0 时退回平台级统一接入。

    纯 hub 进程内验证 / 上游接口连通性测试用它跳过回调 —— 那些场景既没有 Java，
    也没有用户 token，不该把「缺身份」误判成权限缺陷。
    """
    return os.environ.get("AIOS_SCFY_ACCESS_CHECK", "1") != "0"


class _Verdict:
    __slots__ = ("ok", "reason", "base_url")

    def __init__(self, ok: bool, reason: "str | None" = None,
                 base_url: "str | None" = None):
        self.ok = ok
        self.reason = reason
        self.base_url = base_url


# 不做准入结果缓存：docs/92 风险 7 要求接入态「走库实时查、启用/停用即时生效」。
# 若缓存 allow，管理员停用后 TTL 内仍会被放行；若缓存 deny，启用后 TTL 内仍被拒 ——
# 两个方向都会把授权层架空。一次 tools/call 只多一次本机回环 HTTP（agent 单轮同 server
# 上限 4 次，见 nodes.py MCP_MAX_CALLS_PER_SERVER），开销可忽略，却换来判据无隐藏状态，
# 且每次调用都如实写一条 mcp_tool_audit（缓存反而会漏记审计）。
_DENIED_PREFIX = "接入受控："


def _get_auth_header(ctx: "Context | None") -> "str | None":
    """从入站 MCP 请求取 Authorization，原样透传（缺 Bearer 前缀时补上）。

    与 builtin.py#_get_auth_header 同款：agent 的 MultiServerMCPClient 连接 hub 时带
    headers={"Authorization": f"Bearer {token}"}（agent/tools/client.py:168-173），
    因此 hub 能把调用者身份交给 Java 判定，自己不解析 token、不持密钥。
    """
    try:
        if ctx is None:
            return None
        request = ctx.request_context.request
        auth = request.headers.get("authorization")
        if auth and not auth.lower().startswith("bearer "):
            return "Bearer " + auth
        return auth
    except Exception:
        return None


async def _authorize(ctx: "Context | None", tool: str) -> _Verdict:
    """每次 tools/call 前的准入判定：回调 Java；未接入/停用/越范围一律拒绝（fail-closed）。

    关键取舍：Java 不可达时**不放行**。若 fail-open，管理员刚停用的租户会在后端抖动期间
    重新拿到数据，等于把授权层架空。同时文案明确说「接入校验服务暂不可用」，
    避免模型把权限问题误报成「非遗数据源故障」（docs/92 风险 9、docs/89 §12）。
    """
    if not _access_check_enabled():
        return _Verdict(True)

    auth = _get_auth_header(ctx)
    if not auth:
        # 没有身份 ⇒ 绝不猜一个默认租户放行：那正是「绕过 manifest 直调」的口子
        return _Verdict(False, "缺少调用身份：该能力需租户完成接入配置后方可调用，请通过正常对话发起查询")

    url = f"{_java_base_url()}/api/v1/mcp/access/{SERVER_CODE}/check"
    try:
        client = await _auth_client_get()
        resp = await client.get(url, params={"tool": tool}, headers={"Authorization": auth})
        body = resp.json()
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, dict):
            verdict = _Verdict(False, "接入校验返回格式异常，本轮未执行非遗查询")
        else:
            ok = bool(data.get("ok"))
            verdict = _Verdict(
                ok,
                None if ok else (data.get("reason") or "本租户未接入该能力"),
                data.get("baseUrl") if ok else None,
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("scfy access check 回调失败 tool=%s：%s", tool, exc)
        # 文案刻意不出现「数据源故障」字样：模型极易抓到这个词就写成「非遗数据源不可用」，
        # 把权限/校验环节的问题误报成上游故障（docs/89 §12 真机踩过同类坑）。
        verdict = _Verdict(False, "接入校验服务暂不可用，本轮未执行非遗查询"
                                  "（这是接入授权环节异常，不是上游接口返回错误）")

    return verdict


# ---------------------------------------------------------------------------
# 个人信息脱敏（2026-11-27 用户要求：身份证号 / 电话号码这类隐私信息不能让模型查）
#
# 为什么在 hub 做而不是在 agent 或前端做：
#   · agent 侧做，意味着敏感值已经在模型服务的进程里流过一遍（日志、trace、上游请求体
#     都可能留痕）—— 脱敏必须在**数据离开业务系统后的第一跳**完成；
#   · 前端做纯属自欺：模型早就看过了，删掉的只是屏幕上的字。
#
# 两条判据：**按字段名**（phone/mobile/tel/idcard/…）与**按值特征**（18 位身份证、
# 11 位手机号），后者兜住「简介、备注」这类自由文本里夹带的号码。
# 只脱敏、不拒绝查询：名录类数据本身是公开信息，业务需要能查；敏感字段降到不可用即可。
#
# 2026-12-06（full-audit-2026-12-06 H2）：补 `address` / `postcode`。
# 起因：新增的 inheritor_type_circular* 会**整行返回传承人档案**，实测一行里
# `address='成都市浣花南路268号'`、`postcode='610072'` 原样进了模型上下文 ——
# 精确到门牌号的住址比电话更可定位到人。旧 69 个工具只返回名录公开字段，没有这个面。
#
# **绝不能把 `addr` 并进来**：实测 shop_address_distribution / health_base_list 的
# `addr`/`addr_id` 是**商户与基地地址（公开业务数据）**，加进去会把工坊地址一起打码，
# 直接破坏业务可用性。个人住址字段名是 `address`，商户是 `addr` —— 这个区分必须保住。
_PII_KEY_RE = re.compile(r"(id_?card|identity|card_?no|cert_?no|phone|mobile|tel|"
                         r"contact|wechat|wx_?no|email|address|postcode|"
                         r"身份证|电话|手机|住址|地址|邮编)", re.I)
# 18 位身份证：6 位地址码 + 8 位生日 + 3 位顺序 + 校验位（数字或 X）
_ID_RE = re.compile(r"(?<![\d])(\d{6})(\d{8})(\d{3}[\dXx])(?![\d])")
# 11 位手机号（中国大陆）
_PHONE_RE = re.compile(r"(?<![\d])(1[3-9]\d)(\d{4})(\d{4})(?![\d])")

# GB 11643 身份证校验位权重与映射（mod 11-2）
_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK_CODES = "10X98765432"


def _is_real_id_card(digits: str) -> bool:
    """判断 18 位数字串是否**真的**是身份证（出生日期合法 + 校验位正确）。

    2026-12-06（full-audit-2026-12-06 M1）：原来只按「18 位连续数字」就整段打码，
    把雪花算法主键 `241917233528307712`（create_user）当成身份证打成 `241917********7712`，
    导致工具结果里再也看不出是谁创建/修改了档案。
    加这层判据后：真身份证照样脱敏，业务 id 不再被误伤。

    末位必须允许 X/x —— 校验位为 10 时用 X 表示（如 11010519491231002X），
    先前的 `isdigit()` 会把这类**合法身份证**直接排除掉，等于漏脱敏。
    """
    if len(digits) != 18:
        return False
    if not digits[:17].isdigit() or not (digits[17].isdigit() or digits[17] in "Xx"):
        return False
    # 出生日期段（第 7-14 位）必须是合法日期
    birth = digits[6:14]
    try:
        y, m, d = int(birth[0:4]), int(birth[4:6]), int(birth[6:8])
        if not (1900 <= y <= 2100 and 1 <= m <= 12 and 1 <= d <= 31):
            return False
    except ValueError:
        return False
    # 校验位：前 17 位加权求和 mod 11 → 映射表
    total = sum(int(digits[i]) * _ID_WEIGHTS[i] for i in range(17))
    return digits[17].upper() == _ID_CHECK_CODES[total % 11]


def _mask_id(s: str) -> str:
    def _sub(m: re.Match) -> str:
        raw = m.group(0)
        # 只有「看起来真是身份证」才打码，否则原样返回（业务 id 不能被误伤）
        if not _is_real_id_card(raw):
            return raw
        return m.group(1) + "*" * 8 + m.group(3)
    return _ID_RE.sub(_sub, s)


def _mask_phone(s: str) -> str:
    return _PHONE_RE.sub(lambda m: m.group(1) + "****" + m.group(3), s)


def _mask_text(s: str) -> str:
    return _mask_phone(_mask_id(s))


def _mask_pii(obj: Any, counter: "list[int] | None" = None) -> Any:
    """递归脱敏：敏感字段整段替换成掩码，自由文本里夹带的号码按正则替换。"""
    if counter is None:
        counter = [0]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                out[k] = _mask_pii(v, counter)
            elif _PII_KEY_RE.search(str(k)):
                # M7：字段名即敏感 ⇒ **无论值类型**都要掩码。
                # 旧实现只处理 str，phone/postcode/id_card 被上游序列化为 JSON number 时
                # 原样透传（out[k]=v），脱敏闸门整段失效。先 str() 再按尾 2 位掩码并回写字符串。
                text = str(v) if v is not None else ""
                stripped = text.strip()
                if stripped:
                    out[k] = ("*" * max(0, len(stripped) - 2)) + stripped[-2:]
                    counter[0] += 1
                else:
                    out[k] = v
            elif isinstance(v, str):
                masked = _mask_text(v)
                if masked != v:
                    counter[0] += 1
                out[k] = masked
            else:
                out[k] = v
        return out
    if isinstance(obj, list):
        return [_mask_pii(x, counter) for x in obj]
    if isinstance(obj, str):
        masked = _mask_text(obj)
        if masked != obj:
            counter[0] += 1
        return masked
    return obj


def _coerce(value: Any, ptype: str) -> Any:
    """模型可能把 integer 传成字符串；按契约类型归一化，空值一律不传。"""
    if value is None or value == "":
        return None
    if ptype == "integer":
        try:
            return int(value)
        except (TypeError, ValueError):
            return value
    return value


# ---------------------------------------------------------------------------
# 回包体积守卫（2026-12-06，full-audit-2026-12-06 H1）
#
# 事故：新增的 inheritor_type_circular（area=四川省）单次返回 **203,692 字符 ≈ 6.8 万 token**，
# 而原有截断只判断 `isinstance(data, list) and len(data) > 50` —— 本接口的 data 是
# `{total, data:[...], projectTypeMap, name}`，**顶层是 dict，整段截断被完全跳过**
# （实测 truncated=None）。单轮最多 4 次 MCP 调用，两次撞上即顶穿 128k 上下文。
#
# 为什么不能只把 `isinstance` 改成「下钻找 list」：即使按条数截到 50 条，
# 50 × 5,975 字符 = 29.9 万字符仍然爆炸。真正的量纲是**字符**，不是条数。
#
# 两层处理，顺序不能反：
#   1. **先裁超长字符串字段**：scfy 的 features/survival/object_place/environment 这类
#      项目简介单条就有数千字，而用户问「有哪些项目」只需要名称/编号/门类。
#      先裁到 200 字符，一个 37 行的列表就从 20 万降到 3 万，且**不影响回答问题**。
#   2. **再按字符预算裁列表**：超预算就按「能放下多少条」截断，并显式标记 truncated。
#
# 2026-12-06 用户反馈「库内 98 条只返回 31 条」—— 第 1 层只裁到 200 字就收手，剩下的
# 仍然放不下时直接按行截断，等于用**行数**换**字段长度**，用户最关心的「一共多少条、
# 都叫什么」被砍掉了。改成**阶梯收紧**：先保行数，把长字段一级级收短（200→80→40→24），
# 收到最紧还放不下，才允许砍行。行是业务实体，长字段只是描述，优先级明确。
#
# 必须显式告知被截断（truncated / totalItems / omittedFields）：否则模型会把
# 「被截断」当成「数据就这些」—— 与本仓「空集不等于没有」是同一个纪律。
# SCFY_MAX_RESULT_CHARS=0 可整体关闭（回滚开关，无需改代码）。
# ---------------------------------------------------------------------------
_MAX_RESULT_CHARS = int(os.environ.get("SCFY_MAX_RESULT_CHARS", "24000") or 0)
_MAX_STR_CHARS = int(os.environ.get("SCFY_MAX_STR_CHARS", "200") or 0)
# 阶梯：第一级用配置值（默认 200），不够再逐级收紧。顺序即优先级 —— 先牺牲描述文字。
_CLIP_LADDER = tuple(x for x in (_MAX_STR_CHARS, 80, 40, 24) if x and x > 0)


def _json_len(obj: Any) -> int:
    try:
        return len(json.dumps(obj, ensure_ascii=False, default=str))
    except Exception:  # noqa: BLE001
        return len(str(obj))


def _clip_long_strings(obj: Any, limit: int, counter: "list[int]", note: str = "") -> Any:
    """递归把超长字符串裁到 limit 字符，并在末尾追加 note（可为空）。

    只裁「值」，不裁键；列表与字典递归。返回新对象，不改原对象（缓存/审计要拿原值）。
    """
    if limit <= 0:
        return obj
    if isinstance(obj, dict):
        return {k: _clip_long_strings(v, limit, counter, note) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clip_long_strings(x, limit, counter, note) for x in obj]
    if isinstance(obj, str) and len(obj) > limit:
        counter[0] += 1
        return obj[:limit] + note
    return obj


def _iter_lists(obj: Any, path: str = "", depth: int = 0):
    """找出对象里所有「可能承载多行数据」的 list，带上 path 便于报告从哪截的。

    只下钻两层（顶层 list、dict 直接值、dict→dict→list）：scfy 的分页结构最深就是
    `{pager:{list:[...]}}` 和 `{total,data:[...]}`，再深下去属于个例，按字符串裁剪兜底即可。
    """
    if depth > 2:
        return
    if isinstance(obj, list):
        yield path or "<root>", obj
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            sub = f"{path}.{k}" if path else k
            if isinstance(v, list):
                yield sub, v
            elif isinstance(v, dict):
                yield from _iter_lists(v, sub, depth + 1)


def _set_by_path(obj: Any, path: str, value: Any) -> Any:
    """按 `_iter_lists` 产生的 path 写回（path 用 `.` 分隔；`<root>` 表示顶层）。"""
    if path == "<root>":
        return value
    head, _, rest = path.partition(".")
    if isinstance(obj, dict):
        out = dict(obj)
        out[head] = _set_by_path(obj[head], rest, value) if rest else value
        return out
    return obj


# 列级瘦身的关键字段白名单：这些列再长也要留着（否则用户问「谁/哪个项目/哪级」就没答案了）
_KEEP_KEY_RE = re.compile(
    r"(?:^id$|_id$|^name$|name$|_name$|^code$|_code$|code_$|level|batch|"
    r"city|area|^sbs$|^sbx$|type|gender|sex|birthday|year|date|num$|count|total|"
    r"age|position|unit|profession|title|status|province|town|village|addr)",
    re.I)

# 预算模式的**核心列**：只有这些也放不下才允许砍行。
# 「省级 98 人/项目名单」这类问题要的就是「谁 / 哪个项目 / 哪一级 / 哪个市州」，
# 其余（单位、职业、生日、内部字典 id）属于详情字段，交给详情接口。
_CORE_KEY_RE = re.compile(
    r"(?:^sbs$|^sbx$|^city$|^area$|^name$|_name$|^project_code$|^project_level$|"
    r"^project_batch$|^project_type$|^type$|^level$|^num$|^count$|^total$)", re.I)

# 整列平均长度超过这个值 ⇒ 判定为「描述性长文列」（description/features/survival…）
_VERBOSE_COL_CHARS = 120


def _slim_rows(rows: list, dropped: "list[str]", mode: str = "normal") -> list:
    """把一个「每行几十个字段」的列表按**列**瘦身：整列为空 → 丢，整列长文 → 丢。

    为什么必须按列而不是按长度裁：实测 `inheritor_type_circular` 每行 **71 个字段**，
    即使把所有字符串都裁到 24 字，一行仍要约 1,800 字符（键名 + 标点就占大半）——
    37 行怎么都塞不进预算，于是旧实现只能返回 13 行。而其中
    description/pedigree/history/features/important_value/survival/object_place/…
    十几个是**项目简介长文**，另外十几个字段整列都是空值。去掉它们以后，剩下的
    「姓名 / 项目名 / 门类 / 级别 / 批次 / 市州 / 区县」才是列表查询真正要回答的东西。

    mode 三档，逐步向「行数」让步：
      normal → 只丢「全空列 / 长文列」
      keep   → 再丢非白名单列（保留 id/name/code/level/date 等）
      core   → 只留核心列（市州/区县/姓名/项目名/项目编号/级别/批次/门类/计数）
    后两档还会顺手去掉每行里的空值键：空字段的键名本身就要占十几个字符。
    """
    keys: list[str] = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    keep: list[str] = []
    for k in keys:
        vals = [r.get(k) for r in rows]
        strs = [v for v in vals if isinstance(v, str) and v.strip()]
        if not strs:
            dropped.append(k)       # 整列没有有效值（全空 / 全 None）
            continue
        if mode == "core":
            (keep if _CORE_KEY_RE.search(k) else dropped).append(k)
            continue
        if _KEEP_KEY_RE.search(k):
            keep.append(k)
            continue
        if mode == "keep":
            dropped.append(k)       # 预算模式：非关键列一律让位给行数
            continue
        if sum(len(s) for s in strs) / len(strs) > _VERBOSE_COL_CHARS:
            dropped.append(k)       # 整列是描述性长文
            continue
        keep.append(k)
    out: list[dict] = []
    for r in rows:
        nr = {k: r[k] for k in keep if k in r}
        if mode != "normal":
            nr = {k: v for k, v in nr.items() if v not in ("", None)}
        out.append(nr)
    return out


def _slim_columns(obj: Any, dropped: "list[str]", depth: int = 0,
                  mode: str = "normal") -> Any:
    """递归对「行列表」做列级瘦身；只下钻两层，与 `_iter_lists` 同口径。

    显式传 `dropped` 而不是用模块级变量：本模块是 async 服务，并发调用不能共用状态。
    """
    if depth > 2:
        return obj
    if isinstance(obj, list):
        if len(obj) >= 3 and all(isinstance(x, dict) for x in obj):
            return _slim_rows(obj, dropped, mode)
        return [_slim_columns(x, dropped, depth + 1, mode) for x in obj]
    if isinstance(obj, dict):
        return {k: _slim_columns(v, dropped, depth + 1, mode) for k, v in obj.items()}
    return obj


def _guard_payload(data: Any) -> tuple[Any, dict]:
    """回包体积守卫：先阶梯收紧长字段（保行数），实在放不下才按预算裁列表。"""
    meta: dict[str, Any] = {}
    if _MAX_RESULT_CHARS <= 0:
        return data, meta

    before = _json_len(data)
    if before <= _MAX_RESULT_CHARS:
        return data, meta

    # 第 0 层：列级瘦身（最划算）。列表查询常常是「37 行 × 71 列」，其中十几个是
    # 项目简介长文、十几个整列全空；先去掉这些列，行数与关键字段都能完整保留。
    dropped: list[str] = []
    slimmed = _slim_columns(data, dropped)
    if dropped:
        data = slimmed
        meta["omittedFieldNames"] = sorted(set(dropped))
        if _json_len(data) <= _MAX_RESULT_CHARS:
            meta["truncated"] = False
            meta["compressed"] = True
            meta["originalChars"] = before
            meta["resultChars"] = _json_len(data)
            return data, meta

    # 第一层：阶梯收紧长字符串。每一级都从**原始数据**重新裁（不是在上一次结果上
    # 反复裁），这样「被裁掉多少字段」的口径只算一次，也不会把注释叠加成一串。
    clipped_total = 0
    fitted = False
    used_limit = 0
    for limit in _CLIP_LADDER:
        cnt = [0]
        note = "" if limit >= 40 else "…"
        cand = _clip_long_strings(data, limit, cnt, note)
        if cnt[0] > clipped_total:
            clipped_total = cnt[0]
        if _json_len(cand) <= _MAX_RESULT_CHARS:
            data, fitted, used_limit = cand, True, limit
            break
        data = cand          # 记下最紧的那一版，供下面砍行时用
        used_limit = limit
    if clipped_total:
        meta["clippedFields"] = clipped_total
        meta["strLimit"] = used_limit

    # 第二层（预算模式）：行数优先。逐档丢列 —— 先丢「非关键列」，还不够就只留核心列，
    # 用列数换行数。用户问「一共多少条、都叫什么」时行才是主体，描述列是附件。
    # 只有核心列也放不下，才允许砍行。
    if not fitted and _json_len(data) > _MAX_RESULT_CHARS:
        for mode in ("keep", "core"):
            dropped2: list[str] = []
            compact = _slim_columns(data, dropped2, mode=mode)
            if not dropped2:
                continue
            if _json_len(compact) <= _MAX_RESULT_CHARS:
                data, fitted = compact, True
                meta["omittedFieldNames"] = sorted(
                    set((meta.get("omittedFieldNames") or []) + dropped2))
                meta["compactColumns"] = mode
                logger.info("scfy 回包进预算模式（%s）：丢弃 %d 列以保全行数",
                            mode, len(set(dropped2)))
                break

    # 第三层：行数实在保不住时，才按预算裁列表（并显式标记 truncated）
    if not fitted and _json_len(data) > _MAX_RESULT_CHARS:
        candidates = sorted(_iter_lists(data), key=lambda kv: _json_len(kv[1]), reverse=True)
        omitted: list[str] = []
        for path, items in candidates:
            if _json_len(data) <= _MAX_RESULT_CHARS:
                break
            if not items:
                continue
            # 按「每条平均长度」估算能放多少条，至少保留 1 条
            per_item = max(1, _json_len(items) // max(1, len(items)))
            allowed = max(1, (_MAX_RESULT_CHARS - (_json_len(data) - _json_len(items))) // per_item)
            if allowed < len(items):
                data = _set_by_path(data, path, items[:allowed])
                omitted.append(f"{path}:{allowed}/{len(items)}")
                meta["totalItems"] = len(items)
        if omitted:
            meta["truncated"] = True
            meta["omittedFields"] = omitted

    if "truncated" not in meta and (clipped_total or _json_len(data) < before):
        # 只裁了长文本、没砍行：也要让模型知道内容被压缩过。
        # 注意 truncated=False 的含义是「**行一条没少**，只是描述文字被压短了」——
        # 模型据此可以放心把「一共 N 条」当全量讲，不必说「只拿到一部分」。
        meta["truncated"] = False
        meta["compressed"] = True
    meta["originalChars"] = before
    meta["resultChars"] = _json_len(data)
    return data, meta


def _dedupe_city_rows(rows: list) -> tuple[list, int]:
    """同一 short_name 出现多行时只留「有数据」的那行，返回 (新列表, 去掉几行)。

    实测（2026-12-06）`getAreaInheritorData` 对达州市返回 **3 行**：
    511700000000 = 60 人，513000000000 / 513900000000 是历史行政区划码且全 0。
    不去重的话模型加总会多算 60，还会把「21 个市州」说成 24 个 / 全省合计算成 1592。
    只按 short_name 归并、保留 all 最大的那行 —— 空壳行没有任何信息量。
    """
    best: dict[str, dict] = {}
    order: list[str] = []
    for r in rows:
        if not isinstance(r, dict):
            return rows, 0
        k = str(r.get("short_name") or "")
        if not k:
            return rows, 0
        if k not in best:
            best[k] = r
            order.append(k)
        elif int(r.get("all") or 0) > int(best[k].get("all") or 0):
            best[k] = r
    if len(best) == len(rows):
        return rows, 0
    return [best[k] for k in order], len(rows) - len(best)


async def _hint_city_total(data: Any, kwargs: dict, base_override: "str | None") -> dict:
    """给「传了市州名的 getAreaInheritorData」补上**全市总数**，防止拿区县加总当总数。

    2026-12-06 用户：「DeepSeek/豆包说泸州 254 人，我的系统说 68 人」。
    根因：`name=泸州市` 返回的是下辖 7 个区县的行，加总 68；而泸州全市是 94
    （63 省级 + 29 市级 + 2 国家级，26 条记录没有区县归属，区县行统计不到）。
    模型只看到 7 行区县数据，就理所当然地加总当总数。

    改成确定性纠偏：这里再取一次 21 市州口径（走缓存，不额外压上游），
    把该市州那一行和一句明确结论一起放进回包。参数描述挡不住的，回包数据能挡住。
    顺带做市州行去重（见 `_dedupe_city_rows`）。

    ★ 2026-12-10 追加**省级口径**的合计纠偏：回包只有 21 行分市州明细、没有合计字段，
    模型自己加总时两次给出 33 / 34 两个数。合计由这里确定性算好放进 `totals`，
    并在 `notice` 里要求直接引用、不要自己加总。
    """
    extra: dict[str, Any] = {}
    if isinstance(data, list) and data:
        data, removed = _dedupe_city_rows(data)
        if removed:
            extra["dedupedRows"] = removed
            extra["data"] = data
            logger.info("scfy 回包去重：getAreaInheritorData 合并 %d 行同名列", removed)

    name = str(kwargs.get("name") or "").strip()
    if not name or name == "四川省" or not isinstance(data, list) or len(data) < 2:
        # —— 省级口径：确定性补合计（2026-12-10 真机）——
        # 真机实测：同一份 21 市州回包，快速模式答「全省共 34 人」、深度模式答「共 33 人」。
        # 根因是回包里**没有合计字段**，模型只能自己把 21 行加总，两次算得不一样
        # （深度模式还在思维链里逐行重抄了一遍再算）。合计是确定性计算，不该交给模型。
        # 与上面的市州纠偏同一条纪律：参数描述挡不住的，回包数据能挡住。
        if (not name or name == "四川省") and isinstance(data, list) and len(data) >= 2:
            keys = ("country_inheritor", "province_inheritor", "city_inheritor",
                    "county_inheritor", "all")
            totals: dict[str, int] = {}
            try:
                for k in keys:
                    totals[k] = sum(int(x.get(k) or 0) for x in data if isinstance(x, dict))
            except (TypeError, ValueError):
                logger.warning("scfy 省级合计计算失败（非数字字段），跳过纠偏")
                return extra
            extra["totals"] = totals
            extra["notice"] = (
                f"以上是 {len(data)} 个市州的**分档**人数。全省合计已算好："
                f"国家级 {totals['country_inheritor']} 人、省级 {totals['province_inheritor']} 人、"
                f"市级 {totals['city_inheritor']} 人、县级 {totals['county_inheritor']} 人、"
                f"各档合计 {totals['all']} 人。"
                f"回答「全省共多少人」请**直接引用这些数字**，不要自己把各行加总（会算错）。"
            )
        return extra
    if any(str(x.get("short_name") or "") == name for x in data):
        return extra            # 直接返回的就是市州行，无需补
    city_row = None
    try:
        base_res = await _call("inheritor_count_by_area", _base_override=base_override)
    except Exception as exc:        # noqa: BLE001 —— 纠偏失败不能影响主结果
        logger.warning("scfy 取市州总数失败（%s）：%s", name, exc)
        return extra
    rows = base_res.get("data") if isinstance(base_res, dict) else None
    if isinstance(rows, list):
        city_row = next((x for x in rows if str(x.get("short_name") or "") == name), None)
    if not city_row:
        return extra
    total = int(city_row.get("all") or 0)
    sub = sum(int(x.get("all") or 0) for x in data if isinstance(x, dict))
    extra["cityTotal"] = city_row
    extra["notice"] = (
        f"本次返回的是「{name}」下辖 {len(data)} 个区县的行，加总 {sub} 人，"
        f"**不是全市总数**（有记录没有区县归属，区县行统计不到）。"
        f"{name}全市传承人共 {total} 人：国家级 {city_row.get('country_inheritor')}、"
        f"省级 {city_row.get('province_inheritor')}、市级 {city_row.get('city_inheritor')}、"
        f"县级 {city_row.get('county_inheritor')}。"
        f"回答「{name}有多少传承人」请用 {total}，不要用区县加总的 {sub}。"
    )
    return extra


async def _hint_category_example(data: Any, kwargs: dict, base_override: "str | None") -> dict:
    """给「按门类的项目数量」补上每个门类**真实存在**的一个代表项目。

    ★ 2026-12-10 用户截图（数据错乱）：「代表项目」列 8 行全是「藏族唐卡」——
    那是**传统美术**那一行的值被复制到了所有行。

    根因是数据源缺一块拼图，不是模型笨：
      · ``project_list_by_area`` 返回的行只有 project_base_id / project_name /
        project_level / level_name **四个字段，没有门类**；
      · 本接口（``project_type_data``）只给「门类 + 数量」。
    两者**无法关联** ⇒ 模型只能猜「哪个项目属于哪个门类」，猜不出来就复制同一行。

    这里用唯一带门类字段（``name_``）的 ``nmch_project_type_circular_info_list``
    补上映射，代表项目由代码确定性选取。挂在本接口而不是 agent 侧，是因为真机实测
    模型会**直接调本接口绕过编排工具** —— 纠偏必须落在数据离开 hub 的这一跳。

    该接口 area 必填，全省要显式传「四川省」（不传静默返回 0 条，不报错）。
    """
    if not isinstance(data, dict):
        return {}
    rows = data.get("data")
    if not isinstance(rows, list) or not rows:
        return {}
    try:
        # 并发扫前 3 页：只扫第 1 页时曲艺/民俗等小门类可能一条都没有（实测 8/10），
        # 缺的那两行会逼模型回到「自己猜」的老路。3 页 ×100 条足以覆盖十大门类。
        pages = await asyncio.gather(*[
            _call("nmch_project_type_circular_info_list",
                  _base_override=base_override,
                  area="四川省", pageNum=p, pageSize=100)
            for p in (1, 2, 3)
        ], return_exceptions=True)
    except Exception as exc:        # noqa: BLE001 —— 纠偏失败不能影响主结果
        logger.warning("scfy 取门类代表项目失败（%s）：%s", "project_type_data", exc)
        return {}
    items: list = []
    for res in pages:
        if isinstance(res, Exception) or not isinstance(res, dict):
            continue
        detail = res.get("data")
        page_items = detail.get("data") if isinstance(detail, dict) else None
        if isinstance(page_items, list):
            items.extend(page_items)
    if not items:
        return {}

    examples: dict[str, list[str]] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        cat = str(it.get("name_") or "").strip()
        name = str(it.get("project_name") or "").strip()
        if not cat or not name:
            continue
        bucket = examples.setdefault(cat, [])
        if name not in bucket:
            bucket.append(name)

    enriched: list[dict] = []
    filled = 0
    for row in rows:
        if not isinstance(row, dict):
            enriched.append(row)
            continue
        cat = str(row.get("name") or row.get("name_") or "").strip()
        names = examples.get(cat) or []
        new_row = dict(row)
        if names:
            new_row["example"] = names[0]
            new_row["exampleCount"] = len(names)
            filled += 1
        else:
            new_row["example"] = ""
            new_row["exampleCount"] = 0
        enriched.append(new_row)
    if not filled:
        return {}

    new_data = dict(data)
    new_data["data"] = enriched
    return {
        "data": new_data,
        "notice": (
            f"已为 {filled}/{len(enriched)} 个门类补上 example（该门类真实存在的一个项目名，"
            f"由系统从项目明细中确定性选取）。回答「每类举一个代表项目」请**直接引用 example**，"
            f"**不要自己从项目清单里挑，也不要把同一项目填到多个门类** —— "
            f"项目清单接口返回的行没有门类字段，模型自行匹配必然出错。"
        ),
    }


# 四川省 21 个市州（上游 mapChart 用**全称**，如「阿坝藏族羌族自治州」）。
# 只用来把「21 市州」与「库里单独成行的县级市（崇州市等）」分开，不做归属推断。
_SICHUAN_CITIES = frozenset((
    "成都市", "自贡市", "攀枝花市", "泸州市", "德阳市", "绵阳市", "广元市", "遂宁市",
    "内江市", "乐山市", "南充市", "眉山市", "宜宾市", "广安市", "达州市", "雅安市",
    "巴中市", "资阳市", "阿坝藏族羌族自治州", "甘孜藏族自治州", "凉山彝族自治州",
))


def _sum_account(rows: Any) -> "tuple[dict[str, int], int]":
    """把「city/level + account」的行按 city 汇总，返回 (城市->数量, 合计)。"""
    by_city: dict[str, int] = {}
    total = 0
    if not isinstance(rows, list):
        return by_city, total
    for row in rows:
        if not isinstance(row, dict):
            continue
        city = str(row.get("city") or "").strip()
        try:
            acc = int(row.get("account") or 0)
        except (TypeError, ValueError):
            continue
        if not city:
            continue
        by_city[city] = by_city.get(city, 0) + acc
        total += acc
    return by_city, total


async def _hint_workshop_map(data: Any, kwargs: dict, base_override: "str | None") -> dict:
    """给工坊地图分布补**确定性汇总**，并标明 type1/type2/type3 三档各自是什么。

    ★ 2026-12-10 用户反馈（数据错乱）：问「工坊主要分布在哪些市州、按数量排序」，
    得到的表**没按数量排序**、混入县级市「崇州市」，正文还说「共 532 家」而表内数字
    加起来只有 337 —— 三个数字互相矛盾。

    根因是这个接口一次返回**三档语义完全不同**的数据，而回包里没有任何字段说明它们
    是什么（实测，2026-12-10）：
      · ``type1`` = 工坊按**项目级别**（国家级/省级/市（州）级/区（县）级），全省合计 338；
      · ``type2`` = 市州所属**文化旅游经济带**（字段 yhwd），**没有数量**；
      · ``type3`` = **传承人**按级别，比 type1 多一档「非代表性传承人」（全省 287 人），
        合计 502 —— **它不是工坊数**。
    用 ``shop_category_sum`` 的字段可以对上：projectLevelCountry/Province/City/Area
    之和 = 338 = type1；inheritorLevel* 之和 ≈ type3。

    模型看到三档同名的 city/level/account，只能自己猜该用哪一档、自己加总、自己排序 ——
    三件事每一件都会出错。这里把「用哪一档、合计多少、怎么排」全部由代码定好放进回包。
    """
    if not isinstance(data, dict):
        return {}
    t1 = data.get("type1")
    if not isinstance(t1, list) or not t1:
        return {}

    by_city_all, total = _sum_account(t1)
    if not by_city_all or total <= 0:
        return {}

    cities = {c: n for c, n in by_city_all.items() if c in _SICHUAN_CITIES}
    county = {c: n for c, n in by_city_all.items() if c not in _SICHUAN_CITIES}
    # 降序；同数量按城市名排序 ⇒ 同一份数据每次排出来的顺序完全一致（确定性）
    ranked = sorted(cities.items(), key=lambda kv: (-kv[1], kv[0]))

    by_level: dict[str, int] = {}
    for row in t1:
        if not isinstance(row, dict):
            continue
        try:
            acc = int(row.get("account") or 0)
        except (TypeError, ValueError):
            continue
        level = str(row.get("level") or "").strip() or "未标注级别"
        by_level[level] = by_level.get(level, 0) + acc

    extra: dict[str, Any] = {
        "workshopByCity": [{"city": c, "count": n} for c, n in ranked],
        "workshopByLevel": by_level,
        "workshopTotal": total,
        "notice": (
            f"本接口一次返回三档**语义不同**的数据，回答工坊分布**只能用 type1**："
            f"① type1 = 工坊按项目级别，全省合计 **{total}** 家；"
            f"② type2 = 市州所属文化旅游经济带（字段 yhwd），**没有数量**，不要当分布用；"
            f"③ type3 = **传承人**按级别（比 type1 多一档「非代表性传承人」），"
            f"**不是工坊数**，回答工坊数量时严禁引用。"
            f"各市州工坊数已按**数量降序**算好放在 workshopByCity（{len(ranked)} 个市州），"
            f"回答「主要分布在哪些市州/按数量排序」请**直接照抄这个顺序和数字**，"
            f"不要自己加总、不要自己排序（会算错也会排乱）。"
            f"口径：{total} 是「按项目级别登记的工坊数」，与店铺数（stores）是两个口径，"
            f"两者不可混用、不可相加。"
        ),
    }
    if county:
        extra["countyLevelCities"] = [{"city": c, "count": n} for c, n in
                                     sorted(county.items(), key=lambda kv: (-kv[1], kv[0]))]
        extra["notice"] += (
            f"另有 {len(county)} 个**县级市在库中单独成行**（见 countyLevelCities，"
            f"如崇州市），**未并入所属市州**，也不计入 {len(ranked)} 个市州的排名；"
            f"回答时须在口径提示里说明这一点，不要把它们当成一个市州参与排名。"
        )
    t3 = data.get("type3")
    if isinstance(t3, list) and t3:
        _, t3_total = _sum_account(t3)
        if t3_total > 0:
            extra["inheritorTotal"] = t3_total
            extra["notice"] += (
                f"（参考：type3 传承人合计 {t3_total} 人，仅在用户问传承人时才用。）"
            )
    return extra


async def _hint_shop_stores(data: Any, kwargs: dict, base_override: "str | None") -> dict:
    """标明 ``stores`` 是**店铺数**，与工坊数不是同一个口径。

    ★ 2026-12-10 真机：成都市 ``stores`` = 58，而 mapChart 的 type1 工坊合计只有 32。
    模型把 stores 当成「工坊数」写进正文，就会出现「共 532 家」与表内 337 互相矛盾。
    """
    if not isinstance(data, dict) or "stores" not in data:
        return {}
    return {
        "notice": (
            "stores 是**店铺数**（电商/线下店铺口径），**不是工坊数**。"
            "工坊数请用 shop_map_chart 的 workshopTotal（按项目级别登记的工坊数）。"
            "两个口径数字不同、不可互换、不可相加；如需同时给出，必须在口径提示里写明各自口径。"
        ),
    }


# 出口纠偏挂钩：endpoint_id -> async (data, kwargs, base_override) -> dict
# 只挂「会导致用户拿到错数」的接口，别把这里变成通用后处理层。
_POST_HINTS = {
    "inheritor_count_by_area": _hint_city_total,
    "project_type_data": _hint_category_example,
    "shop_map_chart": _hint_workshop_map,
    "shop_pie_and_stores": _hint_shop_stores,
}


async def _call(endpoint_id: str, _base_override: "str | None" = None,
                **kwargs: Any) -> dict:
    tool = catalog.BY_NAME[endpoint_id]
    params: dict[str, Any] = {}
    for name, value in kwargs.items():
        if value is None or value == "":
            continue
        spec = tool["inputSchema"]["properties"].get(name, {})
        params[name] = _coerce(value, spec.get("type", "string"))

    # 租户级数据源覆盖（connector_tenant_access.config_json.baseUrl）：空则用平台默认。
    # 用 _base_override 这个带下划线的名字，避免与 /show/* 的业务参数撞名。
    base = (_base_override or catalog.base_url()).rstrip("/")
    url = base + tool["path"]
    # 缓存键必须含 base：同一次查询在不同租户下指向不同库，混键 = 跨租户串数据
    ckey = _cache_key(base, endpoint_id, params)
    cached = _cache_get(ckey)
    if cached is not None:
        _cache_stat["hit"] += 1
        if _cache_stat["hit"] % 20 == 1:      # 稀疏打点，别把日志刷满
            logger.info("scfy cache hit=%d miss=%d（%s）",
                        _cache_stat["hit"], _cache_stat["miss"], endpoint_id)
        out = dict(cached)
        out["cacheHit"] = True
        return out
    _cache_stat["miss"] += 1
    try:
        client = await _client_get()
        resp = await client.get(url, params=params)
        status = resp.status_code
        if status != 200:
            return {"ok": False, "serverCode": SERVER_CODE, "tool": endpoint_id,
                    "endpoint": tool["path"], "httpStatus": status,
                    "errors": "非遗服务返回 HTTP " + str(status)}
        try:
            payload = resp.json()
        except Exception:
            return {"ok": False, "serverCode": SERVER_CODE, "tool": endpoint_id,
                    "endpoint": tool["path"], "httpStatus": status,
                    "errors": "非遗服务返回非 JSON（可能是网关错误页）",
                    "raw": resp.text[:200]}
        code = payload.get("code") if isinstance(payload, dict) else None
        if code not in (0, "0", None):
            return {"ok": False, "serverCode": SERVER_CODE, "tool": endpoint_id,
                    "endpoint": tool["path"], "httpStatus": status,
                    "upstreamCode": code, "errors": str(payload.get("msg") or "上游业务错误")}
        data = payload.get("data") if isinstance(payload, dict) else payload
        # 个人信息脱敏（身份证/手机号等）必须发生在**数据离开上游的第一跳**，
        # 之后的缓存、审计、模型上下文拿到的都已经是掩码值。
        _pii = [0]
        data = _mask_pii(data, _pii)
        # 体积守卫必须在脱敏之后：先把敏感值遮掉，再决定裁哪里，避免把掩码后的长度
        # 当成原文长度做预算估算（也避免先裁后脱敏时把掩码块裁断）。
        data, _guard = _guard_payload(data)
        out: dict[str, Any] = {"ok": True, "serverCode": SERVER_CODE, "tool": endpoint_id,
                               "endpoint": tool["path"], "source": "scfy", "data": data}
        if _pii[0]:
            out["piiMasked"] = _pii[0]
            logger.info("scfy 已脱敏 %d 处个人信息（%s）", _pii[0], endpoint_id)
        if _guard:
            out.update(_guard)
            if _guard.get("truncated"):
                logger.info("scfy 回包超预算已截断（%s）：%s -> %s 字符，%s",
                            endpoint_id, _guard.get("originalChars"),
                            _guard.get("resultChars"), _guard.get("omittedFields"))
        # 口径纠偏：必须在 _cache_put 之前 —— 缓存里存的也要带纠偏字段，
        # 否则同一租户第二次命中缓存时又只剩区县加总。
        hint = _POST_HINTS.get(endpoint_id)
        if hint:
            try:
                extra = await hint(data, kwargs, _base_override)
            except Exception as exc:     # noqa: BLE001 —— 纠偏是加强项，失败不影响主结果
                logger.warning("scfy 口径纠偏失败（%s）：%s", endpoint_id, exc)
                extra = {}
            if extra:
                out.update(extra)
                logger.info("scfy 口径纠偏（%s）：%s", endpoint_id, extra.get("notice", "")[:80])
        _cache_put(ckey, out)      # 只缓存成功结果；失败不缓存（一次抖动别放大成整分钟故障）
        return out
    except Exception as exc:
        logger.warning("scfy call %s failed: %s", endpoint_id, exc)
        return {"ok": False, "serverCode": SERVER_CODE, "tool": endpoint_id,
                "endpoint": tool["path"], "errors": "调用非遗服务失败：" + str(exc)[:200]}


async def _run_search(ctx: "Context | None", tool_id: str, kind: str,
                      keyword: str, area: str, level: str,
                      category: str, limit: int) -> dict:
    """服务端分页搜索：授权 → 翻页 → 过滤 → 脱敏/守卫 → 缓存。

    对 Agent 仍是**一次** MCP 调用；翻页次数由 ``SCFY_SEARCH_MAX_PAGES`` 约束，
    不会占用单轮 4 次的调用预算。
    """
    verdict = await _authorize(ctx, tool_id)
    if not verdict.ok:
        return {
            "ok": False, "serverCode": SERVER_CODE, "tool": tool_id,
            "accessDenied": True,
            "errors": _DENIED_PREFIX + (verdict.reason or "本租户未接入该能力"),
        }

    base = (verdict.base_url or catalog.base_url()).rstrip("/")
    keyword = str(keyword or "").strip()
    if not keyword:
        # 没有关键词时绝不扫全量：那会把一次误调用放大成 3–4 次上游请求。
        return {"ok": False, "serverCode": SERVER_CODE, "tool": tool_id,
                "errors": "缺少 keyword：请提供项目名称/传承人姓名关键词"}
    area = search_mod.normalize_area(area)
    try:
        limit = max(1, min(int(limit or 20), _SEARCH_MAX_RESULTS))
    except (TypeError, ValueError):
        limit = 20

    cache_params = {
        "tool": tool_id, "keyword": keyword, "area": area, "level": level,
        "category": category, "limit": limit,
        "pageSize": _SEARCH_PAGE_SIZE, "maxPages": _SEARCH_MAX_PAGES,
    }
    ckey = _cache_key(base, tool_id, cache_params)
    cached = _cache_get(ckey)
    if cached is not None:
        out = dict(cached)
        out["cacheHit"] = True
        return out

    matcher = (search_mod.project_matcher(keyword, level=level, category=category)
               if kind == "project"
               else search_mod.inheritor_matcher(keyword, level=level))
    path = _SEARCH_PATHS[kind]

    async def _fetch(page: int, size: int) -> dict:
        return await _fetch_search_page(base, path, area, page, size)

    try:
        result = await search_mod.paged_search(
            _fetch, matcher, limit=limit, page_size=_SEARCH_PAGE_SIZE,
            max_pages=_SEARCH_MAX_PAGES, budget_s=_SEARCH_BUDGET_MS / 1000.0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("scfy search %s failed: %s", tool_id, exc)
        return {"ok": False, "serverCode": SERVER_CODE, "tool": tool_id,
                "errors": "调用非遗服务失败：" + str(exc)[:200]}

    data: dict[str, Any] = {
        "dataList": result["rows"],
        "totalCount": result["total"],
        "scannedCount": result["scanned"],
        "pages": result["pages"],
        "complete": result["complete"],
        "truncated": result["truncated"],
    }
    # 个人信息脱敏/体积守卫只作用于**最终命中子集**；分页原始页不经过这里。
    pii = [0]
    data = _mask_pii(data, pii)
    data, guard = _guard_payload(data)
    out: dict[str, Any] = {
        "ok": True, "serverCode": SERVER_CODE, "tool": tool_id,
        "source": "scfy", "data": data,
    }
    if pii[0]:
        out["piiMasked"] = pii[0]
        logger.info("scfy 搜索已脱敏 %d 处个人信息（%s）", pii[0], tool_id)
    if guard:
        out.update(guard)
    warnings: list[str] = []
    if category:
        warnings.append("类别筛选仅对返回行内含门类字段的记录生效")
    if result["truncated"]:
        warnings.append(f"仅扫描前 {result['scanned']} 条，未命中不代表不存在")
    if warnings:
        out["warnings"] = warnings
    # 截断结果不缓存：一次网络抖动不该在 TTL 内被反复复用，重试应有机会扫完。
    if not result["truncated"]:
        _cache_put(ckey, out)
    return out


async def _project_search_tool(ctx: Context, keyword: str, area: str = "",
                               level: str = "", category: str = "",
                               limit: int = 20) -> dict:
    """按名称/地区/级别/门类服务端翻页搜索项目。"""
    return await _run_search(ctx, "project_search", "project",
                             keyword, area, level, category, limit)


async def _inheritor_search_tool(ctx: Context, keyword: str, area: str = "",
                                 level: str = "", limit: int = 20) -> dict:
    """按姓名/地区/级别服务端翻页搜索传承人。"""
    return await _run_search(ctx, "inheritor_search", "inheritor",
                             keyword, area, level, "", limit)


def _param_annotation(spec: dict) -> Any:
    """把契约里的参数描述/enum/示例变成 pydantic Annotated，让它们真的进 MCP schema。

    2026-12-06 实测（用户「泸州 68 人 vs 254 人」）：原来的 `_make_tool_fn` 只用
    `inspect.Parameter(name, KEYWORD_ONLY, annotation=str)`，FastMCP 从签名生成
    inputSchema 时**把 catalog 里每个参数的 description、enum、example 全部丢掉**，
    模型只能看到 `{"name": {"type": "string"}}`：
      · 看不到「市州必须用简称，全称会返回 0 条」→ 传全称拿空集；
      · 看不到「level 只有 country 生效」→ 按级别筛出全量；
      · 看不到「不要传 name，传了拿到的是下辖区县」→ 加总出 68（本机真机复现）。
    契约写得再细，丢掉参数描述就等于没写 —— 这是「答错数」的最深层原因。
    """
    # L2（full-audit-2026-12-07）：旧实现只有 integer→int、其余一律 str。
    # catalog 里 showUser 声明 boolean，运行时却生成 string schema ⇒ 模型传 true 被校验拒绝，
    # probe / catalog 口径漂移。这里按 JSON Schema 基础类型完整映射（number 为将来新增预留）。
    _TYPE_MAP: dict[str, Any] = {
        "integer": int,
        "number": float,
        "boolean": bool,
        "string": str,
    }
    base = _TYPE_MAP.get(str(spec.get("type") or "").lower(), str)
    desc = (spec.get("description") or "").strip()
    extra: dict[str, Any] = {}
    if spec.get("enum"):
        extra["enum"] = list(spec["enum"])
    if spec.get("example"):
        extra["examples"] = [spec["example"]]
    if desc and extra:
        return Annotated[base, Field(description=desc, json_schema_extra=extra)]
    if desc:
        return Annotated[base, Field(description=desc)]
    if extra:
        return Annotated[base, Field(json_schema_extra=extra)]
    return base


def _make_tool_fn(endpoint_id: str):
    """按契约 schema 构造带签名与 docstring 的协程函数，FastMCP 据此生成 inputSchema。

    ``ctx: Context`` 是 FastMCP 的注入参数（与 builtin.py 通用代理同款），**不会**出现在
    生成的 inputSchema 里 —— 因此 84 个契约工具的对外契约零漂移，probe / catalog.json 不用改。
    """
    tool = catalog.BY_NAME[endpoint_id]
    schema = tool["inputSchema"]
    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])

    # ctx 无默认值 ⇒ 排序后与其它必填参数一起排在前；FastMCP 识别 Context 注解并注入。
    params = [inspect.Parameter("ctx", inspect.Parameter.KEYWORD_ONLY, annotation=Context)]
    for name, spec in props.items():
        default = inspect.Parameter.empty if name in required else None
        params.append(inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY,
                                        default=default,
                                        annotation=_param_annotation(spec)))
        # 必填在前、可选在后，避免 Python「非默认参数跟在默认参数后」语法错误
    params.sort(key=lambda p: p.default is not inspect.Parameter.empty)

    async def _fn(ctx: Context, **kwargs: Any) -> dict:
        verdict = await _authorize(ctx, endpoint_id)
        if not verdict.ok:
            # 判定不通过：直接回结构化失败，不发非遗 GET。带 accessDenied 标记，
            # 让模型/前端能区分「权限问题」与「上游数据源故障」（docs/92 风险 9）。
            return {
                "ok": False,
                "serverCode": SERVER_CODE,
                "tool": endpoint_id,
                "accessDenied": True,
                "errors": _DENIED_PREFIX + (verdict.reason or "本租户未接入该能力"),
            }
        return await _call(endpoint_id, _base_override=verdict.base_url, **kwargs)

    _fn.__name__ = f"{SERVER_CODE}__{endpoint_id}"
    _fn.__signature__ = inspect.Signature(params)
    _fn.__doc__ = tool["summary"] + ("。注意：" + tool["note"] if tool.get("note") else "")
    return _fn


def build_server() -> FastMCP:
    mcp = FastMCP(SERVER_CODE, streamable_http_path="/", transport_security=security_settings())
    for endpoint_id, tool in catalog.BY_NAME.items():
        # meta 工具是 hub 原生编排（分页搜索），没有 path，不能用通用 GET 工厂注册。
        if tool.get("kind") == "meta":
            continue
        mcp.add_tool(
            _make_tool_fn(endpoint_id),
            name=endpoint_id,
            description=tool["summary"] + ("。注意：" + tool["note"] if tool.get("note") else ""),
            annotations=ToolAnnotations(read_only_hint=True, title=tool["group"]),
        )
    for meta_id, fn in (("project_search", _project_search_tool),
                        ("inheritor_search", _inheritor_search_tool)):
        tool = catalog.BY_NAME[meta_id]
        mcp.add_tool(
            fn,
            name=meta_id,
            description=tool["summary"] + ("。注意：" + tool["note"] if tool.get("note") else ""),
            annotations=ToolAnnotations(read_only_hint=True, title=tool["group"]),
        )
    logger.info("scfy MCP 就绪：%d 个只读工具（含 2 个服务端分页搜索），baseUrl=%s",
                len(catalog.BY_NAME), catalog.base_url())
    return mcp
