"""上游模型调用层：OpenAI 兼容 /chat/completions 的流式与非流式两种打法。

原寄居在 `app/core/agent_runtime.py`。独立出来的理由：
  - 这是**协议适配**（HTTP + SSE 分片重组），与「智能体怎么决策」无关；
  - 换编排框架（如 LangGraph）时，这一层不该跟着重写；
  - `app/main.py` 的 `/internal/v1/complete`（非流式单轮补全）也复用它，
     若留在运行时里会造成「非流式端点依赖智能体运行时」的倒挂依赖。

调用方只关心：拿到 assistant message（含 tool_calls）与 usage。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import AsyncIterator
from dataclasses import replace as _replace
from urllib.parse import urlparse

import httpx

from aios_ai.llm.resilience import (
    BREAKER,
    KeyRing,
    auth_status,
    fingerprint,
    mark_key_bad,
    mark_key_good,
)

logger = logging.getLogger("aios.ai.llm")

# OpenAI 兼容 /chat/completions 的 SSE 行前缀与结束标记
_DATA_PREFIX = "data: "
_DONE_MARK = "[DONE]"

# 值得重试的上游状态码。MiniMax 的 5xx 多为瞬时故障（实测 2026-10-31：
# `HTTP 500 {"type":"server_error","message":"unknown error, 999 (1000)"}`，
# 同一份请求体隔几秒重发就 200）。原先一遇 500 就直接把裸 JSON 甩给用户，
# 用户看到的是「生成失败：{...request_id...}」，实际什么都没做错。
_RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


def _proxy_env_present() -> bool:
    """环境是否显式配了 HTTP(S) 代理。

    本机沙箱代理端口会随会话变化；agent 进程只在启动时读一次 env，
    旧端口失效后每条模型请求都得到 `ProxyError: 502 Bad Gateway`。
    重试若继续复用同一个带代理的 client，三次必然全挂 —— 需要直连兜底。
    生产环境通常不配代理，本函数返回 False，行为逐字不变。
    """
    return bool(any(os.environ.get(k) for k in
                    ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")))


def _assert_ascii_key(api_key: str) -> None:
    """模型 Key 必须是 ASCII：HTTP 头只能承载 latin-1，中文会在 httpx 编码时炸。

    2026-11-29 生产事故：`UnicodeEncodeError: 'ascii' codec can't encode characters
    in position 9-12` —— 用户把含中文的描述填进了「模型账号 → API Key」，
    `Authorization: Bearer <key>` 在 httpx `_normalize_header_value` 编码时抛异常，
    被 facade 兜底成 `MODEL_STREAM_ERROR`，界面只说「生成过程中断」，管理员完全
    不知道是 Key 填错了（错误编号也定位不到具体账号）。

    这里在发请求**之前**拦下，映射成 `MODEL_AUTH_FAILED`（401 分支），文案明确
    指向「我的 → 模型账号 → API Key」，且 **retryable=False**（重试一万次也不会
    让中文变成合法 Header）。原始 Key 绝不写日志，只记长度与非 ASCII 字符数。
    """
    try:
        api_key.encode("ascii")
    except UnicodeEncodeError as exc:
        bad = sum(1 for ch in api_key if ord(ch) > 127)
        logger.warning(
            "模型 api_key 含 %d 个非 ASCII 字符（len=%d, first_bad=%d）："
            "HTTP Authorization 头无法编码，按 MODEL_AUTH_FAILED 处理；"
            "请管理员在模型账号里重填纯 ASCII 的 Key",
            bad, len(api_key), exc.start,
        )
        # status=401 走 upstream_payload 的 MODEL_AUTH_FAILED 分支（retryable=False）
        raise UpstreamError(401, "api_key contains non-ASCII characters", None) from None


def _max_attempts(provider=None) -> int:
    """总尝试次数（含首次）。优先级：模型配置 > 环境变量 AIOS_MODEL_RETRY_ATTEMPTS > 3。"""
    if provider is not None:
        try:
            n = int(getattr(provider, "retry_attempts", 0) or 0)
            if n > 0:
                return max(1, min(n, 5))
        except (TypeError, ValueError):
            pass
    try:
        n = int(os.environ.get("AIOS_MODEL_RETRY_ATTEMPTS", "3"))
    except ValueError:
        n = 3
    return max(1, min(n, 5))


def _request_timeout(provider) -> float:
    """单次上游请求超时（秒）：模型配置优先，缺省 120。"""
    try:
        t = float(getattr(provider, "timeout_seconds", 0) or 0)
    except (TypeError, ValueError):
        t = 0
    return t if t > 0 else 120.0


def _sampling_params(provider, temperature: float, max_tokens: int | None = None,
                     reasoning_effort: str | None = None) -> dict:
    """组装采样参数：**只在配了值时才下发**。

    为什么「0 不下发」而不是「下发 0」：多数 OpenAI 兼容网关把 top_p=0 当非法参数
    直接 400，把 max_tokens=0 当「不要输出」。所以 0/NULL 一律视为「沿用供应商默认」，
    这也是两端表单里 0 的含义（docs/72 §2）。
    """
    body: dict = {"temperature": float(temperature)}
    top_p = getattr(provider, "top_p", None)
    if top_p not in (None, ""):
        try:
            v = float(top_p)
            if 0 < v <= 1:
                body["top_p"] = v
        except (TypeError, ValueError):
            pass
    tokens = max_tokens if max_tokens not in (None, 0) else int(getattr(provider, "max_tokens", 0) or 0)
    if tokens and int(tokens) > 0:
        body["max_tokens"] = int(tokens)
    pp = float(getattr(provider, "presence_penalty", 0) or 0)
    if pp:
        body["presence_penalty"] = pp
    fp = float(getattr(provider, "frequency_penalty", 0) or 0)
    if fp:
        body["frequency_penalty"] = fp
    # 推理档位：显式传参优先，否则用模型配置里的值；都没有就不下发。
    # ★ 2026-12-11：下发前按 `_supports_reasoning_effort` 收窄 —— 显式配了
    #   `AIOS_DEEP_REASONING_EFFORT` 时不再要求模型配置先声明该字段（否则旋钮恒空转），
    #   但仍不允许对不认这个字段的网关下发（会 400）。
    effort = reasoning_effort if reasoning_effort is not None else getattr(provider, "reasoning_effort", "")
    if effort and _supports_reasoning_effort(provider) and not _effort_known_unsupported(provider):
        body["reasoning_effort"] = str(effort)
    return body


def _supports_reasoning_effort(provider) -> bool:
    """这个网关认不认 `reasoning_effort`（下发前必须判，否则不认识的网关直接 400）。

    两条判据任一成立即可：
      1. 管理端在模型配置里**显式声明**过该字段 ⇒ 网关认（那是运营的判断）；
      2. base_url 指向 DeepSeek —— 官方文档明确支持 `reasoning_effort: low/high/max`
         且**默认 high**（https://api-docs.deepseek.com/guides/thinking_mode）。
         注意：DeepSeek 思考模式**不支持** temperature / presence_penalty /
         frequency_penalty（传了不报错但不生效），故压 effort 是它唯一的官方提速手段。
      3. ★ 2026-12-11：火山方舟同样支持（`doubao-seed` 系列 low/medium/high）。
         原先只认 deepseek ⇒ 生产配的 `AIOS_DEEP_REASONING_EFFORT=low` 恒空转，
         深度模式在豆包上照样满速思考。**但 `reasoning_effort` 没有 400 兜底**，
         所以这次同时补上兜底（见 `_post_stream_once` / `_post_non_stream_once`）
         与进程内记忆，才敢扩大下发范围。
    """
    if str(getattr(provider, "reasoning_effort", "") or "").strip():
        return True
    host = (urlparse(str(getattr(provider, "base_url", "") or "")).hostname or "").lower()
    return ("deepseek" in host
            or host.endswith(".volces.com") or host == "volces.com"
            or host.startswith("ark."))


# 「该网关不接受 reasoning_effort」的进程内记忆（与 thinking 同款，TTL 1 小时）。
_EFFORT_UNSUPPORTED: dict[tuple[str, str], float] = {}


def _remember_effort_unsupported(provider, err_text: str) -> None:
    """同样只在响应体确实提到该字段时才登记 —— 400 也可能是别的原因。"""
    if "reasoning_effort" not in (err_text or "").lower():
        return
    _EFFORT_UNSUPPORTED[_thinking_unsupported_key(provider)] = time.monotonic()


def _effort_known_unsupported(provider) -> bool:
    hit = _EFFORT_UNSUPPORTED.get(_thinking_unsupported_key(provider))
    if hit is None:
        return False
    if time.monotonic() - hit > _THINKING_UNSUPPORTED_TTL:
        _EFFORT_UNSUPPORTED.pop(_thinking_unsupported_key(provider), None)
        return False
    return True


def _gateway_supports_thinking_switch(provider) -> bool:
    """这个网关认不认 `thinking: {"type": "disabled"}`（下发前必须判，不认的会 400）。

    ★ 2026-12-11 生产事故：原先只认 base_url 含 `deepseek`，结果**火山方舟被漏掉** ——
    方舟的 `thinking` 默认值是 `{"type":"enabled"}`（豆包默认就思考），不显式关就是
    「关思考」完全没生效。生产日志铁证：`doubao-seed-2-1-lite-260915 chunks=377
    visible=0` ⇒ 快速模式 27.8s 全花在思维链上，正文只挤出 2 字，兜底成
    「本次生成被时限中断」。关掉连接器时也一样（联网检索那一轮同理）。

    两条判据任一成立即可（宁可多下发一次：真有 400 会走「去掉重发」+ 记忆，不会崩）：
      1. **主机名**指向已知支持方：DeepSeek、火山方舟（`*.volces.com` / `ark.*`）。
         注意不能裸匹配 `ark` —— 讯飞星火是 `spark.xfyun.cn`，会误伤。
      2. **模型名**自报家门：`doubao-*` / `deepseek-*`。这条是为**中转网关**留的
         （base_url 是自建 one-api 之类，看不出后端是谁，但 model 名露馅）。
         带 `/` 的 `org/name` 形式**不算** —— 那是聚合网关（SiliconFlow 等）的写法，
         它们用的是 `enable_thinking` 布尔而不是这个对象形式。
    """
    base_url = str(getattr(provider, "base_url", "") or "")
    host = (urlparse(base_url).hostname or "").lower()
    if "deepseek" in host:
        return True
    if host.endswith(".volces.com") or host == "volces.com" or host.startswith("ark."):
        return True
    model = str(getattr(provider, "model", "") or "").lower()
    if "/" in model:
        return False
    return model.startswith(("doubao-", "deepseek-"))


# 「该网关不接受 thinking=disabled」的进程内记忆（2026-12-11）。
# 400 兜底重发本来就能保证不崩，但快速模式只有 12s 时限 —— 每轮先吃一次 400
# 再重发是实打实的损失，记下来之后同网关直接不发。
# TTL 1 小时：网关后来升级支持了会自动再试，不永久锁死（同「答案缓存是进程内的」
# 那条纪律：进程内状态，重启即清空）。
_THINKING_UNSUPPORTED: dict[tuple[str, str], float] = {}
_THINKING_UNSUPPORTED_TTL = 3600.0


def _thinking_unsupported_key(provider) -> tuple[str, str]:
    host = (urlparse(str(getattr(provider, "base_url", "") or "")).hostname or "").lower()
    return (host, str(getattr(provider, "model", "") or "").lower())


def _remember_thinking_unsupported(provider, err_text: str) -> None:
    """只有响应体**确实提到 thinking** 才登记 —— 400 也可能是别的原因（messages 非法等），
    那种情况登记了会把「不支持」误判成永久事实。"""
    if "thinking" not in (err_text or "").lower():
        return
    _THINKING_UNSUPPORTED[_thinking_unsupported_key(provider)] = time.monotonic()


def _thinking_known_unsupported(provider) -> bool:
    hit = _THINKING_UNSUPPORTED.get(_thinking_unsupported_key(provider))
    if hit is None:
        return False
    if time.monotonic() - hit > _THINKING_UNSUPPORTED_TTL:
        _THINKING_UNSUPPORTED.pop(_thinking_unsupported_key(provider), None)
        return False
    return True


def _forget_thinking_unsupported() -> None:
    """清空记忆（单测用；线上不调）。"""
    _THINKING_UNSUPPORTED.clear()


def _thinking_off_params(provider) -> dict:
    """关掉思考时附加的请求字段（2026-12-10；2026-12-11 扩到火山方舟）。

    对**认这个开关的网关**下 `thinking: {"type": "disabled"}`：
      · DeepSeek：官方开关。实测 deepseek-flash 下发后首字 0.71s / 总 1.02s / 零
        reasoning 片；不下发则 7.66s、1251 片思维链（且**思维链会计入 max_tokens**，
        正文常被整段挤没，真机表现就是「表格只剩表头 + 回答已简化」）。
      · 火山方舟：同样支持 `enabled` / `disabled` / `auto`，**默认 `enabled`** ——
        不下发就是没关（2026-12-11 生产事故根因，见 `_gateway_supports_thinking_switch`）。

    不认识的网关发了会 400，所以按 `_gateway_supports_thinking_switch` 收窄；
    真被拒时 `_post_stream_once` / `_post_non_stream_once` 还有一次「去掉参数重发」
    的兜底，并把该网关记进 `_THINKING_UNSUPPORTED`，后续轮次不再白吃一次 400。
    """
    if not getattr(provider, "thinking_off", False):
        return {}
    if not _gateway_supports_thinking_switch(provider):
        return {}
    if _thinking_known_unsupported(provider):
        return {}
    return {"thinking": {"type": "disabled"}}


def _backoff_seconds(attempt_index: int) -> float:
    """指数退避：0.8s / 1.6s（不引入随机抖动，便于测试断言）。"""
    return 0.8 * (2 ** attempt_index)


class UpstreamError(RuntimeError):
    """上游模型非 200：转 MODEL_* 系列（其余异常仍归 MODEL_STREAM_ERROR）。

    2026-11-04 起不再自带「用户文案」，改为交给 `aios_ai.errors.upstream_payload()`
    统一映射 —— 文案与错误码只在一处维护，避免「Java 说 A、agent 说 B」。
    """

    def __init__(self, status: int, text: str, model: str | None = None):
        super().__init__(f"status={status} {text[:200]}")
        self.status = status
        self.text = text
        self.model = model

    @property
    def retryable(self) -> bool:
        """是否值得退避重试：**状态码只是候选，最终以统一载荷为准**。

        2026-11-27 现场：Kimi 账号被 suspended 后上游回 429，旧逻辑只看状态码就
        连试 3 次（每次都等上游完整返回 + 0.8s/1.6s 退避），用户要多等几十秒才拿到
        「账号不可用」。`errors.upstream_payload()` 已经能从响应体认出 suspended /
        余额不足并标 `retryable=False`，这里必须跟着它走 —— 否则「文案说去充值、
        后台却还在重试」，口径分裂。

        500 + 瞬时错误仍按原样重试（MiniMax 的 `unknown error, 999` 隔几秒重发即 200）。
        """
        return self.status in _RETRYABLE_STATUS and bool(self.payload.get("retryable"))

    @property
    def payload(self) -> dict:
        """统一错误载荷（可外发）：只含 code/category/message/suggestion/retryable/errorId。"""
        from aios_ai import errors as err

        return err.upstream_payload(self.status, self.text, self.model)

    @property
    def error_code(self) -> str:
        return str(self.payload["code"])

    @property
    def user_message(self) -> str:
        """给人看的一句话（向后兼容旧调用点）。原始 JSON 只进日志。"""
        return str(self.payload["message"])


def _accumulate_tool_call(acc: dict[int, dict], delta_call: dict) -> None:
    """流式 tool_calls 是分片到达的（name 一段、arguments 多段），按 index 累加拼接。"""
    idx = int(delta_call.get("index") or 0)
    slot = acc.setdefault(idx, {"id": "", "type": "function",
                                "function": {"name": "", "arguments": ""}})
    if delta_call.get("id"):
        slot["id"] = delta_call["id"]
    fn = delta_call.get("function") or {}
    if fn.get("name"):
        slot["function"]["name"] += fn["name"]
    if fn.get("arguments"):
        slot["function"]["arguments"] += fn["arguments"]


def _pkey(provider) -> str:
    """provider 的熔断/日志标识。测试桩可能没有 key 字段，故用 getattr 兜底。"""
    return str(getattr(provider, "key", "") or "default").strip().lower() or "default"


def _key_candidates(provider, primary: str) -> list[str]:
    """本次调用可尝试的 Key 序列（去重保序）。

    备用 Key 来自环境变量 `<API_KEY_ENV>_BACKUP`（逗号分隔），例如：

        DEEPSEEK_API_KEY_BACKUP="sk-bbb,sk-ccc"

    为什么放环境变量而不是数据库：Key 是凭据，落库就要再配一套加密与轮换；
    多 Key 目前属于「运维级兜底」，放部署环境最简单，也不会被库备份带出去。
    没有配 `_BACKUP` 时行为与改动前完全一致（只有一把 Key）。

    ⚠ **用户自带凭证时不追加平台备用 Key**（2026-12-05 审查发现）：`primary` 若是
    用户自己注册的账号 Key，再把平台 `_BACKUP` 拼进轮换，等于用户的请求会去消耗平台
    额度、并在用户不知情的情况下用平台身份发出去（反过来也一样：平台 Key 轮换里会混进
    一把属于某个用户的 Key）。凭证模式的语义是「这次运行就用这一把」，所以只给 primary。
    """
    out: list[str] = []
    if getattr(provider, "api_key_value", ""):
        k = (primary or "").strip()
        return [k] if k else []
    env_name = str(getattr(provider, "api_key_env", "") or "").strip()
    backups = os.getenv(f"{env_name}_BACKUP", "") if env_name else ""
    for raw in (primary, *backups.split(",")):
        k = (raw or "").strip()
        if k and k not in out:
            out.append(k)
    return out


def _usable_provider(key: str, exclude: str):
    """把一个候选 key 变成可用的 Provider；任何一项不合格就返回 None（并说明原因）。"""
    key = (key or "").strip().lower()
    if not key or key == exclude:
        return None
    try:
        from aios_ai.llm import resolve
        p = resolve(key)
    except Exception as exc:  # noqa: BLE001 — 单个候选解析失败不影响其他候选
        logger.warning("降级候选 %s 解析失败：%s", key, exc)
        return None
    if p is None:
        return None
    # resolve() 对「未注册 / 已停用」会**静默回落默认模型**。若不在这里挡住，
    # 候选表里写的是 A，实际又跑回默认 B —— 看起来降级成功，其实压根没换。
    if _pkey(p) != key:
        logger.warning("降级候选 %s 不可用（resolve 回落到了 %s）", key, _pkey(p))
        return None
    if str(getattr(p, "driver", "")) == "echo" or not p.api_key():
        logger.warning("降级候选 %s 不可用（echo 兜底或未配置 Key）", key)
        return None
    return p


def _fallback_candidates(provider, limit: int = 3) -> list:
    """模型**真的**不可用时的降级候选（按优先级），最多 limit 个。

    1. `AIOS_MODEL_FALLBACK_REF` 显式指定的那个（运维口径优先，与旧行为逐字兼容）；
    2. 管理端**连通性校验通过**的其他模型，按 sort 升序（与界面顺序一致）。

    第 2 条是 2026-12-09 新增。旧逻辑只认环境变量：没配 FALLBACK_REF 就完全不降级，
    于是真机上出现过「默认模型余额耗尽 ⇒ 每轮 402 ⇒ 全站不可用，而库里另外两个模型
    明明能打通」的情况 —— 要靠运维**提前预知**并配好环境变量才能救。
    可用性不该依赖这种预知，所以补上「自动切到已校验的模型」。

    为什么限制个数：每多试一个就要多等一次上游响应（超时模型尤其慢），
    用户等不起；3 个足够覆盖「默认挂了 + 首选备用也挂了」的常见情形。
    """
    me = _pkey(provider)
    out: list = []
    seen: set[str] = {me}

    def _add(key: str) -> None:
        k = (key or "").strip().lower()
        if not k or k in seen:
            return
        p = _usable_provider(k, me)
        if p is not None:
            out.append(p)
            seen.add(k)

    ref = (os.getenv("AIOS_MODEL_FALLBACK_REF", "") or "").strip().lower()
    if ref:
        _add(ref)
    try:
        from aios_ai.llm import fallback_keys
        for key in fallback_keys(me):
            if len(out) >= limit:
                break
            _add(key)
    except Exception as exc:  # noqa: BLE001 — 候选算不出来不能反过来打断主流程
        logger.warning("降级候选列表计算失败：%s", exc)
    return out[:limit]


class CircuitOpenError(UpstreamError):
    """熔断开路：本进程主动拒绝再打上游，**不是上游报错**。

    继承 `UpstreamError` 是为了让 facade / app 里既有的 `except UpstreamError`
    分支原样接住，不必再改一处异常处理；载荷换成 MODEL_CIRCUIT_OPEN 且不可重试。
    """

    def __init__(self, provider_key: str, reason: str, model: str | None = None):
        super().__init__(503, f"circuit open: {reason}", model)
        self.provider_key = provider_key
        self.reason = reason

    @property
    def payload(self) -> dict:
        from aios_ai import errors as err

        return err.error_payload("MODEL_CIRCUIT_OPEN", None, None, retryable=False)

    @property
    def error_code(self) -> str:
        return "MODEL_CIRCUIT_OPEN"


async def _stream_primary(client_http: httpx.AsyncClient, provider, api_key: str,
                          messages: list[dict], tools: list[dict] | None,
                          temperature: float = 0.3,
                          max_tokens: int | None = None) -> AsyncIterator[tuple]:
    """流式推理一轮，**带瞬时可重试**：先产出 ("delta", text) ×N，最后 ("done", message, usage)。

    为什么用流式替代「非流式取回后本地切片」：本地切片只是把等待时间挪到了第一个
    delta 之前，用户在长回答上仍要干等整段生成完；流式让首字延迟等于上游首个分片
    的到达时间。事件契约（message.delta ×N）保持不变，前端零改动。

    重试边界（关键）
    ----------------
    只在「一个 delta 都还没吐出去」时重试。一旦已经把正文推给用户，再发一遍
    就是同一段回答出现两次 —— 那比重试失败更糟。5xx/429 是在读第一个分片之前
    抛的（`resp.status_code != 200` 的检查在循环之前），所以天然安全；
    但**中途断流**（已经 yield 过 delta 再抛 UpstreamError/网络错）必须原样抛出。
    """
    attempts = _max_attempts(provider)
    ring = KeyRing(_key_candidates(provider, api_key))
    if not ring:
        # 全部 Key 都在冷却：等价于「鉴权全挂」，再打上游也是白打
        raise UpstreamError(401, "all api keys are cooling down after auth failures",
                            getattr(provider, "model", None))
    if ring.cooling:
        logger.warning("模型 %s 有 %d 个 Key 处于鉴权冷却，本次跳过（%s）",
                       _pkey(provider), len(ring.cooling),
                       ",".join(fingerprint(k) for k in ring.cooling))

    last_auth: UpstreamError | None = None
    # 外层遍历 Key（鉴权失败就换下一把），内层做有限退避重试（临时故障）。
    # 两者的等待语义不同：换 Key 立即进行，退避只发生在同一个 Key 的临时故障上。
    for key in ring.keys:
        try:
            _assert_ascii_key(key)
        except UpstreamError as exc:      # 备用 Key 也可能是中文，按该 Key 鉴权失败处理
            last_auth = exc
            mark_key_bad(key, reason="non-ascii")
            continue
        for attempt in range(attempts):
            emitted = False
            try:
                async for item in _post_stream_once(client_http, provider, key,
                                                    messages, tools, temperature,
                                                    max_tokens):
                    if item[0] in ("delta", "think"):
                        emitted = True      # 已经吐过内容就不许重试（think 也算，否则会重复推理段）
                    yield item
                mark_key_good(key)
                BREAKER.record_success(_pkey(provider))
                return
            except UpstreamError as exc:
                if auth_status(exc.status):
                    last_auth = exc
                    mark_key_bad(key, reason=f"HTTP {exc.status}")
                    logger.warning("模型 %s 鉴权失败（status=%s, key=%s）：不重试，尝试备用 Key",
                                   _pkey(provider), exc.status, fingerprint(key))
                    break                   # 换 Key，不退避
                transient = bool(exc.retryable) and not auth_status(exc.status)
                # 已经吐过正文：换 Key/重试都会让同一段回答出现两次，比失败更糟
                if emitted or not transient or attempt == attempts - 1:
                    if transient:
                        BREAKER.record_failure(_pkey(provider))
                    raise
                logger.warning("上游模型 HTTP %s（第 %d/%d 次尝试）⇒ %.1fs 后重试：%s",
                               exc.status, attempt + 1, attempts,
                               _backoff_seconds(attempt), exc)
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                # 连接层失败同理：只在没吐过正文时重试。
                # ★ 2026-12-09 真机（run_20261209211346_830420）：本机代理端口
                # 变更后 httpx 仍持有旧代理 ⇒ 三次重试全是 ProxyError 502，
                # 用户看到「生成过程中断」。模型 API 公网可直连（实测），
                # 所以在**代理层失败且未吐任何内容**时立刻直连补一次，
                # 不再白等两次退避（对首字时延也有帮助）。一旦已吐 delta/think
                # 就绝不重试，避免两段不同来源内容拼在一起。
                can_direct = (not emitted and isinstance(exc, httpx.ProxyError)
                              and _proxy_env_present())
                if emitted or attempt == attempts - 1 or can_direct:
                    if not can_direct:
                        BREAKER.record_failure(_pkey(provider))
                        raise
                    logger.warning("代理连接失败（%s）⇒ 直连重试一次", exc)
                    try:
                        async with httpx.AsyncClient(timeout=_request_timeout(provider)) as direct:
                            async for item in _post_stream_once(
                                    direct, provider, key, messages, tools,
                                    temperature, max_tokens):
                                if item[0] in ("delta", "think"):
                                    emitted = True
                                yield item
                        mark_key_good(key)
                        BREAKER.record_success(_pkey(provider))
                        logger.warning("代理不可用 ⇒ 已通过直连完成模型请求")
                        return
                    except (httpx.TransportError, httpx.TimeoutException, UpstreamError) as dex:
                        BREAKER.record_failure(_pkey(provider))
                        logger.warning("直连重试仍失败：%s", dex)
                        raise dex from exc
                logger.warning("上游模型连接失败（第 %d/%d 次尝试）⇒ %.1fs 后重试：%s",
                               attempt + 1, attempts, _backoff_seconds(attempt), exc)
            await asyncio.sleep(_backoff_seconds(attempt))

    if last_auth is not None:
        raise last_auth
    raise UpstreamError(401, "no usable api key", getattr(provider, "model", None))


async def _post_stream(client_http: httpx.AsyncClient, provider, api_key: str,
                       messages: list[dict], tools: list[dict] | None,
                       temperature: float = 0.3,
                       max_tokens: int | None = None) -> AsyncIterator[tuple]:
    """流式入口：熔断检查 → 主模型（多 Key + 有限重试）→ 失败按配置降级。

    「只影响本次任务」的落地点就在这一层：任何上游异常都在这里被收敛成
    `UpstreamError`（带统一载荷），由 facade 转成 error + run.failed 事件；
    不会冒出未捕获异常，不会退出进程，也不会波及其他并发 run。
    """
    # 请求头编码校验最先做：中文 Key 重试多少次都一样（retryable=False）。
    _assert_ascii_key(api_key)
    ok, why = BREAKER.allow(_pkey(provider))
    if not ok:
        raise CircuitOpenError(_pkey(provider), why, getattr(provider, "model", None))
    # H3：allow() 放行的半开探测必须在**所有**出口释放 _probing，否则该 provider
    # 永久卡在「已有探测在途」。finally 覆盖成功 / 鉴权失败 / 降级 / 中途断流全部路径；
    # end_probe 幂等，与 record_success/record_failure 里的 discard 不冲突。
    try:
        emitted = False
        try:
            async for item in _stream_primary(client_http, provider, api_key,
                                              messages, tools, temperature, max_tokens):
                if item[0] in ("delta", "think"):
                    emitted = True
                yield item
            return
        except UpstreamError as exc:
            if emitted:
                raise          # 已产出正文：换模型会把两段不同模型的回答拼在一起
            cands = _fallback_candidates(provider)
            if not cands:
                raise
            last_err = exc
            logger.warning("模型 %s 失败（%s）⇒ 依次尝试降级候选 %s",
                           _pkey(provider), exc.error_code, [_pkey(c) for c in cands])

        # ★ 逐个候选尝试（2026-12-09）：旧逻辑只试一个 FALLBACK_REF，没配就完全不降级。
        # 每个候选都要重新判 emitted —— 一旦这个候选已经吐出正文，就不能再换下一个，
        # 否则用户会看到两段不同模型的回答被硬拼在一起。
        for fb in cands:
            started = False
            try:
                async for item in _stream_primary(client_http, fb, fb.api_key(),
                                                  messages, tools, temperature, max_tokens):
                    if item[0] in ("delta", "think"):
                        started = True
                    yield item
                logger.warning("模型 %s 不可用，已自动降级到 %s 完成本轮回答",
                               _pkey(provider), _pkey(fb))
                return
            except UpstreamError as exc2:
                if started:
                    raise
                last_err = exc2
                logger.warning("降级候选 %s 也失败（%s）⇒ 试下一个",
                               _pkey(fb), exc2.error_code)
        raise last_err
    finally:
        BREAKER.end_probe(_pkey(provider))


async def _post_stream_once(client_http: httpx.AsyncClient, provider, api_key: str,
                            messages: list[dict], tools: list[dict] | None,
                            temperature: float,
                            max_tokens: int | None = None) -> AsyncIterator[tuple]:
    """单次流式请求（不含重试）。"""
    body: dict = {"model": provider.model, "messages": messages, "stream": True,
                  "stream_options": {"include_usage": True}}
    body.update(_sampling_params(provider, temperature, max_tokens))
    body.update(_thinking_off_params(provider))
    if tools:
        body["tools"] = tools
    url = provider.base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
               "Accept": "text/event-stream"}

    content_parts: list[str] = []
    acc: dict[int, dict] = {}
    usage: dict = {}
    finish_reason: str = ""
    async with client_http.stream("POST", url, json=body, headers=headers,
                                  timeout=_request_timeout(provider)) as resp:
        if resp.status_code != 200:
            try:
                raw = await resp.aread()
                text = raw.decode("utf-8", "ignore") if isinstance(raw, (bytes, bytearray)) else str(raw)
            except Exception:  # 读不出 body 也要带上状态码，便于定位
                text = ""
            # 「关思考」/「推理档位」被网关拒（400/422）⇒ 去掉重发一次，绝不因为一个
            # 可选开关让整轮失败。两个字段都在 body 时一并去掉（都是可选优化，去掉无损）。
            _bad_think = "thinking" in body
            _bad_eff = "reasoning_effort" in body
            if resp.status_code in (400, 422) and (_bad_think or _bad_eff):
                logger.warning("上游不接受可选参数（%s，thinking=%s reasoning_effort=%s）"
                               "⇒ 去掉重发：%s", resp.status_code, _bad_think, _bad_eff,
                               (text or "")[:160])
                _p2 = provider
                if _bad_think:
                    _remember_thinking_unsupported(provider, text)
                    _p2 = _replace(_p2, thinking_off=False)
                if _bad_eff:
                    _remember_effort_unsupported(provider, text)
                    _p2 = _replace(_p2, reasoning_effort="")
                async for item in _post_stream_once(
                        client_http, _p2, api_key, messages, tools, temperature, max_tokens):
                    yield item
                return
            raise UpstreamError(resp.status_code, text, getattr(provider, "model", None))
        async for line in resp.aiter_lines():
            if not line or not line.startswith(_DATA_PREFIX):
                continue
            payload = line[len(_DATA_PREFIX):].strip()
            if payload == _DONE_MARK:
                break
            try:
                chunk = json.loads(payload)
            except json.JSONDecodeError:
                continue
            # 与 _post_non_stream_once 同口径：MiniMax 流式也会在分片里带 base_resp 错误
            # （HTTP 200 + base_resp.status_code=1000）。不判它就会「成功」收口成空回答。
            base = chunk.get("base_resp") or {}
            if base.get("status_code") not in (None, 0):
                raise UpstreamError(int(base.get("status_code") or 500),
                                    f"base_resp={base.get('status_code')} "
                                    f"{base.get('status_msg') or ''}",
                                    getattr(provider, "model", None))
            if isinstance(chunk.get("usage"), dict) and chunk["usage"]:
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                # finish_reason 只有最后一个分片有值（"stop" / "length" / "tool_calls"）。
                # "length" 说明撞到 max_tokens：正文是被硬切开的，调用方必须按「截断」处理，
                # 否则快速模式会出现「列举到一半就没了、还没有任何提示」（2026-12-09 真机）。
                _fr = choice.get("finish_reason")
                if _fr:
                    finish_reason = str(_fr)
                delta = choice.get("delta") or {}
                # 思维链：DeepSeek reasoner / Qwen3 thinking 等模型把推理过程放在
                # reasoning_content（部分网关只叫 reasoning）。2026-11-27 之前这里直接丢掉，
                # 于是「思考模式」在用户端永远无内容可显示 —— 属于数据在、展示链路断。
                # 单独作为 "think" 通道下发，**不进正文**：正文有字数统计、落库、引用抽取，
                # 把推理混进去会污染回答与计费口径。
                think = delta.get("reasoning_content") or delta.get("reasoning")
                if think:
                    yield ("think", think)
                piece = delta.get("content")
                if piece:
                    content_parts.append(piece)
                    yield ("delta", piece)
                for call in delta.get("tool_calls") or []:
                    _accumulate_tool_call(acc, call)

    message: dict = {"role": "assistant", "content": "".join(content_parts) or None}
    if acc:
        message["tool_calls"] = [acc[i] for i in sorted(acc)]
    # 下划线前缀 = 内部字段，调用方写回 history 时都会重建 dict，不会流到上游。
    if finish_reason:
        message["_finish_reason"] = finish_reason
    yield ("done", message, usage)


async def _post_non_stream(client_http: httpx.AsyncClient, provider, api_key: str,
                           messages: list[dict], tools: list[dict] | None,
                           temperature: float = 0.3, max_tokens: int | None = None) -> tuple[dict, dict]:
    """非流式入口：熔断检查 → 主模型（多 Key + 有限重试）→ 失败按配置降级。

    与流式的差别只有「能不能重试中途」：非流式天然幂等，任何时候重试都安全。
    """
    # 与流式同口径：非 ASCII Key 在发请求前就拦下，映射 MODEL_AUTH_FAILED。
    _assert_ascii_key(api_key)
    ok, why = BREAKER.allow(_pkey(provider))
    if not ok:
        raise CircuitOpenError(_pkey(provider), why, getattr(provider, "model", None))
    # H3：与流式同口径 —— 半开探测在所有出口释放，鉴权失败/降级也不留残态。
    try:
        try:
            return await _complete_primary(client_http, provider, api_key,
                                           messages, tools, temperature, max_tokens)
        except UpstreamError as exc:
            cands = _fallback_candidates(provider)
            if not cands:
                raise
            last_err = exc
            logger.warning("模型 %s 失败（%s）⇒ 依次尝试降级候选 %s",
                           _pkey(provider), exc.error_code, [_pkey(c) for c in cands])
        # 非流式天然幂等，没有「吐了一半」的问题，可以放心逐个试。
        for fb in cands:
            try:
                r = await _complete_primary(client_http, fb, fb.api_key(),
                                            messages, tools, temperature, max_tokens)
                logger.warning("模型 %s 不可用，已自动降级到 %s 完成本轮回答",
                               _pkey(provider), _pkey(fb))
                return r
            except UpstreamError as exc2:
                last_err = exc2
                logger.warning("降级候选 %s 也失败（%s）⇒ 试下一个",
                               _pkey(fb), exc2.error_code)
        raise last_err
    finally:
        BREAKER.end_probe(_pkey(provider))


async def _complete_primary(client_http: httpx.AsyncClient, provider, api_key: str,
                            messages: list[dict], tools: list[dict] | None,
                            temperature: float, max_tokens: int | None) -> tuple[dict, dict]:
    """单模型非流式一轮，返回 (assistant_message, usage)。非 200 抛 UpstreamError。

    多 Key 轮换 + 瞬时重试，语义与流式一致：鉴权失败立刻换 Key，临时故障才退避。
    """
    attempts = _max_attempts(provider)
    ring = KeyRing(_key_candidates(provider, api_key))
    if not ring:
        raise UpstreamError(401, "all api keys are cooling down after auth failures",
                            getattr(provider, "model", None))

    last_auth: UpstreamError | None = None
    for key in ring.keys:
        try:
            _assert_ascii_key(key)
        except UpstreamError as exc:
            last_auth = exc
            mark_key_bad(key, reason="non-ascii")
            continue
        for attempt in range(attempts):
            try:
                result = await _post_non_stream_once(client_http, provider, key,
                                                     messages, tools, temperature, max_tokens)
                mark_key_good(key)
                BREAKER.record_success(_pkey(provider))
                return result
            except UpstreamError as exc:
                if auth_status(exc.status):
                    last_auth = exc
                    mark_key_bad(key, reason=f"HTTP {exc.status}")
                    logger.warning("模型 %s 鉴权失败（status=%s, key=%s）：不重试，尝试备用 Key",
                                   _pkey(provider), exc.status, fingerprint(key))
                    break
                transient = bool(exc.retryable) and not auth_status(exc.status)
                if not transient or attempt == attempts - 1:
                    if transient:
                        BREAKER.record_failure(_pkey(provider))
                    raise
                logger.warning("上游模型 HTTP %s（第 %d/%d 次尝试）⇒ %.1fs 后重试：%s",
                               exc.status, attempt + 1, attempts,
                               _backoff_seconds(attempt), exc)
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                if attempt == attempts - 1:
                    BREAKER.record_failure(_pkey(provider))
                    raise
                logger.warning("上游模型连接失败（第 %d/%d 次尝试）⇒ %.1fs 后重试：%s",
                               attempt + 1, attempts, _backoff_seconds(attempt), exc)
            await asyncio.sleep(_backoff_seconds(attempt))

    if last_auth is not None:
        raise last_auth
    raise UpstreamError(503, "retry exhausted")  # 理论不可达：循环内必 return 或 raise


async def _post_non_stream_once(client_http: httpx.AsyncClient, provider, api_key: str,
                                messages: list[dict], tools: list[dict] | None,
                                temperature: float, max_tokens: int | None) -> tuple[dict, dict]:
    body: dict = {"model": provider.model, "messages": messages, "stream": False}
    # 采样参数统一由 _sampling_params 组装（配了才下发）；显式 max_tokens 优先于模型配置
    body.update(_sampling_params(provider, temperature, max_tokens))
    body.update(_thinking_off_params(provider))
    if tools:
        body["tools"] = tools
    resp = await client_http.post(
        provider.base_url.rstrip("/") + "/chat/completions",
        json=body,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        timeout=_request_timeout(provider),
    )
    if resp.status_code != 200:
        _bad_think = "thinking" in body
        _bad_eff = "reasoning_effort" in body
        if resp.status_code in (400, 422) and (_bad_think or _bad_eff):
            logger.warning("上游不接受可选参数（%s，thinking=%s reasoning_effort=%s）⇒ 去掉重发：%s",
                           resp.status_code, _bad_think, _bad_eff, (resp.text or "")[:160])
            _p2 = provider
            if _bad_think:
                _remember_thinking_unsupported(provider, resp.text)
                _p2 = _replace(_p2, thinking_off=False)
            if _bad_eff:
                _remember_effort_unsupported(provider, resp.text)
                _p2 = _replace(_p2, reasoning_effort="")
            # ★ 2026-12-11 生产事故（run_20261211001529_269157）：这里原先漏传 api_key，
            #   签名要 7 个位置参数而只传了 6 个 ⇒ 只要非流式请求被网关以 thinking /
            #   reasoning_effort 拒过一次，重发**必然** TypeError。
            #   深度时限的快模型兜底走的正是非流式 ⇒ 兜底 100% 失败，
            #   用户等 74s 只拿到「没有产出可用内容」。
            #   与上面流式那条（674 行）逐参对齐，两个分支是分别写的，笔误只可能出现在一处。
            return await _post_non_stream_once(
                client_http, _p2, api_key,
                messages, tools, temperature, max_tokens)
        raise UpstreamError(resp.status_code, resp.text or "", getattr(provider, "model", None))
    try:
        data = resp.json()
    except Exception as exc:  # 200 但 body 不是 JSON（网关插页/被劫持）：按上游故障上报
        raise UpstreamError(502, f"非 JSON 响应：{exc}｜{resp.text[:120]}",
                                getattr(provider, "model", None)) from exc
    # ⚠️ MiniMax 的 OpenAI 兼容接口即使 HTTP 200，也可能在 base_resp.status_code 里报错
    # （实测 `1000 = unknown error`）。只看 HTTP 码会把这种失败当成成功，
    # 结果是一轮「成功」的空回答 —— 用户看到「本次未返回内容」却查不到原因。
    base = data.get("base_resp") or {}
    code = base.get("status_code")
    if code not in (None, 0):
        raise UpstreamError(int(base.get("status_code") or 500),
                            f"base_resp={code} {base.get('status_msg') or ''}",
                            getattr(provider, "model", None))
    message = (data.get("choices") or [{}])[0].get("message") or {}
    usage = data.get("usage") or {}
    return message, usage
