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

    # 服务监听
    host: str = Field(default="0.0.0.0", alias="HOST")
    port: int = Field(default=8000, alias="PORT")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")


def _load() -> Settings:
    return Settings(
        **{
            # ⚠ 这里**不能**写 os.getenv("SERVICE_JWT_SECRET", "")：显式传空串会覆盖字段默认值，
            # 而 verify() 对空密钥是「失败关闭」⇒ 全站 /internal/v1/* 一起 401。
            # 2026-10-18 实测踩到：加了鉴权后 Java → agent 全链路直接 401，配置默认值形同虚设。
            "SERVICE_JWT_SECRET": os.getenv("SERVICE_JWT_SECRET") or DEV_SERVICE_JWT_SECRET,
            "AIOS_SERVER_BASE_URL": os.getenv("AIOS_SERVER_BASE_URL", "http://aios-server:8080"),
            "MODEL_DEFAULT": os.getenv("MODEL_DEFAULT", "echo"),
            "AGENT_STREAM": os.getenv("AGENT_STREAM", "true"),
            "AGENT_PARALLEL_TOOLS": os.getenv("AGENT_PARALLEL_TOOLS", "true"),
            "AGENT_MAX_CONCURRENCY": os.getenv("AGENT_MAX_CONCURRENCY", "4"),
            "PG_DSN": os.getenv("PG_DSN", ""),
            "AIOS_HITL": os.getenv("AIOS_HITL", "false"),
            "AIOS_CHECKPOINT_URL": os.getenv("AIOS_CHECKPOINT_URL", ""),
            "AIOS_MCP_HUB": os.getenv("AIOS_MCP_HUB", "false"),
            "AIOS_MCP_TIMEOUT": os.getenv("AIOS_MCP_TIMEOUT", "8.0"),
            "HOST": os.getenv("HOST", "0.0.0.0"),
            "PORT": os.getenv("PORT", "8000"),
            "LOG_LEVEL": os.getenv("LOG_LEVEL", "INFO"),
        }
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """获取全局配置单例（测试用 get_settings.cache_clear() 重置）。"""
    return _load()


settings = get_settings()
