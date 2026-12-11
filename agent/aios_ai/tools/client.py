"""业务工具网关客户端：Agent 调用业务系统接口的唯一通道。

对应 Java 侧 /api/v1/tools（清单）与 /api/v1/tools/invoke（执行）。
鉴权：透传发起方用户 accessToken —— 工具权限 = 用户权限，越权数据天然不可达。
设计约定（技术方案「工具调用按权限码白名单放行」）：Java 侧注册表即白名单，
Agent 侧不做二次授权，只负责把模型输出的 tool_calls 转发给网关执行。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass

import httpx

from aios_ai.config import settings
from aios_ai.tools import heritage_query as heritage_query_tool
from aios_ai.tools import heritage_workshop_query as heritage_workshop_tool
from aios_ai.tools import heritage_eco_query as heritage_eco_tool
from aios_ai.tools import web_search as web_search_tool

# MCP 连接器接入（契约 docs/59 §10）：把上游 MCP server 的工具变成 LangChain Tool，
# 再归一成 OpenAI function 形状注入模型。这两个包已在 agent pyproject 声明（mcp / langchain-mcp-adapters）。
from langchain_core.utils.function_calling import convert_to_openai_tool
from langchain_mcp_adapters.client import MultiServerMCPClient

logger = logging.getLogger("aios.agent.tools")

# 单次 run 允许的最大工具执行轮数（防模型死循环）
MAX_TOOL_ROUNDS = 4

# 单次 run 允许的最大**联网搜索轮数**（2026-12-05 用户要求）。
# 与 MAX_TOOL_ROUNDS 分开计数：工具轮上限 4 太宽松，模型会「换个词再搜一次」直到跑满，
# 表现就是用户等了很久、答案却还是拼凑的。搜索是唯一会放大延迟与噪声的动作，
# 单独给一个更紧的上限（3 轮 = 首查 + 最多 2 次改写重查，与提示词的「最多重试 2 轮」同口径）。
MAX_SEARCH_ROUNDS = 3


def _payload_access_denied(text: str) -> bool:
    """从连接器载荷里取结构化的 `accessDenied` 布尔标记（M3，2026-11-30）。

    只认**明确的布尔 true**：缺失 / 字符串 "true" / 其它值都不算，避免把宽松载荷
    误判成授权失败。载荷是 JSON 文本（FastMCP 归一后的 text block）。
    """
    s = (text or "").strip()
    if not s.startswith("{"):
        return False
    try:
        obj = json.loads(s)
    except Exception:
        return False
    return isinstance(obj, dict) and obj.get("accessDenied") is True


def _payload_failed(text: str) -> "str | None":
    """连接器工具载荷自带 `ok=false` 时返回错误文案，否则 None。

    为什么需要单独判：hub 按 docs/92 的契约，把「接入受控 / 未开通 / 上游业务错误」这类
    **预期内的业务失败**当作正常返回值（`{"ok": false, "accessDenied": true, "errors": "…"}`），
    而不是 isError。FastMCP 客户端再把 CallToolResult 归一成纯 text block 时又会丢掉所有标记，
    于是外层只看得到一段 JSON 文本 —— 不解析它，`ok` 就永远是 true（2026-11-27 实测：
    租户停用后模型仍把结果当成功，继续照常作答）。

    只认**明确的布尔 false**：缺失 / 字符串 "false" / 其它值都不算失败，避免把宽松载荷误判。
    """
    s = (text or "").strip()
    if not s or not s.startswith("{"):
        return None
    try:
        obj = json.loads(s)
    except Exception:
        return None
    if not isinstance(obj, dict) or obj.get("ok") is not False:
        return None
    for key in ("errors", "error", "message", "reason"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


# 2026-12-02：MCP 原始载荷里的接口/调试字段会回注模型，模型再写进回答 —— 用户看到
# 「接口返回的市州条目中另有 3 条重复（行政区划编码 513000…）」这类过程信息。
# 这里在工具出口统一收口：只删内部字段与重复空行，不动任何业务数值。
_INTERNAL_PAYLOAD_KEYS = frozenset({
    "endpoint", "serverCode", "tool", "source", "sourceUrl",
    "rawResponse", "debug", "traceId", "requestId",
})
_CODE_ID_RE = re.compile(r"^\d{12}$")


def _clean_payload_value(value):
    if isinstance(value, dict):
        cleaned = {}
        for key, val in value.items():
            if key in _INTERNAL_PAYLOAD_KEYS:
                continue
            # 12 位纯数字是行政区划编码等内部 ID；业务明细 ID 形如 abc_country / 2-GJ-121，不受影响
            if key == "id" and _CODE_ID_RE.match(str(val)):
                continue
            cleaned[key] = _clean_payload_value(val)
        return cleaned
    if isinstance(value, list):
        return [_clean_payload_value(x) for x in value]
    return value


def _is_number(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        try:
            float(value)
            return True
        except ValueError:
            return False
    return False


def _drop_duplicate_zero_rows(items: list) -> list:
    """统计列表里同名的重复全 0 行不回注（上游重复/空值项不是业务事实）。"""
    seen: set[str] = set()
    out: list = []
    for item in items:
        if not isinstance(item, dict):
            out.append(item)
            continue
        name = next((item.get(k) for k in ("short_name", "name", "project_name", "level_name")
                     if item.get(k)), None)
        numeric = [v for v in item.values() if _is_number(v)]
        if name and name in seen and numeric and all(float(v) == 0 for v in numeric):
            continue
        if name:
            seen.add(name)
        out.append(item)
    return out


def _sanitize_mcp_payload(text: str) -> str:
    """把工具结果里的接口地址/内部编码/重复空行去掉后再交给模型。"""
    s = str(text or "").strip()
    if not s.startswith("{"):
        return text
    try:
        obj = json.loads(s)
    except (ValueError, TypeError):
        return text
    if not isinstance(obj, dict):
        return text
    cleaned = _clean_payload_value(obj)

    def _walk(value):
        if isinstance(value, dict):
            return {k: _walk(v) for k, v in value.items()}
        if isinstance(value, list):
            walked = [_walk(x) for x in value]
            return _drop_duplicate_zero_rows(walked)
        return value

    return json.dumps(_walk(cleaned), ensure_ascii=False)


@dataclass
class ToolOutcome:
    """一次工具执行的结果。"""

    name: str
    arguments: dict
    ok: bool
    data: object = None
    error: str | None = None
    # M3（2026-11-30）：接入受控是结构化信号，不靠错误文案关键词猜。
    #   heritage_query 据此拒绝联网兜底（兜底会绕过租户闸门）。默认 False 兼容所有旧构造点。
    accessDenied: bool = False

    def summary(self) -> str:
        """给事件流/日志用的单行摘要（截断，避免大 payload 刷屏）。"""
        if not self.ok:
            return f"{self.name} failed: {self.error}"
        text = str(self.data)
        return f"{self.name} ok: {text[:120]}{'…' if len(text) > 120 else ''}"


class ToolClient:
    """面向一次 run 的工具客户端（携带该 run 用户的 token）。"""

    # ★ 跨节点 MCP 工具缓存（2026-10-21 修根因）：graph 的 tools 节点与执行节点各自
    # from_request() 重建实例（运行期对象不进 checkpointer 状态），实例属性 _mcp_tools
    # 只存在于拉清单的那个实例上 ⇒ 执行节点的新实例查不到 —— 模型明明看到了工具，
    # invoke 却报「MCP 工具不存在或服务器未就绪」（实测复现）。故镜像一份按 token 键
    # （与 from_request 的配对键一致）挂在类上；同 token 每次 list 覆盖，不跨用户泄漏。
    #
    # ★ M3（2026-11-28）：键从「原始 token」改成「sha256 前 16 位」。
    #   原来 token 明文当 dict key：① 进 repr/dump 就是凭据外泄；② 每个用户一份且永不清理，
    #   长跑进程内存只增不减。这里同时加容量上限（超出淘汰最早写入的）。
    _MCP_TOOLS_BY_TOKEN: dict[str, dict[str, tuple[object, str]]] = {}
    # ★ 2026-12-10：同一份清单里**有哪些连接器**（只存 server code）。
    #   为什么需要：租户未接入/被停用后，该连接器整块不会出现在 manifest 里，
    #   于是工具查不到 ⇒ 旧实现只会说「MCP 工具不存在或服务器未就绪」。
    #   这句话被 heritage_query 收敛成「非遗数据源暂时不可用，请稍后重试」，
    #   用户（和模型）都以为是上游挂了，继续重试/降级，而不是「本租户没开这个能力」。
    #   「清单里根本没有这个连接器」与「网关挂了」「工具名真写错了」必须区分开，
    #   否则同一个报错文案对应三种完全不同的下一步动作。
    _MCP_SERVERS_BY_TOKEN: dict[str, set[str]] = {}
    # 连接器 code → 展示名（manifest 的 name，如「四川非遗（scfy）」）。
    # 2026-12-10：收口兜底文案要告诉用户「打开哪个连接器」，但**不能把内部 key 写给用户**
    # （`scfy` 这种代号不该出现在回答里）。展示名是唯一事实源就在 manifest 里，
    # 这里只做进程内缓存，不另建映射表（避免与前端展示名漂移）。
    _MCP_SERVER_NAMES: dict[str, str] = {}
    _MCP_CACHE_LIMIT = 256

    @staticmethod
    def _cache_key(token: str | None) -> str:
        t = (token or "").strip()
        if not t:
            return ""
        return hashlib.sha256(t.encode("utf-8")).hexdigest()[:16]

    @classmethod
    def _cache_put(cls, token: str | None, tools: dict) -> None:
        key = cls._cache_key(token)
        if not key:
            return
        cls._MCP_TOOLS_BY_TOKEN[key] = tools
        while len(cls._MCP_TOOLS_BY_TOKEN) > cls._MCP_CACHE_LIMIT:
            # dict 3.7+ 保序 ⇒ popitem(last=False) 等价于 FIFO 淘汰
            cls._MCP_TOOLS_BY_TOKEN.pop(next(iter(cls._MCP_TOOLS_BY_TOKEN)))

    @classmethod
    def _servers_put(cls, token: str | None, codes: set[str]) -> None:
        """记录「本次 manifest 里有这些连接器」。空集也要记（区分「从没拉过」与「拉了但没有」）。"""
        key = cls._cache_key(token)
        if not key:
            return
        cls._MCP_SERVERS_BY_TOKEN[key] = set(codes)
        while len(cls._MCP_SERVERS_BY_TOKEN) > cls._MCP_CACHE_LIMIT:
            cls._MCP_SERVERS_BY_TOKEN.pop(next(iter(cls._MCP_SERVERS_BY_TOKEN)))

    @classmethod
    def _servers_get(cls, token: str | None) -> set[str] | None:
        key = cls._cache_key(token)
        if not key:
            return None
        return cls._MCP_SERVERS_BY_TOKEN.get(key)

    def __init__(self, base_url: str, user_token: str | None, timeout: float = 10.0,
                 mcp_manifest: list[dict] | None = None):
        self._base_url = base_url.rstrip("/")
        self._token = (user_token or "").strip()
        self._timeout = timeout
        # list_tools 的失败原因。调用方据此区分「真的没有工具（200+空数组）」与
        # 「网关不可用/非 200（本来该有工具）」—— 两者都返回 []，但后者会导致
        # 知识库被静默跳过（见 graph/nodes.py 的 kb 降级提示）。
        self.list_error: str | None = None
        # 注入的 manifest（**仅测试用**：生产路径仍走 HTTP 拉取 /api/v1/mcp/manifest）。
        # 哨兵脚本用它绕过不可达的 Java 后端，构造一个本地可用的 MCP server 清单。
        self._mcp_manifest = mcp_manifest
        # MCP 连接器的失败原因（与 list_error 同口径：不抛，供 nodes.py 显式降级）。
        # 单个 server 连不上只记原因、其它 server 照常返回；全部失败也返回 []。
        self.mcp_error: str | None = None
        # 全名(mcp__<code>__<tool>) → (BaseTool 原对象, 原名)，供 invoke 按前缀回派。
        self._mcp_tools: dict[str, tuple[object, str]] = {}

    @classmethod
    def from_request(cls, user_token: str | None) -> "ToolClient":
        return cls(settings.aios_server_base_url, user_token)

    @property
    def enabled(self) -> bool:
        """无用户 token 时工具不可用（回声/纯推理模式）。"""
        return bool(self._token)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}

    async def list_tools(self) -> list[dict]:
        """拉取工具清单（OpenAI function 格式）。

        返回 [] 有两种截然不同的含义，必须可区分（旧实现把两者混为一谈）：
          - 网关正常、该用户确实没有工具 ⇒ ``list_error is None``；
          - 网关不可达 / 非 200 ⇒ ``list_error`` 有值。

        为什么重要：知识库工具就在这份清单里。失败时静默返回 [] 会让
        ``has_kb_tool([])`` 为假 ⇒ 预检索整段不跑、run 照样 SUCCESS，
        用户看到的是「AI 没查知识库就答了」，且没有任何告警。
        """
        self.list_error = None
        if not self.enabled:
            return []
        last_exc: str | None = None
        for attempt in range(2):            # 一次重试：吸收网关重启/瞬时 glitch
            try:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    resp = await client.get(f"{self._base_url}/api/v1/tools", headers=self._headers())
                    body = resp.json()
                if resp.status_code == 200 and isinstance(body.get("data"), list):
                    return body["data"]
                last_exc = f"status={resp.status_code}"
            except Exception as exc:        # noqa: BLE001 —— 统一收敛成可读原因
                last_exc = f"{type(exc).__name__}: {exc}"
            if attempt == 0:
                await asyncio.sleep(0.2)
        self.list_error = last_exc or "unknown"
        logger.error("list_tools failed after retry: %s（本轮知识库不可用，已在提示中显式告知模型）",
                     self.list_error)
        return []

    async def list_mcp_tools(self) -> list[dict]:
        """拉取 MCP 连接器工具并归一成 OpenAI function 形状（前缀 ``mcp__<serverCode>__<toolName>``）。

        与 ``list_tools`` 的失败语义同口径（契约 docs/59 §10.4 判据 4：失败不静默、但也不让整轮挂掉）：
          - ``mcp_hub_enabled`` 为假或无用户 token ⇒ 直接返回 ``[]`` 且 ``mcp_error is None``（不算失败）；
          - manifest 非 200 / 异常 ⇒ 记 ``mcp_error``、**不抛**、返回 ``[]``；
          - 单个 server 连不上 ⇒ 记原因（可拼接多个，截断 300 字），其它 server 照常；全部失败也返回 ``[]``。

        多个 server 用 ``asyncio.gather(return_exceptions=True)`` 并发拉取，不串行等。
        """
        self.mcp_error = None
        self._mcp_tools = {}
        # 任何一次 list 都先作废该 token 的跨节点缓存：开关关闭/清单拉取失败时，
        # 执行节点不得回落到上一轮的旧工具（W6 负向判据）。
        ToolClient._MCP_TOOLS_BY_TOKEN.pop(ToolClient._cache_key(self._token), None)
        ToolClient._MCP_SERVERS_BY_TOKEN.pop(ToolClient._cache_key(self._token), None)
        # 关闭开关或无 token ⇒ 与改造前逐字节一致：不连 hub、不发 manifest 请求、不注入任何 mcp__* 工具。
        if not settings.mcp_hub_enabled or not self.enabled:
            return []

        # 1) 取 manifest：测试可注入，否则走 Java /api/v1/mcp/manifest。
        try:
            if self._mcp_manifest is None:
                async with httpx.AsyncClient(timeout=settings.mcp_hub_timeout) as client:
                    resp = await client.get(f"{self._base_url}/api/v1/mcp/manifest",
                                            headers=self._headers())
                    body = resp.json()
                if resp.status_code != 200 or not isinstance(body.get("data"), list):
                    self.mcp_error = f"manifest status={resp.status_code}"
                    return []
                servers = body["data"]
            else:
                servers = self._mcp_manifest
        except Exception as exc:            # noqa: BLE001 —— 统一收敛成可读原因
            self.mcp_error = f"{type(exc).__name__}: {exc}"
            return []
        # 记下「本租户这次能看到哪些连接器」——**空集也要记**：
        # 空集 = 平台/租户确实没授权任何连接器（接入受控），与「拉清单失败」（mcp_error）
        # 是两件事，处理动作完全不同。放在 `not servers` 早返回之前，否则记不到。
        ToolClient._servers_put(self._token, {str(s.get("code") or "") for s in servers
                                            if str(s.get("code") or "").strip()})
        for _s in servers:
            _code = str(_s.get("code") or "").strip()
            _name = str(_s.get("name") or "").strip()
            if _code and _name:
                ToolClient._MCP_SERVER_NAMES[_code] = _name
        if not servers:
            return []

        # 2) 并发拉每个 server 的工具，并归一成 OpenAI function 形状（加前缀）。
        async def _load_one(srv: dict) -> list[dict]:
            code = srv.get("code")
            url = srv.get("url")
            # ★ handle_tool_errors=False（2026-11-06 修）：适配器默认 True，会把
            #   CallToolResult(isError=True) **转成一个 status="error" 的 ToolMessage 交回来**，
            #   而我们的 invoke 只认 list[dict] 形状 ⇒ 会走到最后一个 return，把失败报成 ok=True
            #   （用户看到「工具执行成功」但内容是 "Error executing tool …"）。
            #   置 False 后适配器改为抛 ToolException，由 invoke 的 except 统一收敛成 ok=False +
            #   服务端原始错误文本 —— 与「失败不静默」的契约（docs/59 §10.4 判据 4）一致。
            mcp_client = MultiServerMCPClient(
                {
                    code: {"transport": "streamable_http", "url": url,
                           "headers": {"Authorization": f"Bearer {self._token}"}}
                },
                handle_tool_errors=False,
            )
            # ★ H6（2026-11-28）：get_tools 没有任何超时。某个连接器「TCP 通但不响应」时
            #   这里会一直挂着，gather 也跟着挂（return_exceptions 不会救一个永不返回的协程），
            #   整轮 run 卡到外层看门狗才收 —— 用户看到的是「一直转圈」。
            raw_tools = await asyncio.wait_for(
                mcp_client.get_tools(),  # list[BaseTool]
                timeout=settings.mcp_hub_timeout)
            out: list[dict] = []
            for t in raw_tools:
                oai = convert_to_openai_tool(t)
                full = f"mcp__{code}__{t.name}"
                oai["function"]["name"] = full           # 仅改名字，description/parameters 不动
                self._mcp_tools[full] = (t, t.name)
                out.append(oai)
            return out

        results = await asyncio.gather(
            *[_load_one(s) for s in servers], return_exceptions=True)
        merged: list[dict] = []
        reasons: list[str] = []
        for r in results:
            if isinstance(r, Exception):
                reasons.append(str(r))
            else:
                merged.extend(r)
        if reasons:
            self.mcp_error = "; ".join(reasons)[:300]
        if self._token:
            ToolClient._cache_put(self._token, self._mcp_tools)
        return merged

    def _missing_mcp_tool(self, name: str, args: dict) -> "ToolOutcome":
        """``mcp__`` 工具查不到时，区分三种完全不同的原因（2026-12-10 真机）。

        旧实现只有一句话「MCP 工具不存在或服务器未就绪」，于是三种情况一个文案：
          ① 网关不可达（``mcp_error`` 有值）—— 该重试/告警；
          ② **本租户未接入该连接器**（清单拉成功了，但里面没有这个 server）——
             属安全闸门，必须报「接入受控」，绝不能当上游故障去重试或联网绕；
          ③ 工具名真不存在（有该 server 的工具，但没这一个）—— 调用方写错了。
        真机后果：租户被停用后问非遗，模型拿到 ① 的文案并据此说「数据源暂时不可用」，
        用户以为上游挂了，实际是「你们租户没开这个能力」。
        """
        server = name.split("__")[1] if name.count("__") >= 2 else ""
        known = ToolClient._servers_get(self._token)
        if self.mcp_error:
            return ToolOutcome(name=name, arguments=args, ok=False,
                               error=f"MCP 网关不可用：{self.mcp_error}")
        # known 为 None ⇒ 本轮从没成功拉过清单，无法判断是否接入，保持旧文案（不猜）。
        if server and known is not None and server not in known:
            return ToolOutcome(
                name=name, arguments=args, ok=False, accessDenied=True,
                error=f"接入受控：「{server}」未对当前租户开放（未接入或已停用），"
                      "本次调用未执行；不得用联网结果替代")
        return ToolOutcome(name=name, arguments=args, ok=False,
                           error="MCP 工具不存在或服务器未就绪：" + name)

    async def invoke(self, name: str, arguments: dict | None = None) -> ToolOutcome:
        """执行单个工具；网络/契约异常统一收敛为 ok=False，交由模型组织失败回答。

        ``mcp__`` 前缀 ⇒ 走 MCP 连接器通道（按 _mcp_tools 回派到对应 BaseTool）；
        其余名称 ⇒ 既有 Java 网关路径，行为完全不变。
        """
        args = arguments or {}
        # ★ 内置联网检索分支：不走 Java 网关（它没有也不会注册这些工具），
        #   也不走 MCP。放在最前面是因为它既不依赖用户 token 也不依赖 hub 是否开启 ——
        #   未登录/网关挂了也该能联网查（否则「联网」这个能力会随环境消失）。
        if web_search_tool.is_web_tool(name):
            ok, data, error = await web_search_tool.invoke(name, args)
            return ToolOutcome(name=name, arguments=args, ok=ok, data=data, error=error)
        # ★ 非遗多维查询：本身不直连上游，内部复用本实例的 MCP 通道（租户闸门/熔断不绕开）。
        #   传入 self.invoke 而不是另起一个 ToolClient，保证 token 与工具清单同源。
        if heritage_query_tool.is_heritage_tool(name):
            data = await heritage_query_tool.invoke(args, invoke_fn=self.invoke)
            return ToolOutcome(name=name, arguments=args, ok=bool(data.get("ok")),
                               data=data, error=data.get("error"),
                               accessDenied=data.get("mode") == "denied")
        # ★ 非遗工坊一站式查询：与 heritage_query 同通道（复用 self.invoke），
        #   确定性串起 shop_* 四步；刻意不联网，避免绕过非遗连接器租户闸门。
        if heritage_workshop_tool.is_heritage_workshop_tool(name):
            data = await heritage_workshop_tool.invoke(args, invoke_fn=self.invoke)
            return ToolOutcome(name=name, arguments=args, ok=bool(data.get("ok")),
                               data=data, error=data.get("error"),
                               accessDenied=data.get("mode") == "denied")
        # ★ 生态保护区按县查询：确定性逐县调用 eco_tourist_county_data
        #   （另一条 eco_road_data 按县编码恒返空，模型自选时会导致「首次查不到」）。
        if heritage_eco_tool.is_heritage_eco_tool(name):
            data = await heritage_eco_tool.invoke(args, invoke_fn=self.invoke)
            return ToolOutcome(name=name, arguments=args, ok=bool(data.get("ok")),
                               data=data, error=data.get("error"),
                               accessDenied=data.get("mode") == "denied")
        # ★ MCP 连接器分支：前缀分流。先查本实例（同一实例拉过清单，如哨兵 W3/W5），
        #   再查类级跨节点缓存（生产主路径：tools 节点拉清单、执行节点新实例）。
        #   找不到映射是负向判据（必须显式报错，不能回落 Java 网关）。
        if name.startswith("mcp__"):
            entry = self._mcp_tools.get(name) or \
                ToolClient._MCP_TOOLS_BY_TOKEN.get(
                    ToolClient._cache_key(self._token), {}).get(name)
            if entry is None:
                return self._missing_mcp_tool(name, args)
            tool_obj = entry[0]
            try:
                # H6：工具调用必须设上限。docs/126 §2 收紧：旧值
                # `max(30, hub_timeout*3)` = 30s，单次挂起就破 15s 门禁；
                # 现在与 hub 超时同量级（默认 8s），超时即判失败而非拖垮整轮。
                # 连接器真正慢（如批量导出）应改走异步任务，不靠拉长同步等待。
                resp = await asyncio.wait_for(
                    tool_obj.ainvoke(args),     # BaseTool：内部完成 MCP tools/call
                    timeout=max(8.0, float(settings.mcp_hub_timeout)))
                # ① ToolMessage 形态：适配器（handle_tool_errors=True 时）把 MCP 执行错误
                #    包成 ToolMessage(status="error") 返回。必须判失败 —— 否则又是「失败报成功」。
                #    本类已改用 handle_tool_errors=False 让它抛异常，这里是对旧/新适配器的兜底。
                if getattr(resp, "status", None) == "error":
                    detail = getattr(resp, "content", None)
                    return ToolOutcome(name=name, arguments=args, ok=False,
                                       error=str(detail or "MCP 工具返回错误")[:1000])
                # ② content blocks（list[dict]）形态：逐个找 text / isError。
                if isinstance(resp, list) and resp and isinstance(resp[0], dict):
                    parts: list[str] = []
                    is_error = False
                    for c in resp:
                        if not isinstance(c, dict):
                            continue
                        if c.get("type") == "text":
                            parts.append(c.get("text", ""))
                        if c.get("isError"):
                            is_error = True
                        # hub 按 docs/59 §10.3 返回 isError=True 的 CallToolResult，但
                        # langchain-mcp-adapters 归一成纯 text block 时**丢掉 isError 标记**，
                        # 只留下 FastMCP 客户端的固定错误前缀（实测：空参调用返回
                        # ok=true + "Error executing tool …" 文本，模型误以为成功）。
                        # 该前缀是 FastMCP 客户端包装层固有的，按前缀判失败不是猜。
                        if str(c.get("text", "")).startswith("Error executing tool"):
                            is_error = True
                    data = "\n".join(parts)
                    # 用户可见性收口：原始载荷里的 endpoint / 行政区划编码 / 重复空行
                    # 只留服务端日志，不回注模型（2026-12-02 用户截图反馈）。
                    data = _sanitize_mcp_payload(data)
                    if is_error:
                        return ToolOutcome(name=name, arguments=args, ok=False,
                                           error=data or "MCP 工具返回错误")
                    # ③ 业务失败标记（2026-11-27 实测缺陷）：hub 的连接器工具按契约返回
                    #    `{"ok": false, "accessDenied": true, "errors": "接入受控：…"}` 这种
                    #    **正常 text block**，既没有 isError 也没有 FastMCP 错误前缀。
                    #    上面的判据全落空 ⇒ 返回 ok=True，模型看到「工具成功」就照着往下写；
                    #    而 data 里明明写着 ok=false / accessDenied=true。
                    #    这里按载荷自身的 ok 字段收口：只有**明确的 false** 才判失败，
                    #    缺失/其它值维持成功（不能把 {"ok":"true"} 之类的宽松写法误判）。
                    payload_ok = _payload_failed(data)
                    if payload_ok is not None:
                        return ToolOutcome(name=name, arguments=args, ok=False,
                                           error=payload_ok[:1000] or "连接器返回失败", data=data,
                                           accessDenied=_payload_access_denied(data))
                    return ToolOutcome(name=name, arguments=args, ok=True, data=data)
                return ToolOutcome(name=name, arguments=args, ok=True, data=resp)
            except Exception as exc:
                logger.warning("mcp invoke %s failed: %s", name, exc)
                return ToolOutcome(name=name, arguments=args, ok=False, error=str(exc)[:300])
        if not self.enabled:
            return ToolOutcome(name=name, arguments=args, ok=False, error="工具网关不可用（缺少用户凭证）")
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(
                    f"{self._base_url}/api/v1/tools/invoke",
                    json={"name": name, "arguments": args},
                    headers=self._headers(),
                )
                body = resp.json()
            if resp.status_code != 200:
                return ToolOutcome(name=name, arguments=args, ok=False, error=f"HTTP {resp.status_code}")
            data = body.get("data")
            if isinstance(data, dict) and data.get("ok") is True:
                return ToolOutcome(name=name, arguments=args, ok=True, data=data.get("data"))
            return ToolOutcome(name=name, arguments=args, ok=False,
                               error=str((data or {}).get("error") if isinstance(data, dict) else body.get("message")))
        except Exception as exc:
            logger.warning("invoke %s failed: %s", name, exc)
            return ToolOutcome(name=name, arguments=args, ok=False, error=str(exc)[:200])
