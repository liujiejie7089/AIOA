"""服务配置：agent/.env（模块唯一配置入口，不入库）+ 环境变量。

优先级：已存在的环境变量 > agent/.env > 代码默认值。
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field

from aios_ai.security.service_jwt import DEV_SECRET as DEV_SERVICE_JWT_SECRET


def _load_dotenv() -> None:
    """轻量 .env 加载：读 agent/.env 的 KEY=VALUE 注入环境变量。

    规则：已存在的环境变量优先（不覆盖），支持 # 注释与引号值；
    不引入 python-dotenv 依赖。
    """
    env_file = Path(__file__).resolve().parents[1] / ".env"
    if not env_file.is_file():
        return
    try:
        for raw in env_file.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass  # .env 不可读不算致命，继续用环境变量


_load_dotenv()


class Settings(BaseModel):
    """agent 服务运行期配置。"""

    # 服务间调用 JWT（Java aios-server 签发的 service JWT，HS256，5min）。
    # **默认值与 Java 侧 DevSecretPlaceholders.SERVICE_JWT 逐字相同**，否则本地开发会全 401。
    # `/internal/v1/*` 已强制校验（见 app/main.py 的中间件）；生产用 SERVICE_JWT_SECRET 覆盖。
    service_jwt_secret: str = Field(default=DEV_SERVICE_JWT_SECRET, alias="SERVICE_JWT_SECRET")

    # Java 业务后端地址，agent 回调（tools/invoke、runs 上报）使用
    aios_server_base_url: str = Field(default="http://aios-server:8080", alias="AIOS_SERVER_BASE_URL")

    # 默认模型引用，对应 model_gateway 注册表中的 key（echo/deepseek/dashscope/vllm/ollama）
    model_default: str = Field(default="echo", alias="MODEL_DEFAULT")

    # 决策轮是否走上游 SSE 流式（True=真实增量直出；False=非流式取回后本地切片）
    agent_stream: bool = Field(default=True, alias="AGENT_STREAM")

    # 一轮内多个工具调用是否并发执行（依赖由模型给出的顺序决定，彼此独立时收益最大）
    agent_parallel_tools: bool = Field(default=True, alias="AGENT_PARALLEL_TOOLS")

    # 一轮内并发执行的上限（与编排器同义，防止一次把业务网关打满）
    agent_max_concurrency: int = Field(default=4, alias="AGENT_MAX_CONCURRENCY")

    # —— 快速回答模式（thinking=false，2026-12-08 用户口径）——
    # 关闭思考时用户要的是「首字快、总时长短」，光靠提示词不够（模型仍可能长篇输出），
    # 运行时必须同时收口：限生成长度 + 设墙钟时限。
    #
    # 生成上限：常规问答 512~1024 tokens 足够给结论 + 两三条理由；
    # 设 0 = 不额外限制（沿用模型配置），便于回滚。
    # 生成上限：常规问答给结论 + 两三条理由足够。
    # ★ 2026-12-10 由 768 提到 1536：关思考后思维链已不下发（thinking=disabled），
    #   768 全部给正文仍不够写「532 家 + 10 行类别表 + 区域说明」（真机 1067 字时
    #   被 max_tokens 截断）。1536 覆盖一屏半的长表；设 0 = 不额外限制（沿用模型配置）。
    agent_fast_max_tokens: int = Field(default=1536, alias="AIOS_FAST_MAX_TOKENS")
    # 墙钟时限（秒）：到点后不再发起工具轮，已生成正文直接收口并追加「（回答已简化）」。
    # ★ 2026-12-09 真机重新标定：8 秒在「一问需要查一次库」时根本不够 ——
    #   「四川省有哪些国家级非遗代表性项目？按类别说说」实测 prepare 1.3s + 工具轮 2.1s
    #   + 工具 0.5s + 正文 4~6s，8 秒到点时表格刚写表头就被切断。12 秒能覆盖
    #   「1~2 轮工具 + 一张 10 行表」，同时仍远低于 15 秒目标。设 0 = 关闭该护栏。
    agent_fast_deadline_seconds: float = Field(default=12.0, alias="AIOS_FAST_DEADLINE_SECONDS")

    # 深度思考模式的软截止（2026-12-10）：deep 模型单次流式生成可能持续 100s+，
    # 而全局硬护栏是 120s ⇒ 用户会等满 2 分钟后收到「生成失败」。
    # 到该时限后停止本轮生成、保留已生成正文并收口，不再开新工具轮/补齐轮。
    # 60s 覆盖正常深度问答（实测 30–51s），同时把长尾截在 120s 硬护栏之前。
    agent_deep_deadline_seconds: float = Field(default=60.0, alias="AIOS_DEEP_DEADLINE_SECONDS")

    # ---- 深度模式提速三旋钮（2026-12-10 用户反馈「思考模式太慢」）----
    # 深度模式原先**三样都没有上限**：max_tokens 不限、工具轮最多 4 轮、推理档位不下发，
    # 长尾可以跑到 60s 软截止。三个旋钮默认都是「不改变现状」，只有显式配置才生效，
    # 因此不会影响任何既有行为；给运维留的是「按机器/模型调快」的口子。
    #   · AIOS_DEEP_MAX_TOKENS      0 = 不限（沿用模型配置）；建议 2500~3500
    #   · AIOS_DEEP_MAX_TOOL_ROUNDS 0 = 用 MAX_TOOL_ROUNDS(4)；建议 2~3
    #   · AIOS_DEEP_REASONING_EFFORT "" = 不下发；可填 low / medium / high
    #     （仅当模型配置里声明了 reasoning_effort 时才下发，避免不认识的网关 400）
    agent_deep_max_tokens: int = Field(default=0, alias="AIOS_DEEP_MAX_TOKENS")
    agent_deep_max_tool_rounds: int = Field(default=0, alias="AIOS_DEEP_MAX_TOOL_ROUNDS")
    agent_deep_reasoning_effort: str = Field(default="", alias="AIOS_DEEP_REASONING_EFFORT")
    # ★ 2026-12-10 P4：深度模式**两段式** —— 决策轮用推理模型，工具结果已齐的轮次
    # 改用同厂非推理模型写答案。默认 True；设 0 回滚到「全程推理模型」。
    #
    # 实测依据（scripts/_profile_answer_latency.py）：工坊分布一题 77.5s 里 **69.8s 是
    # 最终轮思考**（7338 字），内容是把工具结果逐行重抄一遍再重新加总 —— 那是机械劳动，
    # 不是推理；而 hub 侧已对合计、代表项目做了确定性纠偏，模型只需照抄。
    # 深度模式的「思考」价值在**决定查什么、怎么查**（决策轮），不在把数据抄成表格。
    agent_deep_final_fast: bool = Field(default=True, alias="AIOS_DEEP_FINAL_FAST")
    # 快速模式最多允许几轮工具调用。
    # ★ 2026-12-09 由 1 改为 2：真机发现「1 轮」会让模型在第二轮**把工具调用写成正文**
    #   （它还想查一次），正文被抑制后只能再补一轮 —— 三轮里有一轮完全白烧。
    #   给到 2 轮，那一轮就能真正查到数据，总轮次反而更少、答案更完整。
    #   绝大多数「查一个事实」仍在一轮内结束，上限不等于实际轮次。
    agent_fast_max_tool_rounds: int = Field(default=2, alias="AIOS_FAST_MAX_TOOL_ROUNDS")
    # 关闭思考时实际使用的模型 ref（provider key）。留空 = 自动挑「同厂非推理模型」。
    # 为什么需要（2026-12-09 真机）：默认模型是 deepseek-reasoner，关掉思考后仍在后台
    # 生成整段思维链（只是不外发），15.7s 被截断只剩表头。换成同厂的 deepseek-flash 后
    # 同一问句 3~5s 出完整表格。显式配置可让管理端固定某个快模型。
    agent_fast_model_ref: str = Field(default="", alias="AIOS_FAST_MODEL_REF")

    # 数据库（M2+ 持久化会话/审批），M1 不连接
    pg_dsn: str = Field(default="", alias="PG_DSN")

    # HITL（人工澄清）：开启后图挂 checkpointer，模型可调用 ask_user 暂停等待用户选择，
    # 由 /internal/v1/runs/{id}/resume 续跑。**默认关** —— 关闭时链路与既有实现逐字节一致
    # （不挂 checkpointer、不注入 ask_user 工具），既有契约零回归。
    agent_hitl: bool = Field(default=False, alias="AIOS_HITL")

    # MCP 连接器 Hub 总开关（契约 docs/59 §10.3）。**默认关** —— 关闭时工具表与改造前逐字节一致
    # （不连 hub、不发 manifest 请求、不注入任何 mcp__* 工具），既有契约零回归。
    # 开启后由 ToolClient 经 Java /api/v1/mcp/manifest 发现已信任服务器，工具并入模型。
    mcp_hub_enabled: bool = Field(default=False, alias="AIOS_MCP_HUB")

    # MCP 连接器清单/工具拉取超时（秒），与 ToolClient 的 _timeout 同量级。
    # manifest 请求与每个 server 的 get_tools 都受此约束，避免 hub 抖动拖垮整轮。
    mcp_hub_timeout: float = Field(default=8.0, alias="AIOS_MCP_TIMEOUT")

    # 非遗名称检索的分页搜索开关（默认开，2026-12-10）。
    # 开启后 heritage_query 用 hub 的 project_search/inheritor_search 服务端翻页，
    # 不再只看第一页 100 条；设为 0/False 退回旧的 *_list_by_area 首页行为（灰度回滚）。
    scfy_search_enabled: bool = Field(default=True, alias="AIOS_SCFY_SEARCH")

    # 本地非遗索引（Phase 1，2026-12-10）。索引存在时名称检索走本地 SQLite，
    # 毫秒级返回且不打上游；文件不存在或开关关闭时回退 hub 分页搜索。
    # 路径默认 agent/data/ich_index.sqlite3，可用 AIOS_ICH_INDEX 覆盖。
    ich_index_enabled: bool = Field(default=True, alias="AIOS_ICH_INDEX_ENABLED")
    ich_index_path: str = Field(default="", alias="AIOS_ICH_INDEX")

    # 联网检索（web_search / web_fetch）：内置工具，不需要密钥、不依赖连接器授权。
    # **默认开**：用户说「在网上找」「查最新的」时模型必须有真实可用的检索工具，
    # 否则只能拿邮件/知识库工具冒充（2026-10-30 实测：用户让联网找工作政策，
    # 模型回「未能找到关于就业政策的邮件」）。关掉时工具表与改造前逐字节一致。
    web_search_enabled: bool = Field(default=True, alias="AIOS_WEB_SEARCH")

    # 联网检索单次超时（秒）。搜索页 8s、正文抓取 10s，都在工具内部收敛成 ok=False，
    # 不抛异常、不拖垮整轮。
    web_search_timeout: float = Field(default=12.0, alias="AIOS_WEB_TIMEOUT")

    # 联网检索「分支 D」开关（2026-12-05）。
    # 分支 D = 检索不到权威专项资料时，允许用通识/行业共识作答，但必须声明
    # 「缺少最新专项报告」。普通问答场景默认保留（对齐官网效果）；
    # 业务上严格要求「无权威资料绝对不能输出」的租户把它关掉即可 ——
    # 关掉后提示词不再出现分支 D，模型在证据不足时只能走「如实说明检索不足」。
    search_allow_consensus: bool = Field(default=True, alias="AIOS_SEARCH_ALLOW_CONSENSUS")

    # 跨源数据聚合（2026-11-03）：用户说「总结周报/汇总本周进展」时，
    # 由代码**确定性**扇出企微会话 / 待办 / 日历 / 邮箱 / 审批，拼成素材包并标注来源。
    # **默认开** —— 这是「智能数据聚合」能力本身；关掉只是回到「模型自己想到才查」。
    # 触发面很窄（见 aios_ai/aggregate/plan.py 的 AGGREGATE_RE），不会影响普通问答。
    aggregate_enabled: bool = Field(default=True, alias="AIOS_AGGREGATE")

    # 挂起态存储连接串（仅 agent_hitl=true 时使用）；**留空 = 内存（本地默认）**：
    #    （空）/ memory        —— InMemorySaver，本地零依赖；进程重启即丢
    #    redis://host:port/db  —— 生产用（本项目生产环境的 Redis）；**必须是 Redis Stack**
    #                             （RediSearch + RedisJSON），普通 Redis 会 FT.INFO 失败
    #    sqlite:///<path>      —— 可选：单机持久化，无需外部服务
    checkpoint_url: str = Field(default="", alias="AIOS_CHECKPOINT_URL")

    # S1（docs/113）提示词分层：auto=仅确定性非遗事实/统计问句用事实档；
    # off/full=全量（逐字等价旧行为，排障用）；fact=强制事实档（仅受控评测）。
    prompt_profile: str = Field(default="auto", alias="AIOS_PROMPT_PROFILE")

    # 服务监听
    host: str = Field(default="0.0.0.0", alias="HOST")
    port: int = Field(default=8000, alias="PORT")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")


def _load() -> Settings:
    # ⚠ 2026-12-05：这里原来只显式传了 15 个键，其余字段（AIOS_WEB_SEARCH / AIOS_WEB_TIMEOUT /
    # AIOS_SEARCH_ALLOW_CONSENSUS / AIOS_AGGREGATE 等）全部落到 Field 默认值 ——
    # **环境变量对它们完全不生效**，运维在 .env 里写了等于没写（典型「配置改了不生效」）。
    # 现在改成按 alias 全量读取：alias 就是环境变量名，取不到才回落字段默认值。
    # 例外：SERVICE_JWT_SECRET 必须用 `or DEV_SECRET`（见下方注释）。
    kwargs: dict[str, object] = {}
    for name, field in Settings.model_fields.items():
        alias = field.alias or name
        if alias in os.environ:
            kwargs[alias] = os.environ[alias]
    # SERVICE_JWT_SECRET 必须在 kwargs **之后**覆盖回去：它在 kwargs 里出现（.env 里写了
    # 空串）时会把下面的 `or` 回落结果盖掉，鉴权就变成「失败关闭」⇒ 全站 /internal/v1/* 一起 401。
    return Settings(
        **{
            **kwargs,
            # ⚠ 这里**不能**写 os.getenv("SERVICE_JWT_SECRET", "")：显式传空串会覆盖字段默认值，
            # 而 verify() 对空密钥是「失败关闭」⇒ 全站 /internal/v1/* 一起 401。
            # 2026-10-18 实测踩到：加了鉴权后 Java → agent 全链路直接 401，配置默认值形同虚设。
            "SERVICE_JWT_SECRET": os.getenv("SERVICE_JWT_SECRET") or DEV_SERVICE_JWT_SECRET,
        }
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """获取全局配置单例（测试用 get_settings.cache_clear() 重置）。"""
    return _load()


settings = get_settings()
