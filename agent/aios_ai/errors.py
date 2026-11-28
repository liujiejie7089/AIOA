"""统一错误载荷（agent 侧，docs/73）。

与 Java `cn.aios.common.error.ErrorCode` **同一套码、同一套字段**：
`{code, category, message, suggestion, retryable, errorId}`。
前端只看这一份结构，因此「Java 抛的错」和「agent 抛的错」长得一样。

铁律
----
1. **原始信息只进日志**。上游返回的 JSON（含 request_id、密钥片段、模型名）、
   Python 异常类名与堆栈，一律不得出现在响应/事件帧里 —— 用户看不懂，还泄漏内部细节。
2. **每条错误都要有「下一步」**（suggestion）。写不出建议，说明这类错误还没想清楚。
3. **errorId 是给运维对账的**：优先用上游 `request_id`，没有就用本次 trace / run_id，
   用户报「错误编号 xxx」，日志里能直接 grep 到。
4. **文案里承诺了「错误编号」，载荷里就必须真有编号**。2026-11-07 用户截图：
   「重试一次；仍失败请把错误编号发给管理员」——一个编号都没有，因为旧版
   `facade` 用 `getattr(exc, "trace_id", None)` 取编号，普通异常恒为 None，
   `error_payload` 的 `if error_id` 又把字段整个丢掉。故默认 suggestion 不再提编号，
   需要编号的场景一律走 `stream_payload()` / `internal_payload()` 动态拼。
"""
from __future__ import annotations

import re
from typing import Any

# ---------------------------------------------------------------------------
# 码表（与 Java ErrorCode 对齐；agent 只用到其中一部分）
# ---------------------------------------------------------------------------
CATEGORY_VALIDATION = "VALIDATION"
CATEGORY_AUTHENTICATION = "AUTHENTICATION"
CATEGORY_PERMISSION = "PERMISSION"
CATEGORY_NOT_FOUND = "NOT_FOUND"
CATEGORY_CONFLICT = "CONFLICT"
CATEGORY_RATE_LIMIT = "RATE_LIMIT"
CATEGORY_UPSTREAM = "UPSTREAM"
CATEGORY_INTERNAL = "INTERNAL"

# code -> (category, 默认文案, 建议)
CATALOG: dict[str, tuple[str, str, str]] = {
    "BAD_REQUEST": (CATEGORY_VALIDATION, "请求内容不合法，本次操作没有执行",
                    "补齐必填项、检查格式后重试"),
    "GUARD_REJECTED": (CATEGORY_VALIDATION, "这次请求被安全护栏拦下了",
                       "把问题拆小一点、去掉疑似越权的指令后重试"),
    "PERMISSION_DENIED": (CATEGORY_PERMISSION, "当前账号没有这个操作的权限",
                          "换用有权限的账号，或让管理员为你开通"),
    "MODEL_UPSTREAM_ERROR": (CATEGORY_UPSTREAM, "模型服务本次没有返回结果",
                             "稍后重试；连续失败请让管理员在「模型配置」里做连通性校验"),
    # 402 / Insufficient Balance：旧版落到 MODEL_UPSTREAM_ERROR，用户只看到
    # 「模型服务本次没有返回结果」，完全不知道是**账户没钱了**（2026-11-07 真机实测）。
    "MODEL_BALANCE_INSUFFICIENT": (CATEGORY_UPSTREAM, "模型账号余额不足，本次没有生成结果",
                                  "请管理员在「模型配置」里给该账号充值，或切换为其他可用模型"),
    # 2026-11-27 真机：火山方舟账号没开通模型时回 HTTP 404 + code=ModelNotOpen。
    # 旧逻辑只看 404 就报「模型已下线或不存在」，管理员会去改模型名（白忙）——
    # 实际要做的是到供应商控制台**开通模型**，或换一个已开通的模型。
    "MODEL_NOT_ACTIVATED": (CATEGORY_UPSTREAM, "该账号尚未开通这个模型",
                            "到供应商控制台开通该模型（或换成已开通的模型名）后重新校验"),
    "MODEL_NOT_FOUND": (CATEGORY_UPSTREAM, "配置的模型已下线或不存在",
                        # 不给 `/models` 这类接口路径：用户看到的是「下一步做什么」，
                        # 而不是去调哪个端点（接口细节只进日志）。
                        "管理员在「模型配置」里把模型名换成供应商当前提供的名称"
                        "（在供应商控制台的模型列表里能看到）"),
    # 401/403 里「Key 本身无效」与「Key 有效但没这个权限」下一步动作不同：
    # 前者去重填 Key，后者去开权限。2026-11-29 用户要求把这两类分开报。
    "MODEL_KEY_INVALID": (CATEGORY_UPSTREAM, "模型 API Key 无效，鉴权被拒绝",
                          "到「我的 → 模型账号」重新填写该账号的 API Key"
                          "（纯英文数字，不要带中文或空格）；或改用平台默认模型"),
    "MODEL_AUTH_FAILED": (CATEGORY_UPSTREAM, "模型密钥无效或没有调用权限",
                          "到「我的 → 模型账号」检查这个账号的 API Key；或改用平台默认模型"),
    "MODEL_QUOTA_EXCEEDED": (CATEGORY_UPSTREAM, "模型调用配额已用完",
                             "等配额重置后再试；长期不够请管理员提高额度，或换用其他模型"),
    # 熔断不是「上游报错」，而是本进程主动拒绝再打上游（见 llm/resilience.py）。
    # 文案必须说清「不是你的问题、也不是配置错」，否则用户会反复重试。
    "MODEL_CIRCUIT_OPEN": (CATEGORY_UPSTREAM, "该模型连续多次失败，已临时停止调用",
                           "等几十秒后自动恢复；长期如此请管理员在「模型配置」里做连通性校验，"
                           "或切换到其他模型"),
    "MODEL_RATE_LIMITED": (CATEGORY_UPSTREAM, "模型调用过于频繁",
                           "等几十秒再试；长期不足请让管理员提高额度"),
    "MODEL_TIMEOUT": (CATEGORY_UPSTREAM, "模型响应超时",
                      "稍后重试；把问题拆小一点（或减少附件）"),
    # 只在「已经吐过正文、中途断流」时用，且必须经 stream_payload() 带上编号。
    "MODEL_STREAM_ERROR": (CATEGORY_UPSTREAM, "生成过程中断，内容可能不完整",
                           "重试一次；连续失败请联系管理员"),
    "CONNECTOR_ERROR": (CATEGORY_UPSTREAM, "连接的外部应用调用失败",
                        "到「连接器」确认状态为「已连接」，必要时重新授权"),
    "INTERNAL_ERROR": (CATEGORY_INTERNAL, "服务内部出错了，本次操作没有完成",
                       "稍后重试；连续失败请联系管理员"),
}

MAX_MESSAGE = 200

_STACK_LINE = re.compile(r"(?m)^\s*(?:File |at )\S.*$")
_FQCN = re.compile(r"\b(?:[A-Za-z_][\w$]*\.){2,}[A-Za-z_$][\w$]*\b")
_SQL = re.compile(r"(?is)\b(select|insert\s+into|update\s+\w+\s+set|delete\s+from|"
                  r"create\s+table|alter\s+table|drop\s+table)\b.{0,180}")
_PATH = re.compile(r"(?:(?:[A-Za-z]:\\|/)[\w.\-]+){2,}[\\/]?[\w.\-]*")
_SECRET = re.compile(r"(?i)\b(sk-[A-Za-z0-9_\-]{6,}|Bearer\s+[A-Za-z0-9._\-]{8,}|"
                     r"(?:password|passwd|pwd|api[_-]?key|secret|token)\s*[=:]\s*[^\s,;\"'}]{3,})")
_REQUEST_ID = re.compile(r'"?request_id"?\s*[:=]\s*"?([A-Za-z0-9\-]{8,})"?')

MODEL_NOT_FOUND_HINTS = ("no longer available", "not found", "does not exist",
                         "model_not_found", "unknown model")

# 「账号未开通模型」：火山方舟回 404 + code=ModelNotOpen；其他家措辞类似。
# 必须**先于** 404/not found 判断，否则会被误报成「模型名写错了」。
_NOT_ACTIVATED_HINTS = ("modelnotopen", "model_not_open", "not activated",
                        "please activate", "has not been activated",
                        "未开通", "尚未开通")

# 上游「余额不足」措辞：DeepSeek 用 402 + Insufficient Balance，其余供应商用
# quota/credit/arrears。命中即给管理员一个可执行的下一步，而不是泛化的「没返回结果」。
_BALANCE_HINTS = ("insufficient balance", "insufficient_balance", "balance is not enough",
                  "余额不足", "额度已用完", "no credit", "arrears",
                  "account has no balance",
                  # Kimi（月之暗面）账号被停用时返回 429 + "account has been suspended"：
                  # 状态码看着像「限流」，实际是永久故障，重试 3 次只会把报错从 1s 拖到几十秒
                  # （2026-11-27 现场实测）。同类措辞一并收进来，统一走不可重试的余额/停用分支。
                  "suspended", "account suspended", "account disabled", "账号已被停用")

# 「Key 本身无效」：各家用词不同，但都指向「重填 Key」这一个动作。
# 判在 401/403 分支内部，命中才细分为 MODEL_KEY_INVALID，否则仍是 MODEL_AUTH_FAILED。
_INVALID_KEY_HINTS = ("invalid api key", "invalid_api_key", "invalidapikey",
                      "incorrect api key", "api key not valid", "invalid api-key",
                      "invalid token", "authentication fails",
                      "密钥无效", "api key 无效", "api-key 无效")

# 「配额耗尽」与「余额不足」是两件事：前者是套餐额度用完（等重置/提额），
# 后者是账户没钱（去充值）。混成一个码会导致建议给错。
_QUOTA_HINTS = ("quota exceeded", "quota_exceeded", "insufficient_quota",
                "exceeded your current quota", "quota has been exceeded",
                "out of quota", "配额已用完", "配额不足", "超出配额",
                "free tier", "trial quota")

# 图内未分类异常的归类（只看异常类名，不 import httpx/asyncio，保持本模块零依赖）。
_TIMEOUT_EXC_HINTS = ("timeout", "timedout")
_TRANSPORT_EXC_HINTS = ("connect", "readerror", "writeerror", "transport", "protocol",
                        "network", "ssl", "socket", "remotedisconnected", "brokenpipe")


def mask_secrets(text: str | None) -> str | None:
    """日志用：保留结构，抹掉密钥形态的串。"""
    if not text:
        return text
    return _SECRET.sub(lambda m: m.group()[:4] + "***", text)


def sanitize(text: Any, fallback: str) -> str:
    """把异常/上游消息洗成可展示的一句话；洗空了就用兜底文案。"""
    if text is None:
        return fallback
    s = str(text)
    s = _STACK_LINE.sub(" ", s)
    s = mask_secrets(s) or ""
    s = _SQL.sub(" ", s)
    s = _FQCN.sub("", s)
    s = _PATH.sub("", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" :;,，。、\t\n'\"")
    if not s:
        return fallback
    return s[:MAX_MESSAGE] + ("…" if len(s) > MAX_MESSAGE else "")


def error_id_of(raw: str | None) -> str | None:
    """从上游 body 里抽 request_id（DeepSeek/MiniMax 都有），供用户报给运维。"""
    if not raw:
        return None
    m = _REQUEST_ID.search(raw)
    return m.group(1) if m else None


def error_payload(code: str, message: str | None = None, suggestion: str | None = None,
                  retryable: bool = False, error_id: str | None = None) -> dict:
    """构造统一错误载荷（只含可外发字段）。

    字段分两层，**同值同源，不另造文案**：

    * 稳定外壳（2026-11-29 起，供调用方/自动化直接判）：`success` / `error` / `msg`；
    * 既有契约（docs/73，前端与 Java 都在用）：`code` / `category` / `message` /
      `suggestion` / `retryable` / `errorId`。

    `error` 取码而非人话：码是稳定标识，人话放 `msg`（与 `message` 同值）。
    只加字段、不改既有字段语义，因此老前端不受影响。
    """
    category, default_message, default_suggestion = CATALOG.get(
        code, (CATEGORY_INTERNAL, "服务内部出错了", "稍后重试；仍失败请联系管理员"))
    text = sanitize(message, default_message) if message else default_message
    out: dict[str, Any] = {
        "success": False,
        "error": code,
        "msg": text,
        "code": code,
        "category": category,
        "message": text,
        "suggestion": suggestion or default_suggestion,
        "retryable": bool(retryable),
    }
    if error_id:
        out["errorId"] = error_id
    return out


def upstream_payload(status: int, raw: str | None, model: str | None = None) -> dict:
    """上游非 200 → 统一载荷。**raw 只用于判类型与抽 request_id，不外发。**"""
    text = (raw or "").lower()
    rid = error_id_of(raw)
    if status in (401, 403):
        # 细分「Key 无效」与「Key 有效但无权限」：前者重填 Key，后者开权限。
        # 403 一般意味着鉴权通过但服务端拒绝（地域/权限），仍归 AUTH_FAILED。
        if status == 401 and any(h in text for h in _INVALID_KEY_HINTS):
            return error_payload("MODEL_KEY_INVALID", None, None, retryable=False, error_id=rid)
        return error_payload("MODEL_AUTH_FAILED", None, None, retryable=False, error_id=rid)
    # 未开通优先于「模型不存在」：两者都可能是 404，但下一步动作完全不同
    # （开通模型 vs 改模型名）。火山方舟的 ModelNotOpen 就是这一类。
    if any(h in text for h in _NOT_ACTIVATED_HINTS):
        name = f"「{model}」" if model else ""
        return error_payload(
            "MODEL_NOT_ACTIVATED",
            f"该账号尚未开通模型{name}",
            f"到供应商控制台开通模型{name}（或换成已开通的模型名）后重新校验",
            retryable=False, error_id=rid)
    # **模型下线优先于余额**：MiniMax 的 404 响应体里同时带
    # `insufficient_balance` 与 `no longer available`（2026-11-07 管理端截图），
    # 先判余额会把「换个当前有效的模型名」误报成「去充值」，管理员白忙一场。
    if status == 404 or any(h in text for h in MODEL_NOT_FOUND_HINTS):
        name = f"「{model}」" if model else ""
        return error_payload(
            "MODEL_NOT_FOUND",
            f"配置的模型{name}已下线或不存在",
            f"请管理员在「模型配置」里把模型名{name}换成供应商当前提供的名称"
            "（在供应商控制台的模型列表里能看到），无需改代码即可生效",
            retryable=False, error_id=rid)
    # **配额耗尽优先于余额不足**：部分供应商在同一 body 里既写 quota 又写 balance，
    # 而两者的下一步完全不同（等重置/提额 vs 去充值）。配额用完重试也不会好，
    # 因此 retryable=False —— 否则用户要白等 3 次退避才看到真正原因。
    if any(h in text for h in _QUOTA_HINTS):
        return error_payload("MODEL_QUOTA_EXCEEDED", None, None, retryable=False, error_id=rid)
    # 402 不属于任何 retryable 集合；充值前重试没有意义，且必须把「余额不足」说清楚。
    if status == 402 or any(h in text for h in _BALANCE_HINTS):
        return error_payload("MODEL_BALANCE_INSUFFICIENT", None, None,
                             retryable=False, error_id=rid)
    if status == 429:
        return error_payload("MODEL_RATE_LIMITED", None, None, retryable=True, error_id=rid)
    if status in (408, 504):
        return error_payload("MODEL_TIMEOUT", None, None, retryable=True, error_id=rid)
    if status >= 500:
        return error_payload("MODEL_UPSTREAM_ERROR", None, None, retryable=True, error_id=rid)
    return error_payload("MODEL_UPSTREAM_ERROR", None, None, retryable=False, error_id=rid)


def internal_payload(trace_id: str | None = None) -> dict:
    """兜底 5xx：对外零信息。有编号才在文案里提编号，没编号绝不空口承诺（L2）。"""
    suggestion = (f"稍后重试；仍失败请把错误编号 {trace_id} 发给管理员" if trace_id
                  else "稍后重试；连续失败请联系管理员")
    return error_payload("INTERNAL_ERROR", None, suggestion,
                         retryable=True, error_id=trace_id)


def stream_payload(run_id: str | None = None, trace_id: str | None = None) -> dict:
    """**已经吐过正文、中途断流**时才有资格说「内容可能不完整」，且必带编号。

    与 `internal_payload` 同口径：suggestion 里出现的编号与载荷的 errorId 是同一个值，
    用户把它报给管理员，日志按该值 grep 即可定位。
    """
    eid = trace_id or run_id
    suggestion = (f"重试一次；仍失败请把错误编号 {eid} 发给管理员"
                  if eid else "重试一次；连续失败请联系管理员")
    return error_payload("MODEL_STREAM_ERROR", None, suggestion,
                         retryable=True, error_id=eid)


def exception_payload(exc: BaseException, run_id: str | None = None,
                      trace_id: str | None = None) -> dict:
    """图内未分类异常 → **按类型给出准确的码**，且每条都带可报障编号。

    旧版一律 `MODEL_STREAM_ERROR`，把 402 余额不足、连接失败、代码 bug
    全都说成「生成过程中断，内容可能不完整」，用户既不知道发生了什么，也拿不到编号。
    """
    eid = trace_id or run_id
    name = type(exc).__name__.lower()
    if any(h in name for h in _TIMEOUT_EXC_HINTS):
        return error_payload("MODEL_TIMEOUT", None, None, retryable=True, error_id=eid)
    if any(h in name for h in _TRANSPORT_EXC_HINTS):
        return error_payload("MODEL_UPSTREAM_ERROR", None,
                             "稍后重试；连续失败请让管理员检查模型服务连通性",
                             retryable=True, error_id=eid)
    return internal_payload(eid)
