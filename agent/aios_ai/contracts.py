"""接口数据模型：与 docs/04-接口契约/internal-agent.yaml 严格一致。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class PageContext(BaseModel):
    """页面上下文快照（子应用经 SDK 上报）。"""

    appCode: str | None = None
    page: str | None = None
    pageTitle: str | None = None
    entityType: str | None = None
    entityId: str | None = None
    filters: dict[str, Any] | None = None
    selection: list[str] | None = None


class UserContext(BaseModel):
    """用户上下文（必填 user_id / tenant_id / roles）。"""

    user_id: int
    tenant_id: int
    username: str | None = None
    roles: list[str] = Field(default_factory=list)
    trace_id: str | None = None


class AttachmentDoc(BaseModel):
    """用户在对话内上传、仅供 AI 参考的文档（不进知识库）。

    由后端（Java）在会话里随请求下发，键名 ``attachment_docs`` 照抄后端契约，
    agent 侧只做「参考上下文」注入，不参与知识库检索、不持久化。
    """

    file_id: int | None = None
    name: str | None = None
    text: str = ""
    truncated: bool = False


class ModelCredential(BaseModel):
    """本次运行使用的**模型账号**（2026-11-03，docs/71）。

    与 ``model_ref`` 的分工：``model_ref`` 选「用哪个 provider」，
    本结构决定「用谁的凭证」——同一个 deepseek，A 用自己注册的、B 用公司的，
    provider 相同而 Key 不同。

    ``api_key`` 由 Java 侧从 ``model_credential`` 解密后随本次请求下发，
    **只驻留本进程内存、不落盘、不写日志**（与连接器凭据同口径）。
    缺省（None）= 走平台默认通道（环境变量 / 管理端推送），行为与改动前逐字一致。
    """

    credentialId: int | None = None
    providerKey: str | None = None
    baseUrl: str | None = None
    model: str | None = None
    apiKey: str | None = None
    # 归属：谁在付钱。agent 侧只透传记录，不参与决策。
    ownerType: str | None = None
    chargeUserId: int | None = None
    companyCharged: bool | None = None


class RunRequest(BaseModel):
    """POST /internal/v1/runs 请求体。"""

    run_id: str
    conversation_id: int
    text: str
    attachments: list[int] | None = None
    # 对话内上传的参考文档（后端经 ExpertConfig / 会话上下文下发，键名照抄契约）
    attachment_docs: list[AttachmentDoc] | None = None
    context: PageContext | None = None
    agent_code: str | None = None
    model_ref: str | None = None
    # 本次运行使用的模型账号（谁注册的 Key）。缺省 = 走平台默认通道。
    # 必须与 model_ref 分开：模型选型与凭证归属是两个正交维度（docs/71 §2）。
    model_credential: ModelCredential | None = None
    user_context: UserContext
    history: list[dict[str, Any]] | None = None
    # 发起方用户 accessToken（M2 工具回调）：调用业务工具网关时透传，工具权限 = 用户权限
    user_token: str | None = None
    # 职责范围（V21）：会话绑定数字员工时下发，用于限定回答边界（越界拒答）
    # 键：worker_id / name / role / role_name / duty / permission
    scope: dict[str, Any] | None = None
    # 当前项目（有项目会话时由后端下发，键名照抄后端契约）：{id,name,type,status}
    project: dict[str, Any] | None = None
    # 专家生效配置（方案 P4 / B5）：由后端 ExpertConfigService.resolve 下发，
    # 键：enabled/visibleScope/kbScope/model/temperature/topK/threshold/retrievalMode/tools/sort/chunkSize/chunkOverlap
    # agent 据此真实驱动推理与检索，并把最终值回传 message.completed.effective_params。
    expert_settings: dict[str, Any] | None = None
    # 会话级专家画像（V88 链路补齐）：由 Java 后端按 chat_conversation.expert_key 解析 ai_expert 后下发，
    # 键：key / name / summary / intro / tags / recs / system_prompt / knowledge_scope。
    # 顶层字段（与 scope 区分）：数字员工职责边界走 scope，专家人设走本字段；二者互斥（worker 优先）。
    # 来源：后端 RunService.buildExpertProfile → AgentRunRequest.expert；agent 侧 RunRequest.expert 直接读取。
    expert: dict[str, Any] | None = None
    # 对话级知识库开关：由 Java 后端从 CreateRunRequest 透传；缺省视为 True。
    # True（或缺省）= 知识库可用且优先；False = 本次 run 完全不使用知识库。
    # 必须是顶层字段：RunRequest.context 是 PageContext 模型，未知键会被丢弃，
    # 只有顶层字段才能被 pydantic 正确解析（见 _auto_d0aa64a2 需求）。
    kb_on: bool | None = None
    # 当前租户可用表单清单（Java 从 form_template 查得并随 run 下发）：
    # [{code,name,module_code,biz_type}]。agent 侧只用于系统提示，不查库、不生成 fields[]。
    # 清单为空时该字段不下发（None），agent 侧据此保持与改动前逐字一致。
    available_forms: list[dict[str, Any]] | None = None
    # 确定性开表提示（Java 侧判定，单一判定点）：`{form_code, reason}`。
    # 当「该数字人只绑一张表 + 用户原话点名了这项任务」时由后端下发；agent 在模型
    # **没有自己调 request_form** 的收尾轮据此补一次真实 `interrupt()`——必须在图里开表，
    # 否则只有帧没有断点，用户提交表单后无从续跑。
    form_hint: dict[str, Any] | None = None
    # 会话内跨数字人转交（handoff）通知：由 Java 后端在「同一会话改绑数字人」时下发，
    # 键：from_worker_id / from_worker_name / to_worker_id / to_worker_name / task_name / question。
    # 非空时提示词会追加一段说明，让接收方数字人直接承接同一句用户原话、不要要求重述。
    handoff: dict[str, Any] | None = None
    # 本次对话**不调用**的连接器 code 列表（对话级开关，2026-10-31）。
    #
    # 语义边界（用户口径：「关闭时不解绑连接器，只是本次对话不调用对应的应用」）：
    #   · 这只是**本次对话**的工具屏蔽，不改任何持久状态；
    #   · 连接器的授权、trusted 状态、manifest 可见性**完全不动**
    #     ⇒ 关掉再打开不需要重新扫码（这是与旧「关闭=disconnect」最本质的区别）。
    # 键名与后端 CreateRunRequest.disabled_connectors 一致。
    # 缺省（None/空表）= 不屏蔽任何连接器，工具清单与改动前逐字节一致。
    disabled_connectors: list[str] | None = None

    # 对话级「思考」开关（2026-12-08 用户口径）：**三态**，None 必须与改造前逐字一致。
    #
    #   True  = 深度思考：先内部推理（走 think 通道，前端折叠展示），再给**独立可读**答案；
    #           涉及数据先核对口径，信息不足要直说。
    #   False = 快速响应：不生成/不展示任何思考过程，答案长度受控（简单 1 段、常规 ≤3 段），
    #           运行时同时收紧 max_tokens 并设 8 秒收口时限，优先首字与总时长。
    #   None  = 旧前端没传（或前端没做这个开关）⇒ 不注入任何模式段、不禁 think 通道，
    #           行为与改造前逐字节一致（哨兵口径）。
    #
    # 键名与 Java CreateRunRequest.thinking / AgentRunRequest.thinking 一致。
    thinking: bool | None = None


class SubTaskSpec(BaseModel):
    """多任务协同中的一个子任务（POST /internal/v1/tasks）。

    ``dependsOn`` 里的 id 全部成功后本任务才开始；入参里的 ``"$taskId"`` /
    ``"$taskId.field"`` 会被替换成前序任务的产出 —— 依赖关系的表达放在计划里，
    不靠模型再推理一轮。
    """

    id: str
    title: str | None = None
    tool: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    dependsOn: list[str] = Field(default_factory=list)


class TaskPlanRequest(BaseModel):
    """POST /internal/v1/tasks 请求体：一份显式的多任务执行计划。"""

    run_id: str
    conversation_id: int = 0
    text: str | None = None
    user_context: UserContext
    user_token: str | None = None
    tasks: list[SubTaskSpec] = Field(default_factory=list)
    max_concurrency: int | None = None


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # DeepSeek 官方 usage 里区分缓存命中/未命中，命中价只有未命中的 1/50。
    # 旧上游没有这两个字段 ⇒ 调用方把全部输入当未命中（保守计量）。
    prompt_cache_hit_tokens: int = 0
    prompt_cache_miss_tokens: int = 0


class CompleteRequest(BaseModel):
    """POST /internal/v1/complete 请求体（非流式单轮补全，供数字员工定时任务等内部调用）。"""

    prompt: str
    system: str | None = None
    model_ref: str | None = None
    max_tokens: int | None = None


class CompleteResponse(BaseModel):
    content: str
    model: str
    usage: Usage = Field(default_factory=Usage)


class ResumeRequest(BaseModel):
    """POST /internal/v1/runs/{runId}/resume 请求体。

    两种形态共用同一端点（契约 docs/04 第 46-70 行只定义了审批形态，此处向后兼容扩展）：
      - **澄清（本试点）**：``answer`` 携带用户在单选卡上选择的值（选项 value 或自由文本）；
      - **审批（M3）**：``approval_id`` + ``decision``(APPROVE/REJECT) + ``args_override``。
    两者至少提供一个，由 agent 侧按「先 answer、后 decision」判定。
    """

    answer: Any = None
    approval_id: str | None = None
    decision: str | None = None
    args_override: dict[str, Any] | None = None


class SseEvent(BaseModel):
    """SSE 事件：seq 单调递增，type 即 SSE event 名，data 为 JSON 对象。"""

    seq: int
    type: str
    data: dict[str, Any] = Field(default_factory=dict)
