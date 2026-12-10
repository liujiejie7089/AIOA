"""模型网关：provider 解析与配置（M2）。

统一模型网关双模式（设计：架构第 3/4 层）：
  - 云端 API：DeepSeek / 通义百炼（OpenAI 兼容协议）
  - 私有化：本地 vLLM / Ollama（OpenAI 兼容协议）
  - echo：本地回声（开发与离线演示兜底）

provider 注册表内置，全部参数可经环境变量覆盖（{KEY}_API_KEY / {KEY}_BASE_URL / {KEY}_MODEL）；
敏感凭据只走环境变量或 agent/.env（不入库、不入 git）。

解析规则（resolve）：
  1. model_ref 未指定 -> 取 MODEL_DEFAULT（默认 echo）
  2. 显式指定的未知 ref -> 记警告并回退默认，保证服务可用
  3. 隐式默认（model_ref 为空）解析到 openai_compatible 且未配 api_key ->
     自动降级 echo（服务可用性优先，日志可见）
  4. 显式指定 openai_compatible 但缺 api_key -> 原样返回，
     由 agent_runtime 产出 MODEL_PROVIDER_NOT_CONFIGURED 干净错误事件

 运行期凭证（2026-11-03，docs/71）：resolve(credential=...) 可把**用户自己注册的账号**
 覆盖到本次调用上（base_url / model / api_key 三项）。它只作用于返回的 Provider 对象，
 不写全局注册表、不落盘 —— 否则下一个用户的 run 会被上一个用户的 Key 污染。
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass

from aios_ai.config import settings

logger = logging.getLogger("aios.agent.gateway")


@dataclass(frozen=True)
class Provider:
    """一个可调用模型的接入描述。

    2026-11-04（docs/72）：采样与传输参数从「两个」扩到「九个」，
    两端（平台模型 / 用户模型账号）字段同名同义，换厂家新模型只改 model 名即可。
    """

    key: str            # 注册名：deepseek / dashscope / vllm / ollama / echo / minimax
    driver: str         # echo | openai_compatible
    base_url: str       # OpenAI 兼容根路径（不含 /chat/completions）
    model: str          # 请求体里的 model 名
    api_key_env: str    # api_key 所在环境变量名
    temperature: float = 0.3   # 采样温度（管理端可配；专家配置优先级更高）
    max_context: int = 0       # 最大上下文（token）；0=不限制
    # ---- 采样参数（None / 0 = 不下发，沿用供应商默认） ----
    top_p: float | None = None
    max_tokens: int = 0
    presence_penalty: float = 0.0
    frequency_penalty: float = 0.0
    # 推理档位（2026-12-08）：空串 = 不下发（供应商默认）。
    # 只有模型配置显式声明了 reasoningEffort 才会带上 —— 不认识的网关收到未知字段
    # 有直接 400 的风险，宁可默认不带。快速回答模式会把它压到 "low"（见 nodes.agent）。
    reasoning_effort: str = ""
    # 关闭思考（2026-12-10）：true 时向上游下发 `thinking: {"type": "disabled"}`。
    # 这是混合推理模型的**官方开关**，实测 deepseek-flash：首字 0.71s / 总 1.02s、
    # 零 reasoning 片；不下发则 7.66s、1251 片思维链、正文被 max_tokens 挤没。
    # ★ 2026-12-11：下发范围从「只 DeepSeek」扩到火山方舟 —— 方舟默认 thinking=enabled，
    #   不显式关等于没关（生产豆包 chunks=377、正文 2 字事故）。
    #   具体哪些网关下发由 `upstream._gateway_supports_thinking_switch` 判定，
    #   被 400 拒时 upstream 里有「去掉参数重发」兜底 + 进程内记忆。
    thinking_off: bool = False
    # ---- 传输参数 ----
    timeout_seconds: int = 120  # 单次上游请求超时
    retry_attempts: int = 3     # 总尝试次数（含首次）；仅对可重试错误生效
    stream_enabled: bool = True # 关掉后走非流式（兼容不支持 SSE 的网关）
    # 运行期凭证（2026-11-03，docs/71）：用户自己注册的模型账号，随本次请求下发。
    # 只存在于本对象里（内存），不写任何全局状态、不落盘 —— 否则会污染后续别人的 run。
    api_key_value: str = ""

    def api_key(self) -> str:
        """本次运行用的 Key。

        优先级：**本对象的运行期凭证**（用户自己注册的账号）> 管理端推送的平台 Key
        > 环境变量。

        凭证排在管理端 Key 之前：平台 Key 是「默认通道」，用户显式配了自己的账号
        是更明确的意图，被平台 Key 顶掉等于用户白配一次（docs/71 §6）。

        三条来源都必须只读不落盘：管理端推送的 Key 仅存在于本进程内存，
        用户凭证只存在于本次请求的 Provider 对象里。
        """
        if self.api_key_value:
            return self.api_key_value
        override = _API_KEY_OVERRIDES.get(self.key, "").strip()
        if override:
            return override
        return os.getenv(self.api_key_env, "").strip()


# 内置注册表：base_url / model 均可被 {KEY}_BASE_URL / {KEY}_MODEL 覆盖
_REGISTRY_SPEC: dict[str, dict[str, object]] = {
    "deepseek": {
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-chat",
        "api_key_env": "DEEPSEEK_API_KEY",
    },
    "dashscope": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "api_key_env": "DASHSCOPE_API_KEY",
    },
    "vllm": {
        "base_url": "http://127.0.0.1:8001/v1",
        "model": "Qwen2.5-7B-Instruct",
        "api_key_env": "VLLM_API_KEY",
    },
    "ollama": {
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:7b",
        "api_key_env": "OLLAMA_API_KEY",
    },
    "minimax": {
        "base_url": "https://api.minimax.chat/v1",
        # 2026-11-04：MiniMax-Text-01 已被厂商下线（/models 返回 404），这里只作为
        # 「库里没配模型名」时的最后默认值，必须与 PlatformConfig/ModelConfigService 的预设同源。
        "model": "MiniMax-M3.1-Flash",
        "api_key_env": "MINIMAX_API_KEY",
    },
    "echo": {
        "base_url": "internal://echo",
        "model": "echo",
        "api_key_env": "ECHO_API_KEY",
    },
    # ---- 2026-11-05 扩充：常用的 OpenAI 兼容厂家 ----
    # 为什么必须在注册表里也有一份：用户建账号时「接口地址/模型名」允许留空，
    # 留空就取**这里的默认值**。只在 H5 下拉里加名字、注册表没有 ⇒ 留空时用的是
    # 平台默认 provider 的 base_url（选了 Kimi 却打到 DeepSeek 域名，报一个看不懂的 401）。
    # 与 user-client 的 PROVIDER_CATALOG、ModelConfigService.PRESETS 三处同源。
    # 2026-11-27：该账号 /v1/models 实际只返回 kimi-k3 / kimi-k3.1-pro；
    # 旧的 kimi-k2-0905-preview 已不可用，留着会让新建账号默认打一个不存在的模型。
    "moonshot": {"base_url": "https://api.moonshot.cn/v1", "model": "kimi-k3",
                 "api_key_env": "MOONSHOT_API_KEY"},
    "zhipu": {"base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4.6",
              "api_key_env": "ZHIPU_API_KEY"},
    "ark": {"base_url": "https://ark.cn-beijing.volces.com/api/v3", "model": "doubao-seed-1.6",
            "api_key_env": "ARK_API_KEY"},
    "hunyuan": {"base_url": "https://api.hunyuan.cloud.tencent.com/v1", "model": "hunyuan-turbos-latest",
                "api_key_env": "HUNYUAN_API_KEY"},
    "spark": {"base_url": "https://spark-api-open.xf-yun.com/v1", "model": "4.0Ultra",
              "api_key_env": "SPARK_API_KEY"},
    "baichuan": {"base_url": "https://api.baichuan-ai.com/v1", "model": "Baichuan4-Turbo",
                 "api_key_env": "BAICHUAN_API_KEY"},
    "yi": {"base_url": "https://api.lingyiwanwu.com/v1", "model": "yi-lightning",
           "api_key_env": "YI_API_KEY"},
    "stepfun": {"base_url": "https://api.stepfun.com/v1", "model": "step-2-16k",
                "api_key_env": "STEPFUN_API_KEY"},
    "siliconflow": {"base_url": "https://api.siliconflow.cn/v1", "model": "deepseek-ai/DeepSeek-V3",
                    "api_key_env": "SILICONFLOW_API_KEY"},
    "openai": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini",
               "api_key_env": "OPENAI_API_KEY"},
    "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
               "model": "gemini-2.0-flash", "api_key_env": "GEMINI_API_KEY"},
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "model": "openai/gpt-4o-mini",
                   "api_key_env": "OPENROUTER_API_KEY"},
    "groq": {"base_url": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile",
             "api_key_env": "GROQ_API_KEY"},
    "mistral": {"base_url": "https://api.mistral.ai/v1", "model": "mistral-large-latest",
                "api_key_env": "MISTRAL_API_KEY"},
    "xai": {"base_url": "https://api.x.ai/v1", "model": "grok-2-latest", "api_key_env": "XAI_API_KEY"},
}


# ---------- 参数规范化（两端同一套范围，非法值一律不落进注册表） ----------

#: 采集参数范围：(最小, 最大, 默认)。与 Java 侧 ModelConfigController / ModelCredentialService 同源。
PARAM_RANGES: dict[str, tuple[float, float, float]] = {
    "temperature": (0.0, 2.0, 0.3),
    "topP": (0.0, 1.0, 0.0),          # 0 视为「未设置」⇒ 不下发
    "maxTokens": (0, 65536, 0),
    "maxContext": (0, 1048576, 0),
    "presencePenalty": (-2.0, 2.0, 0.0),
    "frequencyPenalty": (-2.0, 2.0, 0.0),
    "timeoutSeconds": (5, 600, 120),
    "retryAttempts": (1, 5, 3),
}


def _clamp_num(raw: object, name: str) -> float | None:
    """把下发值转成范围内的数字；None/空串返回 None（表示「未设置」）。

    越界不抛错而是**拒绝整条配置**（见 apply_overrides）：静默截断会让
    「管理端填 5.0 的温度」变成悄悄用 2.0 跑，运维以为配上了。
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    lo, hi, _ = PARAM_RANGES[name]
    try:
        v = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{name}={raw!r} 不是数字")
    if v < lo or v > hi:
        raise ValueError(f"{name}={v} 超出范围 {lo:g}~{hi:g}")
    return v


def _build_provider(key: str) -> Provider:
    spec = _REGISTRY_SPEC[key]
    # 优先级（2026-11-04 修正）：**管理端下发的配置 > 环境变量 > 内置默认**。
    #
    # 旧实现无条件读 {KEY}_MODEL 环境变量，导致「管理端把模型名改成 deepseek-reasoner
    # 保存后仍然跑 deepseek-chat」（.env 里有同名变量），用户看到的配置与生效值不一致。
    # 现在给下发过的 spec 打 _from_admin 标记：管理员显式保存的就是最终值，
    # 只有从未被管理端配置过的 provider 才继续吃环境变量（纯 env 部署仍然可用）。
    from_admin = bool(spec.get("_from_admin"))
    temp = spec.get("temperature")
    max_ctx = spec.get("max_context")
    top_p = spec.get("top_p")
    max_tokens = spec.get("max_tokens")

    def _env_or_spec(field: str, env_name: str, fallback):
        if from_admin and spec.get(field) not in (None, ""):
            return spec.get(field)
        return os.getenv(env_name, spec.get(field, fallback))

    return Provider(
        key=key,
        driver="echo" if key == "echo" else "openai_compatible",
        base_url=str(_env_or_spec("base_url", f"{key.upper()}_BASE_URL", "internal://echo")),
        model=str(_env_or_spec("model", f"{key.upper()}_MODEL", key)),
        api_key_env=str(spec.get("api_key_env", f"{key.upper()}_API_KEY")),
        # 注意：不能用 `or 0.3`——温度 0 是合法配置（完全确定输出），会被误吞成默认值
        temperature=float(0.3 if temp is None else temp),
        max_context=int(0 if max_ctx is None else max_ctx),
        top_p=(None if top_p in (None, "") else float(top_p)),
        max_tokens=int(0 if max_tokens is None else max_tokens),
        presence_penalty=float(spec.get("presence_penalty") or 0.0),
        frequency_penalty=float(spec.get("frequency_penalty") or 0.0),
        timeout_seconds=int(spec.get("timeout_seconds") or 120),
        retry_attempts=int(spec.get("retry_attempts") or 3),
        stream_enabled=bool(spec.get("stream_enabled", True)),
        reasoning_effort=str(spec.get("reasoning_effort") or ""),
    )


class GatewayError(RuntimeError):
    """网关解析失败（未知且无法回退）。"""


# 内置键：全量下发时用于识别「管理端已删除」的模型（内置键不参与清理）
_BUILTIN_KEYS: set[str] = set(_REGISTRY_SPEC)

# 管理端下发的运行期覆盖：禁用集合、默认模型、内存态 API Key（V13 模型管理热加载）
_DISABLED_KEYS: set[str] = set()
_DEFAULT_OVERRIDE: str | None = None
# 管理端「手动添加模型」填写的 Key：只驻留本进程内存，不落盘、不写日志
_API_KEY_OVERRIDES: dict[str, str] = {}
# ★ 2026-12-09：管理端「连通性校验通过」的模型集合 + 展示排序。
# 用途：某个模型在**真实调用时**不可用（余额耗尽 / Key 失效 / 模型下线）时，
# 自动切到另一个「已校验过」的模型，而不是只能回落到默认那一个 ——
# 默认那个完全可能一起挂（本项目就出现过默认模型余额耗尽、整站全红）。
# `enabled` 只代表「管理员没停用」，不代表「现在打得通」，所以必须单独记 verified。
_VERIFIED_KEYS: set[str] = set()
_MODEL_SORT: dict[str, int] = {}


def _spec_of(key: str, entry: dict) -> dict:
    """由一条下发配置算出它的注册表规格；非法值抛 ValueError（调用方整条拒绝）。"""
    base_url = str(entry.get("baseUrl") or "").strip()
    old = _REGISTRY_SPEC.get(key, {})
    spec: dict[str, object] = {
        "base_url": base_url or old.get("base_url", "internal://echo"),
        "model": str(entry.get("model") or old.get("model", key)),
        "api_key_env": str(entry.get("apiKeyEnv") or old.get("api_key_env", f"{key.upper()}_API_KEY")),
    }
    # 采样 / 传输参数：**未传就沿用旧值**，传了才覆盖 ——
    # 否则「只改模型名」的一次推送会把已配好的温度、超时全部打回默认。
    for field, json_key in (("temperature", "temperature"), ("max_context", "maxContext"),
                            ("top_p", "topP"), ("max_tokens", "maxTokens"),
                            ("presence_penalty", "presencePenalty"),
                            ("frequency_penalty", "frequencyPenalty"),
                            ("timeout_seconds", "timeoutSeconds"),
                            ("retry_attempts", "retryAttempts")):
        raw = entry.get(json_key)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            if field in old:
                spec[field] = old[field]
            continue
        val = _clamp_num(raw, json_key)
        if val is None:
            continue
        spec[field] = int(val) if json_key in ("maxTokens", "maxContext",
                                               "timeoutSeconds", "retryAttempts") else val
    if "streamEnabled" in entry and entry.get("streamEnabled") is not None:
        spec["stream_enabled"] = bool(entry.get("streamEnabled"))
    elif "stream_enabled" in old:
        spec["stream_enabled"] = old["stream_enabled"]
    if key == "echo":
        spec["base_url"] = "internal://echo"
    # 标记「这条规格来自管理端显式下发」：_build_provider 据此决定让 env 让位，
    # 否则管理员在界面上改的模型名会被 {KEY}_MODEL 环境变量悄悄盖掉。
    spec["_from_admin"] = True
    return spec


def apply_overrides(entries: list[dict], default_key: str | None = None) -> dict:
    """应用管理端「模型管理」下发的配置：更新/新增/禁用 provider，调整默认模型。

    entries: [{key, providerType, baseUrl, model, apiKeyEnv, apiKey, temperature, maxContext,
               topP, maxTokens, presencePenalty, frequencyPenalty, timeoutSeconds,
               retryAttempts, streamEnabled, enabled, isDefault}]
    返回 {applied, rejected:[{key,reason}], default}。

    **两阶段提交（2026-11-04，docs/72 §4）**：先把整批配置算进一份「暂存态」，
    任一条非法只把该条记进 rejected（保留它上一次生效的规格），
    全部处理完再一次性替换全局注册表 —— 因此一次错误的推送不可能把 agent
    留在「一半新一半旧」的状态，也不需要重启回滚。
    """
    global _DEFAULT_OVERRIDE
    rejected: list[dict] = []
    staged_spec: dict[str, dict] = dict(_REGISTRY_SPEC)
    staged_disabled: set[str] = set(_DISABLED_KEYS)
    staged_keys: dict[str, str] = dict(_API_KEY_OVERRIDES)
    staged_default = _DEFAULT_OVERRIDE
    # verified / sort 跟着**本次全量列表**走：不在列表里的模型稍后会被当作「已删除」清掉，
    # 它们的状态自然也该一起消失，所以从空集合开始收集，而不是继承上一轮。
    staged_verified: set[str] = set()
    staged_sort: dict[str, int] = {}
    seen: set[str] = set()
    applied = 0

    for entry in entries or []:
        key = str(entry.get("key") or "").strip().lower()
        if not key:
            rejected.append({"key": "", "reason": "key 为空"})
            continue
        try:
            spec = _spec_of(key, entry)
        except ValueError as exc:
            logger.warning("模型配置 %s 被拒绝，保留上一次生效值：%s", key, exc)
            rejected.append({"key": key, "reason": str(exc)})
            continue
        seen.add(key)
        staged_spec[key] = spec
        # 禁用集合与规格注册**解耦**：停用的模型也要先注册，
        # 否则「先保存（停用）→ 再点启动」这条主流程会因为模型未注册而永远校验失败。
        if entry.get("enabled") is False:
            staged_disabled.add(key)
        else:
            staged_disabled.discard(key)
        # 管理端填写的 Key 只进内存；传空串表示「清掉覆盖，回到环境变量」
        pushed_key = str(entry.get("apiKey") or "").strip()
        if pushed_key:
            staged_keys[key] = pushed_key
        else:
            staged_keys.pop(key, None)
        if entry.get("isDefault"):
            staged_default = key
        # 「已校验」= 管理端最近一次连通性校验通过。真实调用失败时靠它挑降级目标。
        if entry.get("verified"):
            staged_verified.add(key)
        try:
            staged_sort[key] = int(entry.get("sort") or 0)
        except (TypeError, ValueError):
            staged_sort[key] = 0
        applied += 1

    # 下发是全量的：不在本次列表里、又不是内置键的，就是管理端已删除的模型，
    # 必须一并清掉规格与内存 Key —— 否则删掉的模型还会被显式 model_ref 命中。
    for stale in list(staged_spec):
        if stale not in seen and stale not in _BUILTIN_KEYS:
            staged_spec.pop(stale, None)
            staged_keys.pop(stale, None)
            staged_disabled.discard(stale)
            logger.info("model '%s' removed from registry (deleted in admin)", stale)
    if default_key:
        staged_default = str(default_key).strip().lower()

    # —— 提交（就地修改，别处持有的是同一个对象引用）——
    _REGISTRY_SPEC.clear()
    _REGISTRY_SPEC.update(staged_spec)
    _DISABLED_KEYS.clear()
    _DISABLED_KEYS.update(staged_disabled)
    _API_KEY_OVERRIDES.clear()
    _API_KEY_OVERRIDES.update(staged_keys)
    _DEFAULT_OVERRIDE = staged_default
    _VERIFIED_KEYS.clear()
    _VERIFIED_KEYS.update(staged_verified)
    _MODEL_SORT.clear()
    _MODEL_SORT.update(staged_sort)

    logger.info("model overrides applied: %d entries (%d rejected), default=%s",
                applied, len(rejected), _DEFAULT_OVERRIDE or "unset")
    return {"applied": applied, "rejected": rejected, "default": current_default_key()}


def fallback_keys(exclude: str = "") -> list[str]:
    """「模型真的不可用」时的降级候选 key，按优先级升序，**不含** exclude 自己。

    候选只取管理端**连通性校验通过**（`verified`）的模型。排序：
      1. **平台默认模型排最前** —— 它是管理员当前推荐的通道，最可能可用；
         不这么排的话，一个「很久以前校验过、其实已经欠费」的模型会排在前面，
         白白多等一次上游超时（真机上就多等了一次 402 往返）。
      2. 其余按管理端 sort 升序 —— 与用户在界面上看到的顺序一致，
         避免「切到一个他自己都没见过的模型」。

    这里只做「名单 + 顺序」，不判 Key 是否为空、是不是 echo：那些要 `_build_provider`
    才能知道，放在 `upstream._fallback_candidates()` 里统一过滤，免得两处口径分叉。
    """
    me = (exclude or "").strip().lower()
    default = (_DEFAULT_OVERRIDE or "").strip().lower()

    def _rank(k: str) -> tuple:
        return (0 if k == default else 1, _MODEL_SORT.get(k, 0), k)

    return [k for k in sorted(_VERIFIED_KEYS, key=_rank)
            if k != me and k not in _DISABLED_KEYS and k in _REGISTRY_SPEC]


def get_provider(key: str) -> Provider | None:
    """按 key 直接取 provider，**忽略禁用集合**；未注册返回 None。

    连通性校验要能测「还没启用」的模型：resolve() 会把已禁用的 key 回退到默认，
    用它做校验会测到别的模型上。
    """
    k = (key or "").strip().lower()
    if k not in _REGISTRY_SPEC:
        return None
    return _build_provider(k)


def current_default_key() -> str:
    """当前生效的默认模型（管理端覆盖优先，其次环境变量 MODEL_DEFAULT）。"""
    return (_DEFAULT_OVERRIDE or settings.model_default or "echo").strip().lower()


def default_key_source() -> str:
    """默认模型的值从哪来：admin-push（管理端热推）/ agent/.env（启动时的环境变量）。

    两者不一致时的症状是「管理端配的是 A，刚重启的一段时间跑的是 B」——
    2026-11-04 用户现场就是这个（.env 写死 minimax）。启动日志会把它打出来。
    """
    return "admin-push" if _DEFAULT_OVERRIDE else "agent/.env"


def resolve(model_ref: str | None = None,
            credential: "object | None" = None) -> Provider:
    """按 model_ref 解析 provider；未指定时走默认，必要时降级 echo。

    credential（可选，ModelCredential 或 dict）：本次运行要用**谁的凭证**。
    非空且带 api_key 时，返回一个带运行期凭证的 Provider：
    base_url / model 取凭证里填的（缺项回落注册表），api_key 取凭证里的那把。

    **为什么凭证优先于 _API_KEY_OVERRIDES**：管理端推送的是「平台默认 Key」，
    用户自己注册的账号是更明确的意图，被平台 Key 顶掉就等于用户白配了一次。

    credential 里没有 api_key（例如只选了口径没配 Key）时忽略它、按注册表解析，
    行为与改动前逐字一致。
    """
    default_key = (_DEFAULT_OVERRIDE or settings.model_default or "echo").strip().lower()
    ref = (model_ref or "").strip().lower()
    # 「自动/默认」不是真实 provider key：老前端与历史会话里存过字符串 "default"，
    # 原样当成未知 key 会打 WARNING「unknown model_ref 'default', fallback to …」——
    # 行为没错，但日志看着像配置错了（2026-11-04 排查 minimax 时就误判过一次）。
    if ref in ("default", "auto"):
        ref = ""
    explicit = bool(ref)

    if ref and (ref not in _REGISTRY_SPEC or ref in _DISABLED_KEYS):
        logger.warning("unknown/disabled model_ref '%s', fallback to default '%s'", ref, default_key)
        ref = default_key
        explicit = False
    if not ref or ref in _DISABLED_KEYS:
        ref = default_key
    if ref not in _REGISTRY_SPEC or ref in _DISABLED_KEYS:
        logger.warning("default '%s' unavailable, fallback to echo", ref)
        ref = "echo"

    provider = _build_provider(ref)
    overridden = _apply_credential(provider, credential)
    provider = overridden or provider
    if provider.driver != "echo" and not provider.api_key():
        if explicit:
            # 显式点名却缺 key：交由 agent_runtime 产出干净的未配置错误
            return provider
        # 隐式默认缺 key：静默降级 echo，保证会话链路始终可用
        logger.warning(
            "provider '%s' has no api_key (env %s unset), fallback to echo",
            ref, provider.api_key_env,
        )
        return _build_provider("echo")
    return provider


def _apply_credential(provider: Provider, credential: object | None) -> Provider | None:
    """把账号凭证覆盖到 provider 上（返回新对象，不改原注册表）。

    返回 None = 凭证不可用（没填 Key / 类型不对），调用方按原样走注册表。
    """
    if credential is None:
        return None
    data = credential if isinstance(credential, dict) else getattr(credential, "__dict__", None)
    if not isinstance(data, dict):
        return None
    api_key = str(data.get("apiKey") or data.get("api_key") or "").strip()
    if not api_key:
        return None
    base_url = str(data.get("baseUrl") or data.get("base_url") or "").strip()
    model = str(data.get("model") or data.get("modelName") or data.get("model_name") or "").strip()
    # provider 不同（用户换了供应商）时不能用原注册表的 base_url/model，
    # 否则「选了 deepseek 的凭证、ref 却是 dashscope」会打到别的供应商上去。
    # ⚠ 必须一并查 _DISABLED_KEYS（2026-12-05 审查发现）：只判 `key in _REGISTRY_SPEC`
    # 时，管理员已停用的 provider 会被用户凭证「复活」—— 停用闸门在 resolve() 里拦了
    # model_ref，却在这里被绕过，等于停用对带凭证的请求完全无效。
    key = str(data.get("providerKey") or data.get("provider_key") or "").strip().lower()
    if key and key in _REGISTRY_SPEC and key not in _DISABLED_KEYS:
        provider = _build_provider(key)
    elif key and key in _DISABLED_KEYS:
        logger.warning("凭证指定的 provider '%s' 已被停用，忽略该字段（沿用 model_ref 解析结果）", key)

    def _num(name: str, fallback):
        """凭证里带了才覆盖，没带沿用平台注册表的值（两端结构一致，缺省即继承）。"""
        raw = data.get(name)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return fallback
        try:
            return float(raw)
        except (TypeError, ValueError):
            return fallback

    top_p_raw = data.get("topP")
    return Provider(
        key=provider.key,
        driver=provider.driver,
        base_url=base_url or provider.base_url,
        model=model or provider.model,
        api_key_env=provider.api_key_env,
        temperature=_num("temperature", provider.temperature),
        max_context=int(_num("maxContext", provider.max_context)),
        top_p=(None if top_p_raw in (None, "") else _num("topP", provider.top_p or 0.0)),
        max_tokens=int(_num("maxTokens", provider.max_tokens)),
        presence_penalty=_num("presencePenalty", provider.presence_penalty),
        frequency_penalty=_num("frequencyPenalty", provider.frequency_penalty),
        timeout_seconds=int(_num("timeoutSeconds", provider.timeout_seconds)),
        retry_attempts=int(_num("retryAttempts", provider.retry_attempts)),
        stream_enabled=bool(data.get("streamEnabled", provider.stream_enabled)),
        api_key_value=api_key,
    )


# ---------------------------------------------------------------------------
# 关闭思考（thinking=false）时的模型选择
# ---------------------------------------------------------------------------
# 2026-12-09 真机根因：默认模型是 deepseek-reasoner（deepseek-v4-pro），用户把
# 「思考」关掉以后，后台**仍然在跑这个推理模型** —— 思维链只是不外发，时间照样花：
#   · 「四川有哪些国家级非遗代表性项目？按类别说说」关思考后 15.7s 被时限截断，
#     正文只剩标题 + 一行表头 `| 类别 | 数量 |`；
#   · 「四川非遗工坊的分布和类别情况怎么样？」开思考时单轮思维链 6269 片、7226 字，
#     整轮 71s（其中模型 73s → 收口）。
# 而注册表里本来就有同厂的非推理模型（deepseek-flash）。关思考的语义就是「别推理」，
# 所以这里把它换成同厂非推理模型：能力足够（工具调用/表格/中文都不缺），速度快数倍。
# 不换的两种情况：
#   1. 用户带了自己的模型凭证 —— 我们不知道他那个账号下有哪些模型，乱换会打到没开通的模型；
#   2. 注册表里找不到可用的非推理模型 —— 宁可慢也不要断。
_REASONING_MODEL_RE = re.compile(
    r"reasoner|deepseek-r1|-r1-|qwq|\bo1\b|\bo3\b|\bo4\b|thinking|hunyuan-t1|glm-z1",
    re.IGNORECASE)


def is_reasoning_provider(provider: Provider) -> bool:
    """这个 provider 是不是「会先生成一长串思维链」的推理模型。

    与 Java 侧 `ModelCapability.REASONING` 同口径：**模型名 + 注册标识一起看**，
    因为存在 provider_key=deepseek-reasoner 配 model=deepseek-v4-pro 这种
    「标识带能力、模型名不带」的配置（本项目就是）。
    """
    hint = "%s %s" % (provider.model or "", provider.key or "")
    return bool(_REASONING_MODEL_RE.search(hint))


def fast_provider(current: Provider) -> Provider:
    """关闭思考时应当实际调用的 provider（推理模型 → 同厂非推理模型）。

    优先级：
      1. `AIOS_FAST_MODEL_REF` 显式指定（管理端想固定某个快模型时用，允许跨厂）；
      2. **同一 vendor**（base_url 相同）且未禁用、有 Key、非推理的模型；
      3. 找不到就原样返回（宁愿慢，也不让回答失败）。

    为什么不跨厂自动挑：不同厂商的文风、事实口径、工具调用习惯都不一样，用户以为
    「只是关掉了思考」，实际却换了模型，答案质量会莫名其妙地漂移。跨厂必须显式配置。
    """
    if not is_reasoning_provider(current):
        return current

    ref = (getattr(settings, "agent_fast_model_ref", "") or "").strip().lower()
    if ref and ref not in ("default", "auto"):
        if ref in _REGISTRY_SPEC and ref not in _DISABLED_KEYS:
            picked = _build_provider(ref)
            if picked.api_key():
                logger.info("fast mode: 按 AIOS_FAST_MODEL_REF 使用 %s(%s)", picked.key, picked.model)
                return picked
        logger.warning("AIOS_FAST_MODEL_REF='%s' 未注册或已停用，改按同厂非推理模型自动挑选", ref)

    best: tuple[tuple, Provider] | None = None
    for key in _REGISTRY_SPEC:
        if key == current.key or key in _DISABLED_KEYS or key == "echo":
            continue
        cand = _build_provider(key)
        if cand.driver == "echo" or not cand.api_key() or is_reasoning_provider(cand):
            continue
        if cand.base_url != current.base_url:      # 只换同厂
            continue
        score = (_MODEL_SORT.get(key, 9999), key)
        if best is None or score < best[0]:
            best = (score, cand)
    if best is None:
        logger.warning("fast mode: 没找到可用的非推理模型，仍用 %s(%s)（会慢）",
                       current.key, current.model)
        return current
    picked = best[1]
    logger.info("fast mode: 推理模型 %s(%s) → 非推理模型 %s(%s)",
                current.key, current.model, picked.key, picked.model)
    return picked


def configured_providers() -> list[dict[str, object]]:
    """运维观测：当前注册表与各 provider 配置状态（key 只暴露「是否已配置」）。

    2026-11-04 起把生效中的采样/传输参数一并回显：管理端保存后靠它确认
    「热更新真的进了内存」，而不是只看推送接口返回 200。
    """
    out: list[dict[str, object]] = []
    for key in _REGISTRY_SPEC:
        p = _build_provider(key)
        out.append({
            "key": p.key,
            "driver": p.driver,
            "model": p.model,
            "base_url": p.base_url,
            "api_key_configured": "yes" if p.api_key() else "no",
            "temperature": p.temperature,
            "max_context": p.max_context,
            "top_p": p.top_p,
            "max_tokens": p.max_tokens,
            "presence_penalty": p.presence_penalty,
            "frequency_penalty": p.frequency_penalty,
            "timeout_seconds": p.timeout_seconds,
            "retry_attempts": p.retry_attempts,
            "stream_enabled": p.stream_enabled,
            "enabled": key not in _DISABLED_KEYS,
        })
    return out
