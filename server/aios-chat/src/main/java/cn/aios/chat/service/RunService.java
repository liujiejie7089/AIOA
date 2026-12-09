package cn.aios.chat.service;

import cn.aios.chat.config.AgentProperties;
import cn.aios.chat.dto.AgentRunRequest;
import cn.aios.chat.dto.AgentUserContext;
import cn.aios.chat.entity.AgentRun;
import cn.aios.chat.entity.AgentRunStep;
import cn.aios.chat.entity.ChatConversation;
import cn.aios.chat.entity.ChatMessage;
import cn.aios.chat.mapper.AgentRunMapper;
import cn.aios.chat.mapper.AgentRunStepMapper;
import cn.aios.chat.mapper.ChatConversationMapper;
import cn.aios.chat.mapper.ChatMessageMapper;
import cn.aios.common.exception.BizException;
import cn.aios.common.trace.TraceId;
import cn.aios.project.port.PmAiScopePort;
import cn.aios.resource.controller.KbController;
import cn.aios.resource.entity.AgentWorker;
import cn.aios.resource.entity.AiExpert;
import cn.aios.resource.entity.SysFile;
import cn.aios.resource.entity.TokenLedger;
import cn.aios.resource.entity.WorkerCapability;
import cn.aios.resource.model.ExpertSettings;
import cn.aios.resource.mapper.AgentWorkerMapper;
import cn.aios.resource.mapper.AiExpertMapper;
import cn.aios.resource.mapper.SysFileMapper;
import cn.aios.resource.service.ActivityLogService;
import cn.aios.resource.service.BillingService;
import cn.aios.resource.service.ExpertConfigService;
import cn.aios.resource.service.FormTemplateService;
import cn.aios.resource.service.KbFileParser;
import cn.aios.resource.service.ModelCredentialService;
import cn.aios.resource.service.WorkerCapabilityService;
import cn.aios.resource.support.WorkerProfile;
import cn.aios.resource.support.WorkerRole;
import cn.aios.security.AuthUser;
import cn.aios.security.AuthUserContext;
import cn.aios.security.ServiceTokenProvider;
import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.ParameterizedTypeReference;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.codec.ServerSentEvent;
import org.springframework.stereotype.Service;
import org.springframework.web.reactive.function.client.WebClient;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;
import reactor.core.Disposable;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.time.Duration;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.Locale;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Random;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Agent 运行：发起 run（落 user 消息 + agent_run），并把 Python 的 SSE 帧逐帧转发给前端。
 */
@Slf4j
@Service
@RequiredArgsConstructor
public class RunService {

    private static final DateTimeFormatter RUN_ID_TS = DateTimeFormatter.ofPattern("yyyyMMddHHmmss");
    private static final String EVENT_MESSAGE_DELTA = "message.delta";
    private static final String EVENT_MESSAGE_COMPLETED = "message.completed";
    private static final String EVENT_RUN_COMPLETED = "run.completed";
    private static final String EVENT_RUN_FAILED = "run.failed";
    private static final String EVENT_ERROR = "error";
    private static final String EVENT_PING = "ping";
    /** 联网检索评估事件（检索词/打分/判定理由）：只进服务端日志，**不转发前端**。 */
    private static final String EVENT_SEARCH_EVAL = "search.eval";
    /** Agent 在 ask_user 暂停时补发的澄清事件（SSE 末帧，之后本轮流正常结束）。 */
    private static final String EVENT_NEED_CLARIFICATION = "need_clarification";
    /**
     * Agent 在需要结构化表单输入时补发的帧（SSE 末帧，之后本轮流正常结束）。
     * 复用 need_clarification 的 WAITING_INPUT 暂停语义：流末由 completeRun 据 clarificationRef
     * 置 WAITING_INPUT，不终结、不落库、不计费，等 /resume 回填。
     * 与 need_clarification 的差异：agent 只下发 {form_code, reason, prefill}，
     * 表单字段（fields/title/submit_label/version）由 Java 从 DB 补全后一并下发给前端。
     */
    private static final String EVENT_NEED_FORM = "need_form";
    /**
     * Agent 在「即将执行不可逆/有外部影响的动作」时补发的确认帧（SSE 末帧，之后本轮流挂起）。
     * 与 need_clarification / need_form 一样复用 WAITING_INPUT 暂停语义：流末由 completeRun 据
     * clarificationRef 置 WAITING_INPUT，不终结、不落库、不计费，等 /resume 回填决策。
     * 差异：answer 是二值决策 {@code {"decision": true|false}}（见 resume 的 answer/decision 双键），
     * 且本帧**原样转发**、不做补全 —— 确认卡没有数据库侧的字段定义，文案全部由 agent 归一化产出。
     */
    private static final String EVENT_NEED_CONFIRM = "need_confirm";
    /**
     * 会话内跨数字人转交通知帧（SSE 前导帧）：在同一会话改绑数字人后、订阅 agent 之前下发，
     * 告知前端「这个会话现在由另一个数字人接待」，前端据此更新界面并把答案渲染出来。
     * 注意这是**通知帧**、不是暂停帧——流不被打断、不置 WAITING_INPUT、不要求用户重述。
     */
    private static final String EVENT_WORKER_HANDOFF = "worker.handoff";
    /** 越界建议帧：当前数字人干不了、建议转给某个数字人（**只是建议**，不改绑会话）。 */
    private static final String EVENT_SUGGEST_WORKER = "suggest.worker";
    private static final ParameterizedTypeReference<ServerSentEvent<String>> SSE_TYPE =
            new ParameterizedTypeReference<>() {
            };

    private final ChatConversationMapper conversationMapper;
    private final ChatMessageMapper messageMapper;
    private final AgentRunMapper agentRunMapper;
    /** 工具级审计（agent_run_step）：每条 tool_calls 落一行，见 {@link #persistToolSteps}。 */
    private final AgentRunStepMapper runStepMapper;
    private final WebClient agentWebClient;
    private final ServiceTokenProvider serviceTokenProvider;
    private final ObjectMapper objectMapper;
    private final ScheduledExecutorService sseHeartbeatExecutor;
    private final AgentProperties agentProperties;
    private final BillingService billingService;
    private final ActivityLogService activityLogService;
    private final ContentGuardService contentGuard;
    private final AgentWorkerMapper workerMapper;
    /** 专家配置解析：数字人专属运行参数（expert_settings）由此解析五层配置。 */
    private final ExpertConfigService expertConfigService;
    /** 专家（ai_expert）只读映射：按 worker_type / name 命中数字人对应的专家。 */
    private final AiExpertMapper expertMapper;
    /** 表单模板渲染：need_form 帧据此从 DB 补全表单字段（单一事实源）。 */
    private final FormTemplateService formTemplateService;
    /** 数字人能力：按其 worker_capability 收窄下发给模型的表单清单（见 narrowFormsByWorker）。 */
    private final WorkerCapabilityService workerCapabilityService;
    /** 项目域只读窄接口：项目会话下发该项目的生效上下文（跨模块单向依赖 chat → project）。 */
    private final PmAiScopePort pmAiScopePort;

    /**
     * docs/126 §1：按 runId 索引的 agent SSE 订阅。
     *
     * <p>原来 {@code proxyAgentRun()} 里的 {@code Disposable[]} 是方法内局部变量，
     * {@link #cancel(String)} 拿不到 —— 点「停止生成」只改了 DB 状态，agent 照跑，
     * think.delta 继续产生。提为实例字段后 cancel 才能真 dispose 并通知 agent。</p>
     */
    private final ConcurrentHashMap<String, Disposable> agentSubscriptions = new ConcurrentHashMap<>();
    /** cancel 与 dispose 的竞态窗口标记：命中即丢弃迟到的 agent 帧（见 forward）。 */
    private final java.util.Set<String> cancelledRuns = ConcurrentHashMap.newKeySet();

    /** 通用上传文件元数据（按 id 查存储名）。 */
    private final SysFileMapper fileMapper;

    /** 纯解析、零持久化（与知识库共用，但不进知识库）。 */
    private final KbFileParser kbFileParser;

    /** 模型账号与共享（2026-11-03，docs/71）：决定这一轮用谁的 Key、扣谁的额度。 */
    private final cn.aios.resource.service.ModelCredentialService modelCredentialService;

    /** 会话服务：转交时复用其 bindWorker 校验与改绑逻辑（同包，无循环依赖）。 */
    private final ConversationService conversationService;

    /**
     * 平台模型闸门（2026-12-05 用户要求）：管理端删掉 / 停用的模型，用户端**不能再调用**。
     *
     * <p>为什么必须有这道闸：删除后 {@code push()} 可能失败（agent 离线），agent 内存里
     * 仍留着那个 provider；而且 agent 侧遇到 unknown model_ref 会**静默回落默认模型**。
     * 两件事叠加的结果是「管理端已经删了，用户端还在用，甚至用的其实是另一个模型」。
     * 库是唯一事实源，这里按 {@code model_config} 判定，不在就不让发。</p>
     */
    private final org.springframework.jdbc.core.JdbcTemplate modelGateJdbc;

    /**
     * 机构额度准入（M5，full-audit-2026-12-07）：旧实现里 {@code QuotaService.assertConsumable()}
     * 全仓零调用 —— 机构被冻结/耗尽后用户照常提问，403 文案永远触发不到。
     * chat → org 是已有单向依赖（见 pom），这里把机构池正式接入新一轮对话的准入链。
     */
    private final cn.aios.org.service.QuotaService quotaService;

    /** 上传落盘根目录：与 FileController 同源（aios.upload.dir，默认 ./uploads），读取字节时复用同一路径规则。 */
    @Value("${aios.upload.dir:./uploads}")
    private String uploadDir;

    /** 传给 Agent 的最大历史轮数（FR-C2 多轮会话）。 */
    private static final int HISTORY_TURNS = 10;

    /** 单份多任务计划的子任务上限（与 agent 侧 MAX_SUBTASKS 对齐，Java 侧先拦一次，快速失败）。 */
    private static final int MAX_PLAN_TASKS = 50;

    /**
     * 发起一轮对话：额度准入（FR-B2）→ 输入内容审核（FR-H3）→ 落 user 消息 +
     * 创建 agent_run（RUNNING），返回 runId。
     */
    public String start(Long conversationId, String text, Map<String, Object> context,
                        List<Long> attachments, String modelRef, Boolean kbOn,
                        String expertKey, String expert, List<String> disabledConnectorCodes) {
        return start(conversationId, text, context, attachments, modelRef, kbOn,
                expertKey, expert, disabledConnectorCodes, null, null);
    }

    /**
     * 发起一轮对话（带模型账号，2026-11-03，docs/71）。
     *
     * <p>与 {@link #start} 九参版的唯一差异是多一个 {@code credentialId}：
     * 「用谁的 Key」解析结果连同归属（谁付钱）一起写进 context 快照，
     * 于是<b>同一会话后续每一轮、以及 HITL 续跑，都用同一个账号、记在同一人名下</b>
     * —— 否则首帧用 A 的 Key、续跑换成平台 Key，账本上会挂出两个人。</p>
     */
    public String start(Long conversationId, String text, Map<String, Object> context,
                        List<Long> attachments, String modelRef, Boolean kbOn,
                        String expertKey, String expert, List<String> disabledConnectorCodes,
                        Long credentialId) {
        return start(conversationId, text, context, attachments, modelRef, kbOn,
                expertKey, expert, disabledConnectorCodes, credentialId, null);
    }

    /**
     * 发起一轮对话（带模型账号 + 对话级「思考」开关，2026-12-08）。
     *
     * <p>{@code thinking} 三态：true 深度思考 / false 快速响应 / null 未指定（旧前端）。
     * null 必须原样下发为 null —— agent 侧据此保持改造前行为，不得补默认值。</p>
     */
    public String start(Long conversationId, String text, Map<String, Object> context,
                        List<Long> attachments, String modelRef, Boolean kbOn,
                        String expertKey, String expert, List<String> disabledConnectorCodes,
                        Long credentialId, Boolean thinking) {
        AuthUser user = AuthUserContext.require();
        if (text == null || text.isBlank()) {
            throw BizException.badRequest("text 不能为空");
        }
        // ① 解析本轮用哪个模型账号（docs/71 §6）。必须在额度准入**之前** ——
        //    准入查的是「计费主体」的额度，用别人账号的人自己不扣额度，
        //    先查本人会把「邀请者还有额度、被邀请人自己用完了」误判成没额度。
        ModelCredentialService.Resolved resolved = resolveCredential(user, credentialId, modelRef);

        // ② FR-B2 额度准入：按计费主体查（个人账号 → 持有人；公司账号 → 公司池）
        BillingService.QuotaView quota = billingService.current(
                user.getTenantId() == null ? 0L : user.getTenantId(),
                resolved == null ? user.getUserId() : resolved.chargeUserId());
        if (quota.exhausted()) {
            // 额度用完走 QUOTA_EXCEEDED（分类 RATE_LIMIT）：回 PERMISSION_DENIED 会让用户
            // 以为「自己没权限」，而实际要做的是充值/等发放/找管理员扩容。
            //
            // ★ 2026-11-27（「AI 问答检索报错」的真因，见 docs/96）：
            //   原文案是「今日免费额度已用完，请购买词元套餐或明日再试」。但额度口径只有
            //   `quota_tokens + free_tokens - used_tokens` 一处（BillingService#current），
            //   **不存在任何按日 / 按月重置**，「明日再试」等于让用户去撞同一堵墙 ——
            //   而界面上这句话长得像「功能出错」，于是被当成「检索报错」反复重试。
            //   现在把两侧数字写进文案：用户一眼能分清「额度用尽」与「功能坏了」，
            //   也不会被告知一个不存在的重试时机。
            long cap = quota.quota() + quota.free();
            String detail = String.format("额度 %d、已用 %d", cap, quota.used());
            throw BizException.quotaExceeded(resolved != null && resolved.companyCharged()
                    ? "公司词元额度已用完（" + detail + "），请联系管理员分配额度"
                    : "可用词元额度已用完（" + detail + "），请购买词元套餐或联系管理员扩容");
        }
        // M5（full-audit-2026-12-07）：机构池准入。个人/公司池有额度但所属机构被冻结或耗尽时，
        // 必须同样拦住并给出可操作的扩容提示；无机构归属的用户沿用原有个人/公司池口径。
        if (user.getInstitutionId() != null && user.getInstitutionId() > 0) {
            quotaService.assertConsumable(
                    user.getTenantId() == null ? 0L : user.getTenantId(), user.getInstitutionId());
        }
        // FR-H3 输入侧内容审核：命中即中止
        String inputHit = contentGuard.findHit(text);
        if (inputHit != null) {
            throw BizException.forbidden(contentGuard.inputBlockMessage(inputHit));
        }
        ChatConversation conversation = conversationMapper.selectById(conversationId);
        if (conversation == null) {
            throw BizException.notFound("会话不存在");
        }
        if (!Objects.equals(conversation.getUserId(), user.getUserId())) {
            throw BizException.forbidden("无权访问该会话");
        }
        // FR-C4 模型切换：run 级 modelRef 写回会话，subscribe 时透传给 Agent
        // ★ 2026-12-09：先留一份**原始**入参。normalizeModelRef 会把 "default"/"auto" 归一成 null，
        //   归一之后就分不清「用户明确要用默认」与「用户压根没传」——而这两者行为必须不同：
        //   前者要清掉会话绑定，后者要保持现状（沿用会话里已选的模型）。
        String rawModelRef = modelRef;
        modelRef = normalizeModelRef(modelRef);
        // 显式传「默认/auto」⇒ 清除会话级模型绑定，让后续 subscribe 真的走平台默认。
        // 为什么必须清（2026-12-09 真机复现）：用户开着「思考」时前端会自动绑一个推理模型，
        // 该模型余额耗尽后每轮 402；用户**关掉思考**、前端也不再点名模型，本以为会回到默认，
        // 结果 subscribe 仍按会话残留的 ref 下发 ⇒ 关掉思考照样失败，用户没有任何自救路径。
        // 只有前端显式说「我要默认」时才清 —— 用户自己选过的模型不能被一次空值悄悄抹掉。
        boolean wantClearModel = rawModelRef != null && !rawModelRef.trim().isEmpty()
                && normalizeModelRef(rawModelRef) == null;
        // 平台模型闸门（2026-12-05）：本轮显式选的、以及**会话里残留的**模型都必须仍在库且启用。
        // 会话残留这条容易被漏掉 —— 用户不重选模型时，subscribe 会把旧 model_ref 原样下发，
        // 管理端删掉那个模型后，用户端依然「能用」（其实是 agent 静默回落了默认模型）。
        // 用个人模型账号（credentialId>0）时 agent 按账号的 base_url/model 跑，不受平台 ref 影响，不拦。
        // ★ wantClearModel 时**不校验会话残留**：本轮马上就要把它清掉，此时还去拦它，
        //   等于「模型被停用 ⇒ 连清除绑定都不允许」—— 用户会被永久卡死在这个会话里。
        boolean platformChannel = credentialId == null || credentialId <= 0;
        if (platformChannel) {
            requirePlatformModelUsable(modelRef);
            if (!wantClearModel) {
                requirePlatformModelUsable(conversation.getModelRef());
            }
        }
        if (modelRef != null && !modelRef.equals(conversation.getModelRef())) {
            conversationMapper.update(null,
                    new com.baomidou.mybatisplus.core.conditions.update.LambdaUpdateWrapper<ChatConversation>()
                            .eq(ChatConversation::getId, conversationId)
                            .set(ChatConversation::getModelRef, modelRef));
        } else if (wantClearModel && conversation.getModelRef() != null) {
            conversationMapper.update(null,
                    new com.baomidou.mybatisplus.core.conditions.update.LambdaUpdateWrapper<ChatConversation>()
                            .eq(ChatConversation::getId, conversationId)
                            .set(ChatConversation::getModelRef, null));
            conversation.setModelRef(null);   // 本地对象同步，后面的 subscribe 分支直接读它
            log.info("会话 {} 清除模型绑定（本轮显式请求默认模型）", conversationId);
        }

        // V88 会话级专家落库：把用户本轮选的「专家 AI」解析为库里真实存在的 expert_key 写回会话，
        // 使每一轮（subscribe 重新取 conversation）都能按 chat_conversation.expert_key 下发专家人设。
        // 只认库里真实存在的专家（查不到就当没传，绝不把乱码写进库）；写库失败不得打断对话主链。
        try {
            long tid = user.getTenantId() == null ? 0L : user.getTenantId();
            String targetKey = resolveExpertKeyFromRequest(expertKey, expert, tid);
            if (targetKey != null && !targetKey.equals(conversation.getExpertKey())) {
                conversationMapper.update(null,
                        new com.baomidou.mybatisplus.core.conditions.update.LambdaUpdateWrapper<ChatConversation>()
                                .eq(ChatConversation::getId, conversationId)
                                .set(ChatConversation::getExpertKey, targetKey));
                conversation.setExpertKey(targetKey); // 本地对象同步，后续分支可直接读
                log.info("会话 {} 绑定专家 {}", conversationId, targetKey);
            }
        } catch (Exception e) {
            // 专家解析/写库异常绝不能打断对话主链
            log.warn("会话级专家落库失败（不影响本轮对话）：{}", e.getMessage());
        }

        String runId = newRunId();
        long seq = nextSeq(conversationId);

        ChatMessage userMessage = new ChatMessage();
        userMessage.setTenantId(user.getTenantId() == null ? 0L : user.getTenantId());
        userMessage.setConversationId(conversationId);
        userMessage.setRunId(runId);
        userMessage.setRole(ChatMessage.ROLE_USER);
        userMessage.setContent(text);
        userMessage.setContentType("text");
        // 对话级知识库开关 kb_on：顶层优先于 context.kb_on（历史写法）；
        // 解析结果保持 null 原样（不补默认值，Agent 侧缺省当「开」）。
        // 合并进 context 快照，使后续独立的 subscribe 请求能回读该值。
        if (kbOn == null && context != null) {
            Object raw = context.get("kb_on");
            if (raw instanceof Boolean b) {
                kbOn = b;
            }
        }
        if (kbOn != null) {
            if (context == null) {
                context = new java.util.LinkedHashMap<>();
            }
            context.put("kb_on", kbOn);
        }

        // 对话级「思考」开关 thinking（2026-12-08）：与 kb_on 完全同构 ——
        // 顶层优先、回落 context 快照，解析结果**保持 null 原样**（不补默认值）。
        // ★ 不能把 null 补成 false：旧 H5 没有这个开关，补默认会把所有老用户
        //   降级成「快速响应」（短答案、无思考），那是静默的行为变更。
        if (thinking == null && context != null) {
            Object raw = context.get("thinking");
            if (raw instanceof Boolean b) {
                thinking = b;
            }
        }
        if (thinking != null) {
            if (context == null) {
                context = new java.util.LinkedHashMap<>();
            }
            context.put("thinking", thinking);
        }

        // 模型账号快照（2026-11-03，docs/71）：与 kb_on 同构 —— 合并进 context 快照，
        // 使同一会话后续每一轮、以及 HITL 续跑都能回读**同一个账号**。
        //
        //   · credential_id：本轮用的账号（空 = 走平台默认通道）；
        //   · charge_ctx：记账归属（bearer / charge / ownerType / provider / model）。
        //
        // 为什么必须进快照而不是每轮重新解析：用户在会话中途切换账号，
        // 只应影响之后的轮次；已发生的轮次要按当时的账号归属记账，否则账单会漂。
        if (resolved != null) {
            if (context == null) {
                context = new java.util.LinkedHashMap<>();
            }
            context.put("credential_id", resolved.credentialId());
            Map<String, Object> charge = new java.util.LinkedHashMap<>();
            charge.put("credentialId", resolved.credentialId());
            charge.put("bearerUserId", user.getUserId());
            charge.put("chargeUserId", resolved.chargeUserId());
            charge.put("ownerType", resolved.ownerType());
            charge.put("providerKey", resolved.providerKey());
            charge.put("model", resolved.model());
            context.put("charge_ctx", charge);
        } else if (normalizeModelRef(modelRef) != null) {
            // 用户端顶部选了「平台模型」（2026-11-04）：这一轮走平台通道，没有账号。
            // 仍要写一份归属快照，否则账本里这一轮会是「未标注」，按模型统计就断了。
            if (context == null) {
                context = new java.util.LinkedHashMap<>();
            }
            Map<String, Object> charge = new java.util.LinkedHashMap<>();
            charge.put("bearerUserId", user.getUserId());
            charge.put("chargeUserId", user.getUserId());
            charge.put("ownerType", "PLATFORM");
            charge.put("providerKey", modelRef.trim());
            context.put("charge_ctx", charge);
        }

        // 对话级连接器开关 disabled_connectors：本次对话**不调用**哪些连接器（code 列表）。
        // 与 kb_on 同构 —— 顶层优先于 context 里的历史写法，合并进 context 快照：
        //   · 快照落库 ⇒ 后续独立的 subscribe 请求能回读该值（会话级持久）；
        //   · **不改任何持久状态**：连接器的授权凭据 / trusted / manifest 可见性都不动
        //     ⇒ 用户把开关关掉再打开，不需要重新扫码。
        // 缺省（null / 空表）⇒ 不下发该字段，Agent 侧工具清单与改动前逐字节一致。
        List<String> disabledConnectors = null;
        if (disabledConnectorCodes != null && !disabledConnectorCodes.isEmpty()) {
            disabledConnectors = disabledConnectorCodes.stream()
                    .filter(c -> c != null && !c.isBlank())
                    .map(String::trim)
                    .distinct()
                    .toList();
            if (!disabledConnectors.isEmpty()) {
                if (context == null) {
                    context = new java.util.LinkedHashMap<>();
                }
                context.put("disabled_connectors", disabledConnectors);
            } else {
                disabledConnectors = null;
            }
        } else if (context != null) {
            Object raw = context.get("disabled_connectors");
            if (raw instanceof List<?> list && !list.isEmpty()) {
                List<String> parsed = list.stream()
                        .filter(java.util.Objects::nonNull)
                        .map(String::valueOf)
                        .map(String::trim)
                        .filter(s -> !s.isEmpty())
                        .distinct()
                        .toList();
                disabledConnectors = parsed.isEmpty() ? null : parsed;
            }
        }

        userMessage.setContextSnapshot(context);
        userMessage.setStatus(ChatMessage.STATUS_OK);
        userMessage.setSeq(seq);
        userMessage.setCreatedAt(LocalDateTime.now());
        userMessage.setCreatedBy(user.getUserId());
        // 对话内上传文档（不进知识库）：解析为参考快照，与本轮 user 消息同一次 insert 落库。
        userMessage.setAttachments(toObjectList(resolveAttachments(attachments, user)));
        messageMapper.insert(userMessage);

        AgentRun run = new AgentRun();
        run.setTenantId(user.getTenantId() == null ? 0L : user.getTenantId());
        run.setRunId(runId);
        run.setConversationId(conversationId);
        run.setUserId(user.getUserId());
        run.setStatus(AgentRun.STATUS_RUNNING);
        run.setCurrentStep(0);
        run.setTokensIn(0);
        run.setTokensOut(0);
        run.setStartedAt(LocalDateTime.now());
        run.setCreatedAt(LocalDateTime.now());
        run.setCreatedBy(user.getUserId());
        agentRunMapper.insert(run);

        // 首轮自动标题（V108）：用户端「最近」列表要显示的是「用户的问题总结」，
        // 而不是创建方传进来的技术名（grade-sheet-probe / enum-probe）或「新会话」。
        // 只在第一轮做（msg_count 还是 0），且尊重用户手动改过的标题（title_source=MANUAL）。
        String autoTitle = null;
        if (!ChatConversation.TITLE_MANUAL.equals(conversation.getTitleSource())
                && (conversation.getMsgCount() == null || conversation.getMsgCount() == 0L)) {
            autoTitle = summarizeQuestion(text);
        }

        var convUpdate = new com.baomidou.mybatisplus.core.conditions.update.LambdaUpdateWrapper<ChatConversation>()
                .eq(ChatConversation::getId, conversationId)
                .setSql("msg_count = COALESCE(msg_count, 0) + 1")
                .set(ChatConversation::getLastMsgAt, LocalDateTime.now());
        if (autoTitle != null) {
            convUpdate.set(ChatConversation::getTitle, autoTitle)
                    .set(ChatConversation::getTitleSource, ChatConversation.TITLE_AUTO);
        }
        conversationMapper.update(null, convUpdate);

        activityLogService.record(run.getTenantId(), user.getUserId(),
                "发起会话（" + displayTitle(conversation) + "）", "ok", "成功");

        return runId;
    }

    /**
     * 订阅 run 事件流：WebClient 调 Python，逐帧转发；流结束落 assistant 消息并置 SUCCEEDED。
     * authorization 为发起方用户 token，透传给 agent 供工具回调（工具权限 = 用户权限）。
     */
    public SseEmitter subscribe(String runId, String lastEventId, String authorization) {
        AuthUser user = AuthUserContext.require();
        AgentRun run = findRun(runId);
        if (!Objects.equals(run.getUserId(), user.getUserId())) {
            throw BizException.forbidden("无权访问该运行");
        }
        // 挂起态（HITL 等待澄清）：**绝不**再打 /internal/v1/runs —— 同一 thread_id 会覆盖
        // agent 侧断点，使已完成的工具调用面临重跑风险（HITL 验收判据 Q3）。
        // 澄清只能由 /api/v1/runs/{runId}/resume 回填，重复订阅必须被拦截。
        if (AgentRun.STATUS_WAITING_INPUT.equals(run.getStatus())) {
            return waitingInputNotice(run, lastEventId);
        }
        // 幂等恢复：run 已终结时直接回放缓存帧，不再次触发 Agent 推理，
        // 避免刷新/重进会话后重复回答、重复落库与重复计费
        if (AgentRun.STATUS_SUCCEEDED.equals(run.getStatus())
                || AgentRun.STATUS_FAILED.equals(run.getStatus())
                || AgentRun.STATUS_CANCELLED.equals(run.getStatus())) {
            return replay(run, lastEventId);
        }
        ChatMessage userMessage = messageMapper.selectOne(new LambdaQueryWrapper<ChatMessage>()
                .eq(ChatMessage::getRunId, runId)
                .eq(ChatMessage::getRole, ChatMessage.ROLE_USER)
                .orderByAsc(ChatMessage::getId)
                .last("limit 1"));
        String text = userMessage == null ? "" : userMessage.getContent();
        Map<String, Object> context = userMessage == null ? null : userMessage.getContextSnapshot();

        AgentRunRequest request = buildRequest(run, user, text, context);
        // 会话在下面就绪前先取出来：表单清单必须按「本会话绑定的数字人」收窄（见下）。
        ChatConversation conversation = conversationMapper.selectById(run.getConversationId());
        // === 会话内跨数字人自动转交（handoff，唯一判定点 matchHandoff）===
        // 命中则把同一会话改绑到目标数字人，复用已落库的这条 user 消息继续跑
        // （不重复落 user 消息、不让用户重述）；并通过 SSE 前导帧通知前端。
        // 关键：绝不换会话——loadHistory 按 conversation 查、不过滤 worker，换会话会丢历史。
        HandoffDecision handoff = resolveHandoff(text, conversation);
        Map<String, Object> handoffPayload = null;
        if (handoff != null) {
            conversationService.rebindWorker(conversation, handoff.toWorkerId());
            conversation.setWorkerId(handoff.toWorkerId()); // 本地对象同步：后续 buildScope/收窄表单都用新 worker
            String fromWorkerName = null;
            AgentWorker fromWorker = workerMapper.selectById(handoff.fromWorkerId());
            if (fromWorker != null) {
                fromWorkerName = fromWorker.getName();
            }
            handoffPayload = new LinkedHashMap<>();
            handoffPayload.put("from_worker_id", handoff.fromWorkerId());
            handoffPayload.put("from_worker_name", fromWorkerName);
            handoffPayload.put("to_worker_id", handoff.toWorkerId());
            handoffPayload.put("to_worker_name", handoff.toWorkerName());
            handoffPayload.put("task_name", handoff.taskName());
            handoffPayload.put("question", handoff.question());
            log.info("会话内转交：会话 {} 由数字人 {} 转交给 {}（任务「{}」）",
                    conversation.getId(), handoff.fromWorkerId(), handoff.toWorkerId(), handoff.taskName());
        }
        // 下发可用表单清单（agent 据此选 form_code，避免编造）。清单为空则不注入，
        // 保持与改动前逐字节一致，便于负向对照。
        // ★ 2026-10-18 修：原实现只按**租户**过滤（本租户 43 张全给），完全无视
        //   `worker_capability`（每个数字人恰好绑 1 张表）。后果实测：
        //   用车助手数字人问「我要报销打车费」→ 弹出 expense_form（费用报销，别人的表）；
        //   会议助手数字人问「我要申请出差」→ 弹出 travel_form。43/43 个数字人都有这个问题。
        //   现已按能力收窄：数字人绑几张就发几张；未配置能力的（GENERAL 等历史数字人）保持租户全量。
        // V88 专家会话（未绑数字人 + 选了专家）整段跳过：业务表单是数字员工的能力，专家 AI 是顾问，
        // 下发会让模型把咨询当成办理（实测法律专家弹「合同起草」表、正文为空）；
        // 普通会话（未绑数字人且未选专家）保持既有能力不受影响。唯一判定点 isExpertConversation。
        if (!isExpertConversation(conversation)) {
            try {
                List<Map<String, Object>> forms =
                        narrowFormsByWorker(formTemplateService.listAvailable(user.getTenantId()), conversation);
                if (forms != null && !forms.isEmpty()) {
                    request.setAvailableForms(forms);
                }
            } catch (Exception e) {
                // 表单表缺失/查询异常绝不能打断对话主链
                log.warn("下发可用表单清单失败（不影响本轮对话）：{}", e.getMessage());
            }
        }
        // ★ 确定性开表提示：该数字人**只绑一张表** + 用户原话点名了这项任务 ⇒ 下发 form_hint。
        //   为什么不在流末由后端补发 need_form 帧：那样图里没有 interrupt()、没有 checkpoint，
        //   用户提交表单后 `/resume` 无从恢复（实测续跑零帧、模型不再确认，表单数据无处可去）。
        //   故判定留在后端一处（shouldOpenSingleForm），执行交给 agent 走真实 interrupt()。
        // V88 专家会话整段跳过（与上面同一唯一判定点 isExpertConversation）：确定性开表同样是数字员工的能力，
        // 专家会话不应触发；普通会话（未绑数字人且未选专家）保持既有能力不受影响。
        if (!isExpertConversation(conversation)) {
            try {
                WorkerCapability onlyCap = uniqueCapability(conversation == null ? null : conversation.getWorkerId());
                if (onlyCap != null && onlyCap.getFormCode() != null && !onlyCap.getFormCode().isBlank()
                        && shouldOpenSingleForm(text, onlyCap.getTaskName(), onlyCap.getTaskCode())) {
                    Map<String, Object> hint = new LinkedHashMap<>();
                    hint.put("form_code", onlyCap.getFormCode());
                    if (onlyCap.getTaskName() != null && !onlyCap.getTaskName().isBlank()) {
                        hint.put("reason", onlyCap.getTaskName());
                    }
                    request.setFormHint(hint);
                    log.info("数字人 {} 命中确定性开表：{}（用户原话点名任务「{}」）",
                            onlyCap.getWorkerId(), onlyCap.getFormCode(), onlyCap.getTaskName());
                }
            } catch (Exception e) {
                // 能力表读取异常不得打断主链
                log.warn("确定性开表判定失败（不影响本轮对话）：{}", e.getMessage());
            }
        }
        request.setUserToken(stripBearer(authorization));
        request.setHistory(loadHistory(run.getConversationId(), userMessage));
        // 本轮上传文档：把已落库的参考正文结构化下发 Agent（不进 content，结构体现在 attachment_docs）。
        List<Map<String, Object>> attachmentDocs = toMapList(userMessage == null ? null : userMessage.getAttachments());
        if (attachmentDocs != null && !attachmentDocs.isEmpty()) {
            request.setAttachmentDocs(attachmentDocs);
        }
        // 会话级模型路由：Agent 按 model_ref 选择 provider（默认走 MODEL_DEFAULT）。
        // 历史会话里存过字符串 "default"，归一成 null 再下发 —— 否则 agent 会打
        // 「unknown model_ref 'default', fallback to …」的告警，排查时容易误判成配置错了。
        if (conversation != null) {
            String ref = normalizeModelRef(conversation.getModelRef());
            if (ref != null) {
                request.setModelRef(ref);
            }
        }
        // 模型账号（docs/71）：把「用谁的 Key」连同归属一起下发 Agent。
        // 明文 Key 只在这一条链路上出现（Java 解密 → 内存下发 → agent 用完即弃）。
        applyModelCredential(request, run, user, context);
        // V21 会话绑定数字员工：下发职责范围，Agent 侧据此限定回答边界（越界拒答）
        // V79 项目会话：scope 里并入该项目的生效上下文（项目隔离的「下行」一半；
        //              准入的「上行」硬校验已在 ConversationService.bindWorker 完成）
        if (conversation != null && conversation.getWorkerId() != null) {
            request.setScope(buildScope(conversation.getWorkerId(),
                    conversation.getProjectId(), conversation.getTenantId()));
            // 数字人专属运行参数：从 ai_expert 解析后下发 expert_settings（顶层字段，agent 侧直接读）。
            // 取不到（当前 agent_worker 与 ai_expert 无外键）则「不注入」，保持 agent 默认值。
            Map<String, Object> expertSettings = resolveExpertSettings(conversation.getWorkerId(), user);
            if (expertSettings != null) {
                request.setExpertSettings(expertSettings);
            }
        }
        // V88 专家会话（不绑数字员工）：按 chat_conversation.expert_key 解析专家画像 + 五层配置，
        // 把 systemPrompt 下发到 agent —— 这是「专家真的会干这行」的唯一来源。
        // 与上面 worker 分支是 else-if 语义（worker 优先）：绑定数字员工的会话走职责边界，
        // 不绑数字员工的会话才走专家人设，二者互斥，绝不互相覆盖。
        else if (conversation != null && conversation.getExpertKey() != null
                && !conversation.getExpertKey().isBlank()) {
            Map<String, Object> expert = buildExpertProfile(conversation, user);
            if (expert != null) {
                request.setExpert(expert);
                Map<String, Object> settings = resolveExpertConfig(conversation.getExpertKey(), user);
                if (settings != null) {
                    request.setExpertSettings(settings);
                }
            }
        }
        // 项目维度与「是否绑定数字员工」解耦：未绑数字人的项目会话同样要告诉 agent 当前项目，
        // 否则 agent 会反问「上传到哪个系统或平台」（实测缺陷）。项目名以库为准，不由前端传入。
        if (conversation != null && conversation.getProjectId() != null && conversation.getProjectId() > 0L) {
            Map<String, Object> brief = pmAiScopePort.projectBrief(conversation.getTenantId(), conversation.getProjectId());
            if (brief != null) {
                request.setProject(brief);
            }
        }
        Long originWorkerId = conversation != null ? conversation.getWorkerId() : null;
        String originWorkerName = null;
        if (originWorkerId != null) {
            AgentWorker originWorker = workerMapper.selectById(originWorkerId);
            originWorkerName = originWorker != null ? originWorker.getName() : null;
        }
        if (handoffPayload != null) {
            request.setHandoff(handoffPayload);
        }
        return proxyAgentRun("/internal/v1/runs", request, run, lastEventId, originWorkerId, originWorkerName,
                handoffPayload);
    }

    /**
     * 代理一次 agent SSE 流：创建 emitter、起心跳、逐帧转发，流末按既定口径收口
     * （落 assistant 消息 / 计 usage / 记 citations / 故障原因）。
     *
     * subscribe（首发）与 resume（HITL 续跑）共用本方法，确保「续跑后回答的落库口径」
     * 与「首发」逐字一致——否则 resume 后的回答会不一致。唯一差异是「发起哪条 agent 端点」：
     *   · 首发：uri = {@code /internal/v1/runs}，body = 完整 {@link AgentRunRequest}；
     *   · 续跑：uri = {@code /internal/v1/runs/{runId}/resume}，body = {@code {answer}}。
     *
     * clarificationRef 用于识别 ask_user 暂停帧：流末若收到 need_clarification，则本轮
     * 不终结（挂起等待 /resume），天然覆盖多轮澄清。
     */
    private SseEmitter proxyAgentRun(String uri, Object requestBody, AgentRun run, String lastEventId,
                                     Long originWorkerId, String originWorkerName,
                                     Map<String, Object> handoffPayload) {
        SseEmitter emitter = new SseEmitter(0L);
        // 会话内转交前导帧：在订阅 agent 之前下发，告知前端「同一会话改绑了数字人」（这是通知帧、
        // 不是暂停帧——流不被打断）。resume 调用时 handoffPayload 为 null，不发送。
        if (handoffPayload != null && !handoffPayload.isEmpty()) {
            try {
                safeSend(emitter, EVENT_WORKER_HANDOFF, lastEventId,
                        objectMapper.writeValueAsString(handoffPayload));
            } catch (Exception e) {
                log.warn("send worker handoff prelude failed: {}", e.getMessage());
            }
        }
        StringBuilder assistant = new StringBuilder();
        AtomicReference<Usage> usageRef = new AtomicReference<>(Usage.ZERO);
        AtomicReference<StartedInfo> startedRef = new AtomicReference<>(null);
        AtomicReference<String> lastId = new AtomicReference<>(lastEventId);
        AtomicReference<List<Object>> citationsRef = new AtomicReference<>(List.of());
        AtomicReference<List<Object>> toolCallsRef = new AtomicReference<>(List.of());
        AtomicReference<String> failureRef = new AtomicReference<>(null);
        AtomicReference<String> clarificationRef = new AtomicReference<>(null);
        long heartbeatSeconds = Math.max(1, agentProperties.getHeartbeatSeconds());

        ScheduledFuture<?> heartbeat = sseHeartbeatExecutor.scheduleAtFixedRate(
                () -> safeSend(emitter, EVENT_PING, lastId.get(), "{}"),
                heartbeatSeconds, heartbeatSeconds, TimeUnit.SECONDS);
        Disposable[] subscription = new Disposable[1];
        Runnable cleanup = () -> {
            heartbeat.cancel(true);
            if (subscription[0] != null) {
                subscription[0].dispose();
            }
            // docs/126 §1：流结束后从注册表摘除，避免取消一个已结束的 run。
            agentSubscriptions.remove(run.getRunId(), subscription[0]);
            cancelledRuns.remove(run.getRunId());
            // 客户端中途断开（刷新 / 关页 / 切网）时，agent 流不会走到 completeRun，
            // run 会永远停在 RUNNING —— 历史里这条会话就只剩用户提问，看着像「消息丢了」
            // （2026-11-27 现场：85 条 RUNNING，最早到 11-07）。
            // 这里做终态兜底：仍 RUNNING 才改，已收口的 run 由 completeRun/markFailed 决定。
            markInterruptedIfRunning(run);
        };
        emitter.onCompletion(cleanup);
        emitter.onTimeout(cleanup);
        emitter.onError(thrown -> cleanup.run());
        try {
            subscription[0] = agentWebClient.post()
                    .uri(uri)
                    .accept(MediaType.TEXT_EVENT_STREAM)
                    .contentType(MediaType.APPLICATION_JSON)
                    .header(HttpHeaders.AUTHORIZATION,
                            "Bearer " + serviceTokenProvider.generate(ServiceTokenProvider.SVC_SERVER))
                    .bodyValue(requestBody)
                    .retrieve()
                    .bodyToFlux(SSE_TYPE)
                    .subscribe(
                            event -> forward(emitter, event, run.getRunId(), assistant, lastId, usageRef, startedRef,
                                    citationsRef, toolCallsRef, failureRef, clarificationRef,
                                    run.getTenantId(), originWorkerId, originWorkerName),
                            error -> {
                                // 带异常类名：生产排障要区分 TimeoutException（agent 长轮次无帧）
                                // / ConnectionResetException（agent 重启） / WebClientResponseException
                                // （非 2xx）——三者都映射成 AGENT_STREAM_ERROR，但修法完全不同。
                                log.warn("agent run {} failed (type={}): {}", run.getRunId(),
                                        error.getClass().getSimpleName(), error.getMessage());
                                markFailed(run, error.getMessage());
                                safeSend(emitter, EVENT_ERROR, lastId.get(), errorJson(error));
                                cleanup.run();
                                emitter.completeWithError(error);
                            },
                            () -> {
                                try {
                                    // docs/126 §1：正常收口也摘除订阅，避免注册表泄漏。
                                    agentSubscriptions.remove(run.getRunId());
                                    completeRun(run, emitter, lastId, assistant, usageRef, startedRef,
                                            citationsRef, toolCallsRef, failureRef, clarificationRef,
                                            originWorkerId);
                                } catch (Exception e) {
                                    log.error("finish run {} failed", run.getRunId(), e);
                                }
                                cleanup.run();
                                emitter.complete();
                            });
        } catch (Exception e) {
            log.error("subscribe agent run {} failed", run.getRunId(), e);
            markFailed(run, e.getMessage());
            safeSend(emitter, EVENT_ERROR, lastId.get(), errorJson(e));
            cleanup.run();
            emitter.completeWithError(e);
        }
        return emitter;
    }

    /**
     * 挂起态重复订阅的拦截提示：报告型（恒不抛），发一条 error 帧说明后用
     * code=WAITING_INPUT 收口。绝不再打 /internal/v1/runs，避免覆盖 agent 侧断点导致
     * 已完成工具调用被重跑（HITL 验收判据 Q3）。
     */
    private SseEmitter waitingInputNotice(AgentRun run, String lastEventId) {
        SseEmitter emitter = new SseEmitter(0L);
        String json;
        try {
            json = objectMapper.writeValueAsString(Map.of(
                    "code", "WAITING_INPUT",
                    "message", "该运行正在等待你的选择（澄清），请回填澄清卡；重复订阅不会重跑本轮。",
                    "retryable", false));
        } catch (Exception e) {
            json = "{\"code\":\"WAITING_INPUT\",\"message\":\"该运行正在等待你的选择（澄清），请回填澄清卡；重复订阅不会重跑本轮。\",\"retryable\":false}";
        }
        safeSend(emitter, EVENT_ERROR, lastEventId, json);
        emitter.complete();
        return emitter;
    }

    /**
     * HITL 澄清回填：把澄清卡选择送回 agent，从断点续跑（SSE 事件流）。
     * 续跑用的是**已存在**的 run（不新建、不落 user 消息），因此 completeRun/finish 会在
     * 同一 conversation 上追加 assistant 消息——这是期望行为。
     *
     * 续跑流若**又**收到 need_clarification（多轮澄清），clarificationRef 机制会再次置
     * WAITING_INPUT，天然覆盖。
     */
    public SseEmitter resume(String runId, Map<String, Object> body, String lastEventId, String authorization) {
        AuthUser user = AuthUserContext.require();
        AgentRun run = findRun(runId);
        if (!Objects.equals(run.getUserId(), user.getUserId())) {
            throw BizException.forbidden("无权访问该运行");
        }
        if (!AgentRun.STATUS_WAITING_INPUT.equals(run.getStatus())) {
            throw BizException.badRequest("该运行当前不是等待澄清状态（" + run.getStatus() + "）");
        }
        // answer 可以为 null（用户放弃澄清），由 agent 侧自行处理；不要在这里拦。
        Object answer = body == null ? null
                : (body.containsKey("answer") ? body.get("answer") : body.get("decision"));
        Map<String, Object> resumeBody = new java.util.LinkedHashMap<>();
        resumeBody.put("answer", answer);
        ChatConversation resumeConv = conversationMapper.selectById(run.getConversationId());
        Long originWorkerId = resumeConv != null ? resumeConv.getWorkerId() : null;
        String originWorkerName = null;
        if (originWorkerId != null) {
            AgentWorker originWorker = workerMapper.selectById(originWorkerId);
            originWorkerName = originWorker != null ? originWorker.getName() : null;
        }
        return proxyAgentRun("/internal/v1/runs/" + run.getRunId() + "/resume", resumeBody, run,
                lastEventId, originWorkerId, originWorkerName, null);
    }

    /**
     * 多任务协同：把一份显式计划（子任务 + 依赖）交给 Agent 编排器执行，逐帧转发事件流。
     *
     * 与 {@link #subscribe} 的区别：subscribe 是一次「对话 run」（模型逐步决定调什么工具，
     * 落 agent_run / 计费 / 内容审核）；本方法是**计划执行**——步骤与依赖由调用方给定，
     * 不进会话、不消耗词元（没有模型推理），因此不落 agent_run、不做额度准入。
     *
     * 身份与权限：透传发起方用户 token，Agent 侧以该用户身份调业务工具网关，
     * 工具权限 = 用户权限（Agent 侧不做二次授权）。
     */
    public SseEmitter runTasks(Map<String, Object> body, String authorization) {
        AuthUser user = AuthUserContext.require();
        @SuppressWarnings("unchecked")
        List<Map<String, Object>> tasks = body == null ? null : (List<Map<String, Object>>) body.get("tasks");
        if (tasks == null || tasks.isEmpty()) {
            throw BizException.badRequest("tasks 不能为空");
        }
        if (tasks.size() > MAX_PLAN_TASKS) {
            throw BizException.badRequest("子任务过多：" + tasks.size() + " > " + MAX_PLAN_TASKS);
        }

        // run_id 由调用方给定则沿用：SSE 断线重连时浏览器会用同一份 body 重发，
        // Agent 侧据此命中回放缓存，避免把整份计划（可能有副作用）再执行一遍。
        Object givenRunId = body.get("runId");
        String runId = givenRunId instanceof String s && !s.isBlank() ? s : newRunId();
        Map<String, Object> request = new java.util.LinkedHashMap<>();
        request.put("run_id", runId);
        request.put("conversation_id", body.get("conversationId"));
        // 无 Authorization 时不下发 token：Agent 侧会以「缺少用户凭证」拒绝全部任务，
        // 而不是匿名调用业务工具（工具权限 = 用户权限）。
        request.put("user_token", authorization == null ? null : stripBearer(authorization));
        Map<String, Object> userContext = new java.util.LinkedHashMap<>();
        userContext.put("user_id", user.getUserId());
        userContext.put("tenant_id", user.getTenantId() == null ? 0L : user.getTenantId());
        userContext.put("username", user.getUsername());
        userContext.put("roles", user.getRoles() == null ? List.of() : user.getRoles());
        userContext.put("trace_id", TraceId.get());
        request.put("user_context", userContext);
        request.put("tasks", tasks);
        if (body.get("maxConcurrency") != null) {
            request.put("max_concurrency", body.get("maxConcurrency"));
        }

        SseEmitter emitter = new SseEmitter(0L);
        AtomicReference<String> lastId = new AtomicReference<>(null);
        Disposable[] subscription = new Disposable[1];
        Runnable cleanup = () -> {
            if (subscription[0] != null) {
                subscription[0].dispose();
            }
        };
        emitter.onCompletion(cleanup);
        emitter.onTimeout(cleanup);
        emitter.onError(thrown -> cleanup.run());
        try {
            subscription[0] = agentWebClient.post()
                    .uri("/internal/v1/tasks")
                    .accept(MediaType.TEXT_EVENT_STREAM)
                    .contentType(MediaType.APPLICATION_JSON)
                    .header(HttpHeaders.AUTHORIZATION,
                            "Bearer " + serviceTokenProvider.generate(ServiceTokenProvider.SVC_SERVER))
                    .bodyValue(request)
                    .retrieve()
                    .bodyToFlux(SSE_TYPE)
                    .subscribe(
                            event -> {
                                String name = event.event() == null ? "message" : event.event();
                                if (event.id() != null) {
                                    lastId.set(event.id());
                                }
                                safeSend(emitter, name, event.id(),
                                        event.data() == null ? "" : event.data());
                            },
                            error -> {
                                log.warn("agent task plan {} failed: {}", runId, error.getMessage());
                                safeSend(emitter, EVENT_ERROR, lastId.get(), errorJson(error));
                                cleanup.run();
                                emitter.completeWithError(error);
                            },
                            () -> {
                                cleanup.run();
                                emitter.complete();
                            });
        } catch (Exception e) {
            log.error("subscribe agent task plan {} failed", runId, e);
            safeSend(emitter, EVENT_ERROR, lastId.get(), errorJson(e));
            cleanup.run();
            emitter.completeWithError(e);
        }
        return emitter;
    }

    /**
     * 已终结 run 的事件回放：SUCCEEDED 回放已落库回答 + run.completed；
     * FAILED/CANCELLED 回放失败原因。供刷新/重进会话时的断线恢复，不触发新推理。
     */
    private SseEmitter replay(AgentRun run, String lastEventId) {
        SseEmitter emitter = new SseEmitter(0L);
        try {
            if (AgentRun.STATUS_SUCCEEDED.equals(run.getStatus())) {
                ChatMessage answer = messageMapper.selectOne(new LambdaQueryWrapper<ChatMessage>()
                        .eq(ChatMessage::getRunId, run.getRunId())
                        .eq(ChatMessage::getRole, ChatMessage.ROLE_ASSISTANT)
                        .eq(ChatMessage::getStatus, ChatMessage.STATUS_OK)
                        .orderByAsc(ChatMessage::getId)
                        .last("limit 1"));
                if (answer != null) {
                    Map<String, Object> payload = new java.util.LinkedHashMap<>();
                    payload.put("content", answer.getContent());
                    payload.put("citations", answer.getCitations() == null ? List.of() : answer.getCitations());
                    payload.put("tool_calls", answer.getToolCalls() == null ? List.of() : answer.getToolCalls());
                    payload.put("usage", Map.of(
                            "prompt_tokens", run.getTokensIn() == null ? 0 : run.getTokensIn(),
                            "completion_tokens", run.getTokensOut() == null ? 0 : run.getTokensOut()));
                    emitter.send(SseEmitter.event().id(lastEventId)
                            .name(EVENT_MESSAGE_COMPLETED).data(objectMapper.writeValueAsString(payload)));
                }
                emitter.send(SseEmitter.event().id(lastEventId).name(EVENT_RUN_COMPLETED)
                        .data(objectMapper.writeValueAsString(Map.of("status", "SUCCEEDED"))));
            } else {
                emitter.send(SseEmitter.event().id(lastEventId).name(EVENT_RUN_FAILED)
                        .data(objectMapper.writeValueAsString(Map.of(
                                "reason", run.getError() == null ? "run " + run.getStatus() : run.getError()))));
            }
            emitter.complete();
        } catch (Exception e) {
            emitter.completeWithError(e);
        }
        return emitter;
    }

    /**
     * 中断运行（docs/126 §1 真取消）。
     *
     * <p>原实现只改 DB 状态：agent 完全不知情，模型流与工具轮照跑，think.delta 继续产生，
     * 用户看到「点了停止还在思考」。现在三件事一起做：① 置 CANCELLED；② dispose 本 run
     * 的 agent SSE 订阅；③ 同步调 agent 的 cancel 端点 set 取消 Event（协作式取消，
     * 在模型分片/工具边界落地）。agent 不可达时只告警，不影响 DB 状态与用户响应。</p>
     */
    public void cancel(String runId) {
        AuthUser user = AuthUserContext.require();
        AgentRun run = findRun(runId);
        if (!Objects.equals(run.getUserId(), user.getUserId())) {
            throw BizException.forbidden("无权访问该运行");
        }
        AgentRun patch = new AgentRun();
        patch.setId(run.getId());
        patch.setStatus(AgentRun.STATUS_CANCELLED);
        patch.setEndedAt(LocalDateTime.now());
        patch.setDurationMs(elapsedMillis(run.getStartedAt()));
        agentRunMapper.updateById(patch);

        // ① 先打标记：从这一刻起 forward() 丢弃迟到帧，堵住 dispose 之前的数据窗口
        cancelledRuns.add(runId);
        // ② 断开本 run 的 SSE 订阅（切断 Java ← agent 的帧来源）
        Disposable subscription = agentSubscriptions.remove(runId);
        if (subscription != null && !subscription.isDisposed()) {
            subscription.dispose();
            log.info("run {}: 已 dispose agent SSE 订阅", runId);
        }
        // ③ 通知 agent set 取消 Event（真正停模型流与工具轮）
        try {
            agentWebClient.post()
                    .uri(agentProperties.getBaseUrl().replaceAll("/$", "")
                            + "/internal/v1/runs/" + runId + "/cancel")
                    .header(HttpHeaders.AUTHORIZATION,
                            "Bearer " + serviceTokenProvider.generate(ServiceTokenProvider.SVC_SERVER))
                    .retrieve()
                    .bodyToMono(Void.class)
                    .block(java.time.Duration.ofSeconds(2));
            log.info("run {}: 已通知 agent 取消", runId);
        } catch (Exception e) {
            // 取消是 best-effort：agent 已挂/网络抖动都不能让用户卡在等待上。
            log.warn("run {}: 通知 agent 取消失败（{}），已依靠 DB 状态 + dispose 兜底",
                    runId, e.getMessage());
        }
    }

    public AgentRun findRun(String runId) {
        AgentRun run = agentRunMapper.selectOne(new LambdaQueryWrapper<AgentRun>()
                .eq(AgentRun::getRunId, runId));
        if (run == null) {
            throw BizException.notFound("运行不存在：" + runId);
        }
        return run;
    }

    /**
     * 取本轮 user 消息之前的近 N 条 user/assistant 消息（时间正序）作为多轮历史。
     * 查询不到或异常时返回 null（Agent 侧按无历史处理，不影响本次 run）。
     */
    private List<AgentRunRequest.ChatTurn> loadHistory(Long conversationId, ChatMessage currentUserMessage) {
        try {
            long beforeSeq = currentUserMessage == null || currentUserMessage.getSeq() == null
                    ? Long.MAX_VALUE : currentUserMessage.getSeq();
            List<ChatMessage> recent = messageMapper.selectList(new LambdaQueryWrapper<ChatMessage>()
                    .eq(ChatMessage::getConversationId, conversationId)
                    .in(ChatMessage::getRole, List.of(ChatMessage.ROLE_USER, ChatMessage.ROLE_ASSISTANT))
                    .lt(ChatMessage::getSeq, beforeSeq)
                    .orderByDesc(ChatMessage::getSeq)
                    .last("limit " + HISTORY_TURNS));
            java.util.Collections.reverse(recent);
            return toChatTurns(recent);
        } catch (Exception e) {
            log.warn("load history failed for conversation {}: {}", conversationId, e.getMessage());
            return null;
        }
    }

    /**
     * 历史消息 → Agent 轮次（含附件回填策略，docs/60 P1-6a，2026-10-26）。
     *
     * <p>旧行为：每个带附件的历史轮都前置**全文**（单份最多 {@link KbController#VIEW_MAX_CHARS}
     * = 20000 字）⇒ 同一份文档在 10 轮历史里重复出现 10 次，prompt 被撑到几十万字符，
     * 弱模型直接被淹没（也是「模型看不见附件」的诱因之一）。</p>
     *
     * <p>现在：全文只回填到**最近一个**带附件的轮次（时间正序里最后一个）；更早的带附件轮次
     * 只留「文件名 + 已省略」占位，模型仍知道该轮上传过哪些文档，需要全文时由最近的轮次提供。</p>
     */
    static List<AgentRunRequest.ChatTurn> toChatTurns(List<ChatMessage> recentAsc) {
        int lastAttachmentIdx = -1;
        for (int i = recentAsc.size() - 1; i >= 0; i--) {
            List<Object> atts = recentAsc.get(i).getAttachments();
            if (atts != null && !atts.isEmpty()) {
                lastAttachmentIdx = i;
                break;
            }
        }
        List<AgentRunRequest.ChatTurn> out = new ArrayList<>(recentAsc.size());
        for (int i = 0; i < recentAsc.size(); i++) {
            ChatMessage m = recentAsc.get(i);
            String content = m.getContent();
            List<Object> atts = m.getAttachments();
            if (atts != null && !atts.isEmpty()) {
                String prefix = (i == lastAttachmentIdx)
                        ? formatAttachmentDocs(atts)          // 最近一轮：全文（单一来源，不复制逻辑）
                        : formatAttachmentDocsBrief(atts);    // 更早轮次：占位
                content = prefix + (content == null ? "" : content);
            }
            // 工具摘要必须一起回灌：模型上一轮查到过 chat_id / mail_id 这类**句柄**，
            // 但这些值不在回答正文里（工具描述还叮嘱过「不要念给用户听」）⇒
            // 只带 content 的话，下一轮模型手里没有任何标识，只能拿群名硬当 chat_id 传，
            // 企微回 40073「非法的 chat_id」，模型随即宣布「我无法获取具体消息」。
            // （2026-10-31 会话 1436 第 3→5 轮实测）
            if (ChatMessage.ROLE_ASSISTANT.equals(m.getRole())) {
                String digest = formatToolDigest(m.getToolCalls());
                if (!digest.isEmpty()) {
                    content = digest + "\n" + (content == null ? "" : content);
                }
            }
            out.add(new AgentRunRequest.ChatTurn(m.getRole(), content));
        }
        return out;
    }

    /** 单条工具摘要进 prompt 的长度上限（与 agent 侧 `_TOOL_DIGEST_CHARS` 同量级）。 */
    private static final int TOOL_DIGEST_MAX = 240;

    /**
     * 把某轮 assistant 的 `tool_calls` 压成一行摘要，供下一轮续用其中的标识。
     *
     * <p>`tool_calls` 的落库形状是 agent 的 `tool_calls_log`：
     * {@code [{name, arguments, ok, digest}]}，其中 {@code digest} 是工具返回的截断原文
     * （agent `nodes._tool_digest`）。老数据没有 {@code digest} 字段 ⇒ 只输出「调用了什么」，
     * 不编造结果。</p>
     */
    static String formatToolDigest(List<Object> toolCalls) {
        if (toolCalls == null || toolCalls.isEmpty()) {
            return "";
        }
        StringBuilder sb = new StringBuilder();
        int n = 0;
        for (Object o : toolCalls) {
            if (!(o instanceof java.util.Map<?, ?> m)) {
                continue;
            }
            Object name = m.get("name");
            if (name == null || String.valueOf(name).isBlank()) {
                continue;
            }
            if (n++ > 0) {
                sb.append("；");
            }
            sb.append(name).append(Boolean.FALSE.equals(m.get("ok")) ? "(失败)" : "(成功)");
            Object digestObj = m.get("digest");
            String digest = digestObj == null ? "" : String.valueOf(digestObj).trim();
            if (!digest.isEmpty()) {
                sb.append("→").append(digest.length() > TOOL_DIGEST_MAX
                        ? digest.substring(0, TOOL_DIGEST_MAX) + "…" : digest);
            }
        }
        if (sb.length() == 0) {
            return "";
        }
        return "【上一轮工具返回：其中的 chat_id/mail_id/文件名等标识要原样照抄，"
                + "不要用群名或猜测值代替】" + sb;
    }

    /** 历史轮附件的「省略占位」：只留文件名，不重复正文（见 {@link #toChatTurns} 的策略说明）。 */
    private static String formatAttachmentDocsBrief(List<?> attachments) {
        if (attachments == null || attachments.isEmpty()) {
            return "";
        }
        StringBuilder sb = new StringBuilder();
        for (Object o : attachments) {
            if (!(o instanceof Map<?, ?> doc)) {
                continue;
            }
            Object name = doc.get("name");
            sb.append("【参考文档】《").append(name == null ? "" : String.valueOf(name))
                    .append("》（全文已在更近的轮次提供，此处省略）\n");
        }
        return sb.toString();
    }

    /**
     * 把前端传入的文件 id 列表解析为「文档参考」快照（不进知识库）：
     *   按 id 查 SysFile → 用与 FileController 同源的落盘路径读字节 → KbFileParser.parse 抽取正文
     *   → 每份截断到 {@link KbController#VIEW_MAX_CHARS}（同源，不另写数字）→ 产出
     *   {file_id, name, text, truncated}。失败（文件不存在 / 解析异常）产出 text:"" + error，记 warn，
     *   且不得让整轮对话 500（铁律 2：不得静默，但也不上抛）。
     */
    private List<Map<String, Object>> resolveAttachments(List<Long> ids, AuthUser user) {
        if (ids == null || ids.isEmpty()) {
            return null;
        }
        long tenantId = user == null || user.getTenantId() == null ? 0L : user.getTenantId();
        // 与 FileController.init() 同源：Paths.get(uploadDir).toAbsolutePath().normalize()
        Path root = Paths.get(uploadDir).toAbsolutePath().normalize();
        List<Map<String, Object>> out = new ArrayList<>(ids.size());
        for (Long id : ids) {
            Map<String, Object> entry = new LinkedHashMap<>();
            entry.put("file_id", id);
            try {
                SysFile rec = fileMapper.selectById(id);
                if (rec == null || rec.getStoredName() == null) {
                    log.warn("resolve attachment: file not found id={}", id);
                    entry.put("name", "");
                    entry.put("text", "");
                    entry.put("truncated", false);
                    entry.put("error", "文件不存在");
                    out.add(entry);
                    continue;
                }
                // ★ H2（2026-11-28）：fileId 是自增整型，原来裸查之后直接读盘 ⇒ 遍历 id
                //   就能读到别的租户上传的合同/名单正文，而且这些正文会被塞进 prompt、
                //   可能被模型复述出来。跨租户一律当作「文件不存在」，不暴露存在性。
                long fileTenant = rec.getTenantId() == null ? 0L : rec.getTenantId();
                // ★ M2（2026-11-30）：H2 只堵了跨租户，漏了同租户跨用户。fileId 自增可遍历，
                //   把同事的 id 塞进附件就能让其正文进 prompt、被模型复述。与 FileController
                //   list/download 的「仅本人文件」口径对齐：用户不符也按「文件不存在」处理，
                //   不暴露存在性。
                Long fileOwner = rec.getUserId();
                Long actorId = user == null ? null : user.getUserId();
                if (fileTenant != tenantId || fileOwner == null
                        || actorId == null || !fileOwner.equals(actorId)) {
                    log.warn("resolve attachment: access blocked id={} fileTenant={} actorTenant={} "
                                    + "fileOwner={} actorId={}",
                            id, fileTenant, tenantId, fileOwner, actorId);
                    entry.put("name", "");
                    entry.put("text", "");
                    entry.put("truncated", false);
                    entry.put("error", "文件不存在");
                    out.add(entry);
                    continue;
                }
                entry.put("name", rec.getOriginalName() == null ? "" : rec.getOriginalName());
                Path target = root.resolve(rec.getStoredName());
                if (!Files.exists(target) || !Files.isRegularFile(target)) {
                    log.warn("resolve attachment: file missing on disk id={} path={}", id, target);
                    entry.put("text", "");
                    entry.put("truncated", false);
                    entry.put("error", "文件已不存在");
                    out.add(entry);
                    continue;
                }
                byte[] bytes = Files.readAllBytes(target);
                String text = kbFileParser.parse(rec.getOriginalName(), bytes);
                boolean truncated = text.length() > KbController.VIEW_MAX_CHARS;
                if (truncated) {
                    text = text.substring(0, KbController.VIEW_MAX_CHARS);
                }
                entry.put("text", text);
                entry.put("truncated", truncated);
            } catch (Exception e) {
                // 铁律 2：单份失败不得拖垮整轮对话；记录原因供排查，产出 error 项而非静默丢弃。
                log.warn("resolve attachment failed id={} reason={}", id, e.getMessage());
                entry.put("name", entry.getOrDefault("name", ""));
                entry.put("text", "");
                entry.put("truncated", false);
                entry.put("error", e.getMessage() == null ? "解析失败" : e.getMessage());
            }
            out.add(entry);
        }
        return out;
    }

    /**
     * 把已落库的附件快照格式化为拼进历史轮次 content 的前缀（与当前轮走 attachment_docs 结构化下发不同，
     * 历史轮次只能回填文本，故把文档正文前置到该轮 user content）。
     * 解析/截断逻辑已在 {@link #resolveAttachments} 完成，这里只做格式化，单一来源、不复制第二份。
     */
    private static String formatAttachmentDocs(List<?> attachments) {
        if (attachments == null || attachments.isEmpty()) {
            return "";
        }
        StringBuilder sb = new StringBuilder();
        for (Object o : attachments) {
            if (!(o instanceof Map<?, ?> doc)) {
                continue;
            }
            Object name = doc.get("name");
            Object text = doc.get("text");
            Object error = doc.get("error");
            String docName = name == null ? "" : String.valueOf(name);
            sb.append("【参考文档】《").append(docName).append("》\n");
            if (error != null) {
                sb.append("（解析失败：").append(error).append("）\n");
            } else {
                sb.append(text == null ? "" : String.valueOf(text)).append("\n");
            }
            sb.append("【以上为参考文档】\n\n");
        }
        return sb.toString();
    }

    /** List<Map> → List<Object>（ChatMessage.attachments 的声明类型），避免泛型不变性编译错误。 */
    private static List<Object> toObjectList(List<Map<String, Object>> src) {
        if (src == null) {
            return null;
        }
        List<Object> out = new ArrayList<>(src.size());
        out.addAll(src);
        return out;
    }

    /** List<Object>（JSON 回读为 LinkedHashMap）→ List<Map<String,Object>>，供 AgentRunRequest 下发。 */
    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> toMapList(List<Object> src) {
        if (src == null) {
            return null;
        }
        List<Map<String, Object>> out = new ArrayList<>(src.size());
        for (Object o : src) {
            out.add((Map<String, Object>) o);
        }
        return out;
    }

    private AgentRunRequest buildRequest(AgentRun run, AuthUser user, String text, Map<String, Object> context) {
        AgentUserContext userContext = new AgentUserContext();
        userContext.setUserId(user.getUserId());
        userContext.setTenantId(user.getTenantId() == null ? 0L : user.getTenantId());
        userContext.setUsername(user.getUsername());
        userContext.setRoles(user.getRoles() == null ? List.of() : user.getRoles());
        userContext.setTraceId(TraceId.get());

        AgentRunRequest request = new AgentRunRequest();
        request.setRunId(run.getRunId());
        request.setConversationId(run.getConversationId());
        request.setText(text);
        request.setContext(context);
        // 对话级知识库开关：回落读取 context.kb_on（已在 start 阶段解析/合并），保持 null 原样。
        Boolean kbOn = null;
        if (context != null) {
            Object raw = context.get("kb_on");
            if (raw instanceof Boolean b) {
                kbOn = b;
            }
        }
        request.setKbOn(kbOn);
        // 对话级「思考」开关：与 kb_on 同款回落读取 context.thinking（start 阶段已合并），
        // 保持 null 原样（不下发 = agent 侧按改造前行为，注入任何模式段都不做）。
        Boolean thinking = null;
        if (context != null) {
            Object raw = context.get("thinking");
            if (raw instanceof Boolean b) {
                thinking = b;
            }
        }
        request.setThinking(thinking);
        // 对话级连接器开关：回落读取 context.disabled_connectors（已在 start 阶段解析/合并），
        // 保持 null 原样（不下发 = 不屏蔽任何连接器，工具清单与改动前逐字节一致）。
        List<String> disabledConnectors = null;
        if (context != null) {
            Object raw = context.get("disabled_connectors");
            if (raw instanceof List<?> list && !list.isEmpty()) {
                List<String> parsed = list.stream()
                        .filter(java.util.Objects::nonNull)
                        .map(String::valueOf)
                        .map(String::trim)
                        .filter(s -> !s.isEmpty())
                        .distinct()
                        .toList();
                disabledConnectors = parsed.isEmpty() ? null : parsed;
            }
        }
        request.setDisabledConnectors(disabledConnectors);
        request.setUserContext(userContext);
        return request;
    }

    /**
     * 数字员工职责范围描述（会话绑定时下发）。
     * 职责边界与所需权限均以 {@link WorkerRole} 为唯一定义源：
     * 自定义职责（description）优先，缺省回落到角色预设职责。
     */
    private Map<String, Object> buildScope(Long workerId, Long projectId, Long tenantId) {
        AgentWorker worker = workerMapper.selectById(workerId);
        if (worker == null) {
            return null;
        }
        // 角色画像走唯一判定点：OA 模块数字人（worker_type=OA_*）不在 WorkerRole 枚举内，
        // 用 WorkerRole.of 会被静默降级成「通用办公助手」，系统提示里的职责边界随之全错。
        WorkerProfile role = WorkerProfile.of(worker.getWorkerType(), worker.getName(), worker.getDescription());
        Map<String, Object> scope = new java.util.LinkedHashMap<>();
        scope.put("worker_id", worker.getId());
        scope.put("name", worker.getName());
        scope.put("role", role.code());
        scope.put("role_name", role.roleName());
        scope.put("duty", worker.getDescription() == null || worker.getDescription().isBlank()
                ? role.duty() : worker.getDescription());
        scope.put("permission", role.permission());
        // V79 项目会话：并入「该项目对该数字人生效的上下文来源」，使其只在所属项目的知识范围内作答。
        // 若查不到来源，effectiveScope 返回空列表（合法的「无项目上下文」），不阻断对话。
        if (projectId != null && projectId > 0L) {
            scope.put("project_id", projectId);
            scope.put("project_scope", pmAiScopePort.effectiveScope(tenantId, projectId, worker.getId()));
        }
        return scope;
    }

    /**
     * 解析数字人专属运行参数（expert_settings）：数字员工(agent_worker)当前库表与 ai_expert 无直接外键，
     * 故按 worker_type / name 命中 ai_expert（约定：worker_type 直等于 expert_key，或 name 同名；
     * 跨租户回落到平台模板 tenant=0）。命中后按当前用户上下文解析五层配置（ExpertConfigService.resolve），
     * 转成下发给 agent 的 Map（键名与 ExpertSettings 模型字段一致）。
     *
     * 「取不到 = 不注入」（返回 null，调用方据此不 set），绝不返回空对象——
     * 空对象会让 agent 侧 es.get(...) 拿到空串把 ExpertSettings 的默认值打掉。
     * 现状：worker_type 取值为 OA_*（如 OA_DOC），与 ai_expert.expert_key 取值（policy/legal/...）
     * 命名不重合，故按当前数据「取不到」，本分支为后续建立关联（如 agent_worker 增加 expert_key 列、
     * 或约定 worker_type == expert_key）预留，命中后自动生效。
     */
    /**
     * 该数字人允许使用的表单码集合。
     *
     * @return {@code null} 表示**不限制**——未绑数字人、数字人没配能力（GENERAL / LEAVE_APPROVER 等
     *         历史数字人）、或读库异常。其余情况返回集合（可能为空，见下）。
     *         集合为空表示「能力指向的表全被停用」，调用方据此拒绝任何表单。
     */
    private java.util.Set<String> allowedFormCodes(Long workerId) {
        if (workerId == null) {
            return null;
        }
        List<WorkerCapability> caps;
        try {
            caps = workerCapabilityService.listByWorker(workerId);
        } catch (Exception e) {
            // 能力表读不到 ≠ 数字人没能力：宁可放开（保持历史行为），也不要让整轮对话失去表单
            log.warn("读取数字人 {} 能力失败，本轮不限制表单：{}", workerId, e.getMessage());
            return null;
        }
        if (caps == null || caps.isEmpty()) {
            return null;
        }
        java.util.Set<String> allowed = new java.util.HashSet<>();
        for (WorkerCapability c : caps) {
            if (c.getEnabled() != null && c.getEnabled() == 0) {
                continue;
            }
            if (c.getFormCode() != null && !c.getFormCode().isBlank()) {
                allowed.add(c.getFormCode());
            }
        }
        return allowed;
    }

    /**
     * 按「本会话绑定的数字人」收窄表单清单。
     *
     * <p><b>为什么必须有这一步</b>：`worker_capability` 的语义就是「这个数字人办什么事、用哪张表」，
     * 每个 OA 数字人恰好绑 1 张。而 {@link FormTemplateService#listAvailable} 只按租户过滤，
     * 于是每个数字人都拿到全租户 43 张表 —— 模型可以合法地弹出**别的数字人的表单**。
     * 2026-10-18 实测（tenant 3，真实链路）：用车助手（vehicle_apply）问「我要报销打车费」
     * 实际弹出 expense_form；会议助手（meeting_book）问「我要申请出差」实际弹出 travel_form。
     * 这不是模型违规，是下发面给宽了。</p>
     *
     * <p><b>兼容性</b>：未绑数字人 / 数字人没配能力 / 读能力异常 三种情况保持租户全量，
     * 不改变历史数字人的能力面。只有「确实配了能力」才收窄，且支持一个数字人配多张。</p>
     *
     * <p><b>能力指向的表不在清单里</b>（被停用/改码）时返回空列表，让调用方「不下发清单」——
     * 宁可让模型说没这功能，也不能让它去调一张已停用的表。</p>
     */
    /**
     * 是否为「专家会话」：未绑数字员工（workerId 为空）且已选专家（expert_key 非空白）。
     *
     * <p><b>唯一判定点</b>（铁律 #1）：V88 专家会话不该暴露任何业务表单——
     * 业务表单是数字员工的能力，专家 AI 是顾问，下发会让模型把咨询当成办理
     * （实测法律专家问「试用期最长多久」被弹「合同起草」表、正文为空）。
     * 「未绑数字人且未选专家」的普通会话**不算**专家会话，保持既有开表能力不受影响
     * （经典形态里用户直接说「我要报销」仍会开表）。</p>
     */
    private boolean isExpertConversation(ChatConversation c) {
        return c != null && c.getWorkerId() == null
                && c.getExpertKey() != null && !c.getExpertKey().isBlank();
    }

    private List<Map<String, Object>> narrowFormsByWorker(List<Map<String, Object>> forms,
                                                          ChatConversation conversation) {
        if (forms == null || forms.isEmpty() || conversation == null) {
            return forms;
        }
        java.util.Set<String> allowed = allowedFormCodes(conversation.getWorkerId());
        if (allowed == null) {
            return forms;
        }
        List<Map<String, Object>> narrowed = new ArrayList<>();
        for (Map<String, Object> f : forms) {
            Object code = f.get("code");
            if (code != null && allowed.contains(String.valueOf(code))) {
                narrowed.add(f);
            }
        }
        if (narrowed.isEmpty()) {
            log.warn("数字人 {} 的能力表单不在可用清单内（可能已停用），本轮不下发表单：{}",
                    conversation.getWorkerId(), allowed);
            return narrowed;
        }
        log.debug("数字人 {} 表单清单已收窄为 {}：{}", conversation.getWorkerId(), narrowed.size(), allowed);
        return narrowed;
    }

    private Map<String, Object> resolveExpertSettings(Long workerId, AuthUser user) {
        AgentWorker worker = workerMapper.selectById(workerId);
        if (worker == null) {
            return null;
        }
        AiExpert expert = findExpertForWorker(worker);
        if (expert == null || expert.getExpertKey() == null || expert.getExpertKey().isBlank()) {
            return null;
        }
        long tid = user.getTenantId() == null ? 0L : user.getTenantId();
        ExpertSettings settings = expertConfigService.resolve(
                tid, user.getInstitutionId(), user.getDepartmentId(), user.getUserId(), expert.getExpertKey())
                .settings();
        return expertSettingsToMap(settings);
    }

    /** 按 worker_type / name 命中 ai_expert（先本租户，再回落平台模板）。无命中返回 null。 */
    private AiExpert findExpertForWorker(AgentWorker worker) {
        String wt = worker.getWorkerType();
        if (wt != null && !wt.isBlank()) {
            AiExpert e = expertMapper.selectOne(new LambdaQueryWrapper<AiExpert>()
                    .eq(AiExpert::getTenantId, worker.getTenantId() == null ? 0L : worker.getTenantId())
                    .eq(AiExpert::getExpertKey, wt.trim())
                    .last("limit 1"));
            if (e != null) {
                return e;
            }
            e = expertMapper.selectOne(new LambdaQueryWrapper<AiExpert>()
                    .eq(AiExpert::getTenantId, 0L)
                    .eq(AiExpert::getExpertKey, wt.trim())
                    .last("limit 1"));
            if (e != null) {
                return e;
            }
        }
        String name = worker.getName();
        if (name != null && !name.isBlank()) {
            AiExpert e = expertMapper.selectOne(new LambdaQueryWrapper<AiExpert>()
                    .eq(AiExpert::getTenantId, worker.getTenantId() == null ? 0L : worker.getTenantId())
                    .eq(AiExpert::getName, name.trim())
                    .last("limit 1"));
            if (e != null) {
                return e;
            }
        }
        return null;
    }

    /** 把 ExpertSettings 转成下发给 agent 的 Map（仅含非空键，避免注入 null 把默认值打掉）。 */
    private Map<String, Object> expertSettingsToMap(ExpertSettings s) {
        Map<String, Object> m = new LinkedHashMap<>();
        if (s.getEnabled() != null) m.put("enabled", s.getEnabled());
        if (s.getVisibleScope() != null) m.put("visibleScope", s.getVisibleScope());
        if (s.getVisibleTargets() != null) m.put("visibleTargets", s.getVisibleTargets());
        if (s.getDefaultEnabled() != null) m.put("defaultEnabled", s.getDefaultEnabled());
        if (s.getKbScope() != null) m.put("kbScope", s.getKbScope());
        if (s.getModel() != null) m.put("model", s.getModel());
        if (s.getTemperature() != null) m.put("temperature", s.getTemperature());
        if (s.getTopK() != null) m.put("topK", s.getTopK());
        if (s.getThreshold() != null) m.put("threshold", s.getThreshold());
        if (s.getRetrievalMode() != null) m.put("retrievalMode", s.getRetrievalMode());
        if (s.getTools() != null) m.put("tools", s.getTools());
        if (s.getSort() != null) m.put("sort", s.getSort());
        if (s.getChunkSize() != null) m.put("chunkSize", s.getChunkSize());
        if (s.getChunkOverlap() != null) m.put("chunkOverlap", s.getChunkOverlap());
        if (s.getSystemPrompt() != null) m.put("systemPrompt", s.getSystemPrompt());
        if (s.getKnowledgeScope() != null) m.put("knowledgeScope", s.getKnowledgeScope());
        return m;
    }

    // ===== V88 专家会话链路（不绑数字员工）=====
    // 以下方法服务于「会话选了专家 AI」这一支路：把 ai_expert 解析为画像与运行参数下发 agent。
    // 与 worker 支路互斥（subscribe 里 else-if），worker 优先。

    /** 按 expert_key 命中 ai_expert（先本租户，再回落平台模板 tenant=0）。无命中返回 null。 */
    private AiExpert findExpertByKey(String expertKey, long tenantId) {
        if (expertKey == null || expertKey.isBlank()) {
            return null;
        }
        AiExpert e = expertMapper.selectOne(new LambdaQueryWrapper<AiExpert>()
                .eq(AiExpert::getTenantId, tenantId)
                .eq(AiExpert::getExpertKey, expertKey.trim())
                .last("limit 1"));
        if (e != null) {
            return e;
        }
        return expertMapper.selectOne(new LambdaQueryWrapper<AiExpert>()
                .eq(AiExpert::getTenantId, 0L)
                .eq(AiExpert::getExpertKey, expertKey.trim())
                .last("limit 1"));
    }

    /** 按 name 命中 ai_expert（先本租户，再回落平台模板 tenant=0）。无命中返回 null。 */
    private AiExpert findExpertByName(String name, long tenantId) {
        if (name == null || name.isBlank()) {
            return null;
        }
        AiExpert e = expertMapper.selectOne(new LambdaQueryWrapper<AiExpert>()
                .eq(AiExpert::getTenantId, tenantId)
                .eq(AiExpert::getName, name.trim())
                .last("limit 1"));
        if (e != null) {
            return e;
        }
        return expertMapper.selectOne(new LambdaQueryWrapper<AiExpert>()
                .eq(AiExpert::getTenantId, 0L)
                .eq(AiExpert::getName, name.trim())
                .last("limit 1"));
    }

    /**
     * 把前端传来的「专家」解析成库里真实存在的 expert_key。
     * 优先级：expertKey（直当 key 命中）&gt; expert（先当 key、再当 name 命中）。
     * 只认库里真实存在的专家；命中不到返回 null（调用方据此不写库，绝不把乱码写进库）。
     */
    private String resolveExpertKeyFromRequest(String expertKey, String expert, long tenantId) {
        if (expertKey != null && !expertKey.isBlank()) {
            AiExpert e = findExpertByKey(expertKey.trim(), tenantId);
            if (e != null && e.getExpertKey() != null && !e.getExpertKey().isBlank()) {
                return e.getExpertKey();
            }
            return null; // key 传了但库里没有 → 当没传，不写乱码
        }
        if (expert != null && !expert.isBlank()) {
            AiExpert byKey = findExpertByKey(expert.trim(), tenantId);
            if (byKey != null && byKey.getExpertKey() != null && !byKey.getExpertKey().isBlank()) {
                return byKey.getExpertKey();
            }
            AiExpert byName = findExpertByName(expert.trim(), tenantId);
            if (byName != null && byName.getExpertKey() != null && !byName.getExpertKey().isBlank()) {
                return byName.getExpertKey();
            }
        }
        return null;
    }

    /**
     * 按会话的 expert_key 解析专家画像（下发 agent 的 expert 字段）。
     * 库里查不到返回 null（不注入）；system_prompt 取自 ExpertConfigService.resolve 的 settings。
     */
    private Map<String, Object> buildExpertProfile(ChatConversation conv, AuthUser user) {
        if (conv == null || conv.getExpertKey() == null || conv.getExpertKey().isBlank()) {
            return null;
        }
        long tid = user.getTenantId() == null ? 0L : user.getTenantId();
        AiExpert e = findExpertByKey(conv.getExpertKey(), tid);
        if (e == null) {
            return null;
        }
        ExpertSettings settings = expertConfigService.resolve(
                tid, user.getInstitutionId(), user.getDepartmentId(), user.getUserId(),
                e.getExpertKey()).settings();
        return expertProfileMap(e, settings);
    }

    /**
     * 按 expert_key 解析五层配置并转成下发 agent 的 expert_settings Map（键名与 ExpertSettings 同构）。
     * 与 resolveExpertSettings(workerId, user) 同构，但直接按 expertKey 解析。
     */
    private Map<String, Object> resolveExpertConfig(String expertKey, AuthUser user) {
        long tid = user.getTenantId() == null ? 0L : user.getTenantId();
        ExpertSettings settings = expertConfigService.resolve(
                tid, user.getInstitutionId(), user.getDepartmentId(), user.getUserId(),
                expertKey).settings();
        return expertSettingsToMap(settings);
    }

    /**
     * 把 AiExpert + 其运行参数 ExpertSettings 拼成下发 agent 的 expert 画像 Map（纯函数，便于单测）。
     * 只放非空键（空字符串/空集合不放），避免把 agent 侧默认值打掉。
     * 键：key / name / summary / intro / tags / recs / system_prompt / knowledge_scope。
     */
    static Map<String, Object> expertProfileMap(AiExpert e, ExpertSettings s) {
        Map<String, Object> m = new LinkedHashMap<>();
        if (e == null) {
            return m;
        }
        if (e.getExpertKey() != null && !e.getExpertKey().isBlank()) {
            m.put("key", e.getExpertKey());
        }
        if (e.getName() != null && !e.getName().isBlank()) {
            m.put("name", e.getName());
        }
        if (e.getSummary() != null && !e.getSummary().isBlank()) {
            m.put("summary", e.getSummary());
        }
        if (e.getIntro() != null && !e.getIntro().isBlank()) {
            m.put("intro", e.getIntro());
        }
        if (e.getTags() != null && !e.getTags().isEmpty()) {
            m.put("tags", e.getTags());
        }
        if (e.getRecs() != null && !e.getRecs().isEmpty()) {
            m.put("recs", e.getRecs());
        }
        if (s != null && s.getSystemPrompt() != null && !s.getSystemPrompt().isBlank()) {
            m.put("system_prompt", s.getSystemPrompt());
        }
        if (s != null && s.getKnowledgeScope() != null && !s.getKnowledgeScope().isBlank()) {
            m.put("knowledge_scope", s.getKnowledgeScope());
        }
        return m;
    }

    /** "Bearer xxx" -> "xxx"；异常输入返回 null（agent 侧降级为无工具模式）。 */    private static String stripBearer(String authorization) {
        if (authorization == null || authorization.isBlank()) {
            return null;
        }
        String trimmed = authorization.trim();
        return trimmed.regionMatches(true, 0, "Bearer ", 0, 7) ? trimmed.substring(7).trim() : trimmed;
    }

    private void forward(SseEmitter emitter,
                         ServerSentEvent<String> event,
                         String runId,
                         StringBuilder assistant,
                         AtomicReference<String> lastId,
                         AtomicReference<Usage> usageRef,
                         AtomicReference<StartedInfo> startedRef,
                         AtomicReference<List<Object>> citationsRef,
                         AtomicReference<List<Object>> toolCallsRef,
                         AtomicReference<String> failureRef,
                         AtomicReference<String> clarificationRef,
                         Long tenantId,
                         Long originWorkerId,
                         String originWorkerName) {
        // docs/126 §1：cancel 与 dispose 有竞态窗口 —— 窗口内到达的帧不再转发前端。
        // 用显式标记集合（而非查 DB 每帧一次 SQL；也不看订阅表，订阅注册有时序）。
        if (cancelledRuns.contains(runId) && !EVENT_PING.equals(event.event())) {
            log.debug("run {}: 已取消，丢弃迟到的 agent 帧 {}", runId, event.event());
            return;
        }
        String name = event.event() == null ? "message" : event.event();
        String data = event.data() == null ? "" : event.data();
        // need_form：在「无条件转发」之前补全表单字段（单一事实源在 DB）。
        // 否则前端会先收到一次原始帧、再收到补全帧，渲染出两条表单卡。
        String outData = data;
        if (EVENT_NEED_FORM.equals(name)) {
            outData = buildNeedFormPayload(data, tenantId, originWorkerId, originWorkerName);
        }
        if (event.id() != null) {
            lastId.set(event.id());
        }
        // search.eval 是**排障用**的检索评估事件（检索词 / 每条结果相关性打分 / 分支判定理由）。
        // 它必须留在服务端日志里，绝不能转发给浏览器：用户此前明确要求不得展示检索词这类
        // 调试信息，而 forward() 原本是「无条件转发所有事件」—— 独立事件只是绕开了
        // think.delta，并没有绕开前端。2026-12-05 审查发现并在此拦下。
        if (EVENT_SEARCH_EVAL.equals(name)) {
            log.info("[search-eval] {}", data);
            return;
        }
        try {
            emitter.send(SseEmitter.event().id(event.id()).name(name).data(outData));
        } catch (IOException e) {
            log.debug("forward sse frame failed: {}", e.getMessage());
            return;
        }
        if ("run.started".equals(name)) {
            // 真实模型身份来自 agent 首帧：平台默认通道也要按实际模型查单价。
            startedRef.set(readStartedInfo(data));
        }
        if (EVENT_MESSAGE_DELTA.equals(name)) {
            String piece = readField(data, "text");
            if (piece != null) {
                assistant.append(piece);
            }
        } else if (EVENT_MESSAGE_COMPLETED.equals(name)) {
            String content = readField(data, "content");
            if (content != null) {
                assistant.setLength(0);
                assistant.append(content);
            }
            citationsRef.set(readListField(data, "citations"));
            toolCallsRef.set(readListField(data, "tool_calls"));
            usageRef.set(readUsage(data));
            // FR-D6 审批卡点演示：输出涉及对外发布场景时注入"提交审批"卡片事件。
            // 一期为演示链路：前端展示卡片，点击走预留工作流通道。
            if (content != null && contentGuard.findPublishScenario(content) != null) {
                safeSend(emitter, "approval.required", lastId.get(),
                        approvalCardJson(contentGuard.findPublishScenario(content)));
            }
        } else if (EVENT_RUN_COMPLETED.equals(name)) {
            // 尾帧同样带 usage，取后到的为准
            usageRef.set(readUsage(data));
            // delivery_complete=false 表示「链路正常收口，但交付未达标」（agent 已补齐到上限仍
            // 不完整，正文末尾会带「【本轮回答不完整】」）。2026-12-05 审查发现这个字段
            // Java 侧**从来没读过** —— 状态仍记 SUCCEEDED，运维从状态看不出「这次回答其实没写完」。
            // 这里只记 WARN：改状态会牵动前端与计费口径，先让问题在日志里可见。
            String complete = readField(data, "delivery_complete");
            if ("false".equalsIgnoreCase(complete)) {
                log.warn("run 交付未达标（delivery_complete=false）：链路成功但正文不完整，"
                        + "agent 已补齐到上限；用户看到的回答末尾带未完成标注");
            }
        } else if (EVENT_NEED_CLARIFICATION.equals(name)) {
            // ask_user 暂停帧：记下澄清负载，流末由 completeRun 据其置 WAITING_INPUT。
            // 该帧**已**原样转发给前端（上面的 emitter.send），故前端能渲染澄清卡。
            clarificationRef.set(data);
        } else if (EVENT_NEED_FORM.equals(name)) {
            // 表单补全帧：仅当 payload 不含 error 才置暂停标记。
            // 定义查不到的帧带 error，不挂起，让 run 走失败/收尾，避免挂死。
            if (!needFormHasError(outData)) {
                clarificationRef.set(outData);
            }
        } else if (EVENT_NEED_CONFIRM.equals(name)) {
            // 确认暂停帧（request_confirm）：同样置暂停标记，否则流末会按 SUCCEEDED 收口，
            // 用户点「确认」时 resume 会因状态不是 WAITING_INPUT 被拒（400）。
            clarificationRef.set(data);
        } else if (EVENT_ERROR.equals(name)) {
            // Agent 流内错误帧（模型未配置/上游报错/流异常）：记录原因供流结束收口
            String code = readField(data, "code");
            String msg = readField(data, "message");
            String reason = (code == null ? "" : code) + (msg == null ? "" : (code == null ? "" : ": ") + msg);
            failureRef.set(reason.isBlank() ? "agent error" : reason);
        } else if (EVENT_RUN_FAILED.equals(name)) {
            // Agent 明确失败收口：优先取 error 帧的具体 message，否则用 run.failed 的 reason
            if (failureRef.get() == null) {
                String reason = readField(data, "reason");
                if (reason == null || reason.isBlank()) {
                    String errorCode = readField(data, "error_code");
                    reason = errorCode == null ? null : errorCode;
                }
                failureRef.set(reason == null || reason.isBlank() ? "agent run failed" : reason);
            }
        }
    }

    /**
     * 把 need_form 原始帧（{form_code, reason, prefill}）补全成前端契约：
     * {form_code, version, title, submit_label, reason, fields, prefill, origin}。
     * 表单字段（fields/title/submit_label/version）由 Java 从 DB 补全（单一事实源），
     * agent 只下发 form_code，避免前端/agent 各自维护字段定义而漂移。
     * 表单定义查不到时返回带 error 的 payload（且调用方据此「不设暂停标记」），
     * 让 run 走失败/收尾，避免挂死。
     */
    private String buildNeedFormPayload(String rawData, Long tenantId, Long workerId, String workerName) {
        Map<String, Object> frame;
        try {
            frame = objectMapper.readValue(rawData, Map.class);
        } catch (Exception e) {
            log.warn("need_form 解析失败: {}", e.getMessage());
            return errorNeedForm(null, "表单帧格式错误: " + e.getMessage(), rawData);
        }
        Object codeObj = frame.get("form_code");
        String code = codeObj == null ? null : String.valueOf(codeObj);
        if (code == null || code.isBlank()) {
            return errorNeedForm(null, "表单定义不存在: (空 form_code)", rawData);
        }
        // ★ 出口兜底闸：下发面已按数字人能力收窄，但模型仍可能编造 form_code
        //   （提示词正文里就有 leave_request 示例）。2026-10-18 实测：会议助手在
        //   available_forms 只有 meeting_book 的情况下，面对「我要申请出差」仍产出
        //   form_code=leave_request，而 resolveForRender 只按租户查、照样渲染成功
        //   ⇒ 用户看到「会议助手弹出请假表单」。这里做最后一道确定性拦截，
        //   不依赖模型守规矩（与「确认归 UI、写工具不下发」同一条设计原则）。
        java.util.Set<String> allowed = allowedFormCodes(workerId);
        if (allowed != null && !allowed.contains(code)) {
            log.warn("need_form 越权拦截：数字人 {} 请求表单 {} 不在其能力内（允许={}），已拒绝渲染",
                    workerId, code, allowed);
            return errorNeedForm(code, "该数字人不办理这张表单（" + code + "），已拦截", rawData);
        }
        // 实际签名 resolveForRender(Long tenantId, String code)：tenantId 用于解析动态选项（如 leave_types）。
        Object renderRaw;
        try {
            renderRaw = formTemplateService.resolveForRender(tenantId, code);
        } catch (Exception e) {
            log.warn("need_form 解析表单模板失败 code={}: {}", code, e.getMessage());
            return errorNeedForm(code, "表单定义不存在: " + code, rawData);
        }
        Map<String, Object> render;
        try {
            render = objectMapper.convertValue(renderRaw, Map.class);
        } catch (Exception e) {
            log.warn("need_form render 转换失败 code={}: {}", code, e.getMessage());
            return errorNeedForm(code, "表单定义不存在: " + code, rawData);
        }
        // FormRender 实测字段：code / name / version / moduleCode / submitPolicy / fields
        // （无 formCode/title/submitLabel）。取不到 code 视为无效。
        if (render == null || render.get("code") == null) {
            return errorNeedForm(code, "表单定义不存在: " + code, rawData);
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("form_code", render.get("code"));
        payload.put("version", render.get("version"));
        payload.put("title", render.get("name"));
        // submit_label 是**按钮文案**（docs/52 §3.3 need_form 契约：`"submit_label": "提交"`），
        // 不是策略串。2026-10-17 实测缺陷：这里原样塞了 submitPolicy ⇒ 提交按钮显示
        // 「LEDGER」/「APPROVAL+RESUME」，用户看到的是内部枚举。按策略给中文文案。
        String submitPolicy = render.get("submitPolicy") == null ? "" : String.valueOf(render.get("submitPolicy"));
        payload.put("submit_label", submitPolicy.contains("APPROVAL") ? "提交审批" : "提交");
        payload.put("reason", frame.get("reason"));
        payload.put("fields", render.get("fields"));
        payload.put("prefill", frame.get("prefill"));
        Map<String, Object> origin = new LinkedHashMap<>();
        origin.put("kind", "worker");
        origin.put("worker_id", workerId);
        origin.put("worker_name", workerName);
        payload.put("origin", origin);
        try {
            return objectMapper.writeValueAsString(payload);
        } catch (Exception e) {
            return errorNeedForm(code, "表单定义不存在: " + code, rawData);
        }
    }

    /** need_form 失败回退 payload：带 error（不挂起），并尽量透传原帧的 reason/prefill 供前端提示。 */
    private String errorNeedForm(String code, String message, String rawData) {
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("form_code", code);
        payload.put("error", message);
        try {
            Map<String, Object> frame = objectMapper.readValue(rawData, Map.class);
            payload.put("reason", frame.get("reason"));
            payload.put("prefill", frame.get("prefill"));
        } catch (Exception ignored) {
            // 原帧都解析不了就不透传，error 已足够说明
        }
        try {
            return objectMapper.writeValueAsString(payload);
        } catch (Exception e) {
            return "{\"form_code\":" + (code == null ? "null" : "\"" + code + "\"")
                    + ",\"error\":\"" + message + "\"}";
        }
    }

    /** 判断 need_form 的已补全 payload 是否处于「定义查不到」状态（带 error 键）。 */
    private boolean needFormHasError(String payload) {
        if (payload == null || payload.isBlank()) {
            return false;
        }
        try {
            Map<?, ?> m = objectMapper.readValue(payload, Map.class);
            return m.containsKey("error");
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * 取「数字人唯一启用的能力行」（恰好 1 条启用记录时返回它，否则 null），
     * 供确定性开表判据拿到 taskName / taskCode（判定只在后端这一处）。读库异常返回 null。
     */
    private WorkerCapability uniqueCapability(Long workerId) {
        if (workerId == null) {
            return null;
        }
        try {
            List<WorkerCapability> caps = workerCapabilityService.listByWorker(workerId);
            if (caps == null || caps.isEmpty()) {
                return null;
            }
            WorkerCapability found = null;
            for (WorkerCapability c : caps) {
                if (c.getEnabled() != null && c.getEnabled() == 0) {
                    continue;
                }
                if (c.getFormCode() == null || c.getFormCode().isBlank()) {
                    continue;
                }
                if (found != null) {
                    return null;            // 多于一条启用能力 → 不构成「唯一」
                }
                found = c;
            }
            return found;
        } catch (Exception e) {
            log.warn("读取数字人 {} 能力失败（确定性开表跳过）：{}", workerId, e.getMessage());
            return null;
        }
    }


    /**
     * 单表单数字人的确定性开表判据：用户原话点名了该任务 ⇒ 直接开表。
     * 纯函数、无模型参与，可单测。规则：
     *  - userText 为 null/blank → false
     *  - taskName 与 taskCode 都取不到（null/blank）→ false
     *  - 三者统一 trim() + 转小写；taskName 长度 < 2 时忽略它（避免单字任务名误命中）
     *  - 命中：userText 含 taskName，或（taskCode 非空且 userText 含 taskCode）→ true
     *  - 否则 false
     */
    static boolean shouldOpenSingleForm(String userText, String taskName, String taskCode) {
        if (userText == null || userText.isBlank()) {
            return false;
        }
        if ((taskName == null || taskName.isBlank()) && (taskCode == null || taskCode.isBlank())) {
            return false;
        }
        String u = userText.trim().toLowerCase(Locale.ROOT);
        String tn = taskName == null ? "" : taskName.trim().toLowerCase(Locale.ROOT);
        String tc = taskCode == null ? "" : taskCode.trim().toLowerCase(Locale.ROOT);
        if (tn.length() >= 2 && u.contains(tn)) {
            return true;
        }
        return !tc.isEmpty() && u.contains(tc);
    }

    /** 转交候选：一个「数字人 × 任务」绑定（taskName 用于中文命中，taskCode 用于码命中）。 */
    public record HandoffCandidate(Long workerId, String workerName, String taskName, String taskCode) {
    }

    /**
     * 转交决策：从 {@code fromWorkerId} 转交给 {@code toWorkerId}，承接同一句用户原话（question）。
     * {@code fromWorkerName} 留给调用方（持有 worker 表）回填；纯函数 {@link #matchHandoff} 拿不到。
     */
    public record HandoffDecision(Long toWorkerId, String toWorkerName, String taskName,
                                  Long fromWorkerId, String fromWorkerName, String question) {
    }

    /**
     * 越界建议：当前数字人干不了、但库里有个更合适的数字人 ⇒ 给前端一张可点的跳转卡。
     *
     * <p>与 {@link HandoffDecision} 的区别：那是**已经**改绑了会话（run 开始前按用户原话判定）；
     * 本 record 只是**建议**，不改任何状态 —— 用户点了才跳。之所以要分开：
     * 越界是模型读完上下文才知道的（用户原话里未必有任务名），不能在 run 开始前判定。</p>
     */
    public record WorkerSuggestion(Long workerId, String workerName, String taskName) {
    }

    /**
     * 「这活我干不了，建议换个数字人」的判定（**唯一判定点**，纯函数、可单测）。
     *
     * <p>为什么用**回答正文**而不是用户原话：越界是模型读完知识库、发现答非本职责后才承认的
     * （2026-11-06 实测截图：请假助手读了《策划书.docx》正文，最后说「超出我的请假办理职责范围；
     * 请改问文档解读数字员工」）。那一刻用户原话（「策划书里面说了什么」）里没有任何数字人任务名，
     * {@link #matchHandoff} 的 Tier A/B 都匹配不上 —— 这正是不该复用它的原因。</p>
     *
     * <p>规则：
     * <ol>
     *   <li>answer 空 / 候选空 / 当前数字人为 null ⇒ null（无建议）；</li>
     *   <li>正文未出现**越界话术**（超出职责 / 不负责 / 请改问…）⇒ null
     *       —— 正常回答里也可能提到别的数字人，不能一提到就给跳转；</li>
     *   <li>正文里点名了某个数字人（workerName 或 taskName）⇒ 取**名字最长**的那个
     *       （越具体越可能是它）；</li>
     *   <li>一个都没点名 ⇒ null。宁可不给按钮，也不要瞎猜一个人把用户送错。</li>
     * </ol>
     */
    /**
     * 正文是否明确「这事不归我管」（越界话术）。**纯函数**，独立出来是因为它有两个用处：
     * ① {@link #suggestWorker} 的前置闸；② 越界但没点名（或点名的人库里不存在）时，
     * 仍要给一张「去挑一位能办的数字人」的卡 —— 不能只剩一句办不了的话。
     */
    public static boolean isOutOfScope(String answer) {
        return answer != null && !answer.isBlank() && OUT_OF_SCOPE.matcher(answer).find();
    }

    public static WorkerSuggestion suggestWorker(String answer, Long currentWorkerId,
                                                 List<HandoffCandidate> candidates) {
        if (answer == null || answer.isBlank() || candidates == null || candidates.isEmpty()) {
            return null;
        }
        // 与 matchHandoff 同一道硬闸：没有「当前数字人」就无所谓「转给谁」。
        // 典型是用户直接选了专家 AI 或走默认通用助手 —— 那时给跳转等于把会话劫持给某个数字人。
        if (currentWorkerId == null) {
            return null;
        }
        if (!isOutOfScope(answer)) {
            return null;
        }
        WorkerSuggestion best = null;
        int bestLen = 0;
        for (HandoffCandidate c : candidates) {
            if (c.workerId() == null || Objects.equals(c.workerId(), currentWorkerId)) {
                continue;   // 自己永不作为"转给谁"的目标
            }
            int len = 0;
            if (c.workerName() != null && c.workerName().length() >= 2
                    && answer.contains(c.workerName())) {
                len = c.workerName().length();
            } else if (c.taskName() != null && c.taskName().length() >= 2
                    && answer.contains(c.taskName())) {
                len = c.taskName().length();
            }
            if (len > bestLen) {
                bestLen = len;
                best = new WorkerSuggestion(c.workerId(), c.workerName(), c.taskName());
            }
        }
        return best;
    }

    /**
     * 越界话术（只认「明确拒绝 + 指向别处」，避免把正常回答里的客气话误判）：
     * 超出/不属于/不在…职责(范围/权限)、不负责这件事、请改问/建议咨询、职责范围之外。
     */
    private static final java.util.regex.Pattern OUT_OF_SCOPE = java.util.regex.Pattern.compile(
            "(超出|不属于|不在)[^。；;\\n]{0,12}(职责|范围|权限)"
                    + "|不负责[^。；;\\n]{0,10}(这|该|此)"
                    + "|(请|建议|可以)(改问|咨询|联系|找)[^。；;\\n]{0,16}"
                    + "|职责范围之外|不在我的职责");

    /**
     * 会话内跨数字人转交判据（**唯一判定点**，纯函数、无 Spring 依赖、可单测）。
     *
     * <p><b>为什么有两级匹配</b>：库里任务名是**书面语**（如「费用报销申请」），用户说的是
     * **口语**（「我要报销差旅费」）。只做整词子串匹配时，后者永远匹配不上 —— 实测该场景
     * 不触发转交。故加一级「核心词重叠」弱匹配（Tier B），但加了四道闸防误跳：
     * 当前数字人也重叠则不转、必须唯一最高分、重叠片段不得是通用词、并列则放弃。</p>
     *
     * <p>规则：
     * <ol>
     *   <li>userText 为 null/blank 或 candidates 空/null → null（不转交）；</li>
     *   <li><b>Tier A（强匹配）</b>：候选 {@code taskName} 非空且长度>=2 且 userText 含 taskName，
     *       或 {@code taskCode} 非空且 userText 含 taskCode；</li>
     *   <li><b>当前数字人自己命中（A 或 B）→ 返回 null</b>（用户在当前职责内说话，最高优先级）；</li>
     *   <li><b>Tier A</b> 恰好命中一个其他 worker → 转交；命中 >=2 个（歧义）→ null；</li>
     *   <li>Tier A 一个都没命中时，才走 <b>Tier B</b>：把任务名剥掉通用词（申请/办理/助手…）得到核心词，
     *       与用户原话求「最长公共子串」；
     *       <ul>
     *         <li>片段长度 < 2、或片段本身是通用词 → 该候选不算命中；</li>
     *         <li>当前数字人的核心词也重叠 → 返回 null（不抢自己人的活）；</li>
     *         <li>取最高分：**唯一最高**才转交；并列（两个数字人一样像）→ null，宁可让模型按职责拒答；</li>
     *       </ul>
     *   </li>
     *   <li>question 即 userText（供前端展示原话）。</li>
     * </ol>
     */
    public static HandoffDecision matchHandoff(String userText, Long currentWorkerId,
                                               List<HandoffCandidate> candidates) {
        if (userText == null || userText.isBlank() || candidates == null || candidates.isEmpty()) {
            return null;
        }
        // ★ 无「当前数字人」⇒ 不转交。转交的语义是「从 A 换到 B」；会话没绑数字人时
        //   （典型是用户直接选了一位专家 AI，或走默认通用助手），命中任意一个数字人都
        //   不是「转交」而是「无端把专家会话劫持成某个数字人」——实测会让专家的领域
        //   问题突然弹出别人的业务表单。故此处硬闸：expert/无绑定会话一律不参与转交。
        if (currentWorkerId == null) {
            return null;
        }
        String u = userText.trim().toLowerCase(Locale.ROOT);

        // ---- Tier A：整词/码命中 ----
        boolean currentHit = false;
        java.util.Map<Long, HandoffCandidate> byWorker = new java.util.LinkedHashMap<>();
        for (HandoffCandidate c : candidates) {
            if (c.workerId() == null) {
                continue;
            }
            boolean hit = handoffHit(c, u);
            if (Objects.equals(c.workerId(), currentWorkerId)) {
                if (hit) {
                    currentHit = true;
                }
                continue; // 当前数字人永不作为转交目标
            }
            if (hit) {
                byWorker.put(c.workerId(), c);
            }
        }
        if (currentHit) {
            return null;
        }
        if (byWorker.size() == 1) {
            return decisionOf(byWorker.values().iterator().next(), currentWorkerId, userText);
        }
        if (byWorker.size() > 1) {
            return null; // 多个整词命中 ⇒ 歧义，不擅自换人
        }

        // ---- Tier B：核心词重叠（只在 Tier A 完全无命中时启用） ----
        int currentScore = 0;
        long bestScore = 0L;
        HandoffCandidate best = null;
        boolean tie = false;
        for (HandoffCandidate c : candidates) {
            if (c.workerId() == null) {
                continue;
            }
            String overlap = coreOverlap(u, c.taskName());
            int score = overlap.length();
            if (Objects.equals(c.workerId(), currentWorkerId)) {
                currentScore = Math.max(currentScore, score);
                continue;
            }
            if (score < 2) {
                continue;
            }
            if (score > bestScore) {
                bestScore = score;
                best = c;
                tie = false;
            } else if (score == bestScore) {
                tie = true; // 同分 ⇒ 无法判断像谁，放弃
            }
        }
        if (currentScore >= 2) {
            return null; // 当前数字人也能吃下这句话，不转交
        }
        if (best != null && !tie && bestScore >= 2) {
            return decisionOf(best, currentWorkerId, userText);
        }
        return null;
    }

    private static HandoffDecision decisionOf(HandoffCandidate target, Long currentWorkerId, String userText) {
        return new HandoffDecision(target.workerId(), target.workerName(), target.taskName(),
                currentWorkerId, null, userText);
    }

    /** 单候选命中判据（与 shouldOpenSingleForm 同口径：taskName 长度>=2 或 taskCode 命中）。 */
    private static boolean handoffHit(HandoffCandidate c, String u) {
        String tn = c.taskName() == null ? "" : c.taskName().trim().toLowerCase(Locale.ROOT);
        String tc = c.taskCode() == null ? "" : c.taskCode().trim().toLowerCase(Locale.ROOT);
        if (tn.length() >= 2 && u.contains(tn)) {
            return true;
        }
        return !tc.isEmpty() && u.contains(tc);
    }

    /**
     * 任务名里的**通用词**：单独重叠不代表任何业务归属，必须排除，否则「帮我办个申请」会乱跳。
     * 同时用于「剥尾」得到核心词（「费用报销申请」→「费用报销」）。
     */
    private static final java.util.Set<String> GENERIC_TASK_WORDS = java.util.Set.of(
            "申请", "办理", "审批", "流程", "助手", "数字人", "工作", "业务", "管理", "服务",
            "信息", "记录", "统计", "查询", "处理", "系统", "平台", "客服", "支持", "助手数字人",
            // ★ 2026-10-18 补：这些是「动作/载体」类尾缀，本身不含业务信息。缺了它们，
            //   Tier B 会靠两字后缀把任务判成「像」——实测 43 个数字人集体互转：
            //   「公文起草」↔「合同起草」重叠「起草」、「看板配置」→「门户布局配置」重叠「配置」，
            //   表单路由普查从 43 PASS 掉到 27 PASS。凡两字尾缀都不算业务重合。
            "配置", "起草", "设置", "填报", "登记", "录入", "借阅", "发起", "发布", "维护",
            "添加", "新建", "申诉", "报名", "上报", "下发", "提交", "生成", "导入", "导出");

    /** 剥掉结尾的通用词，得到任务核心词；剥完不足 2 字则原样返回（避免空串）。 */
    static String coreTaskName(String taskName) {
        if (taskName == null) {
            return "";
        }
        String t = taskName.trim().toLowerCase(Locale.ROOT);
        boolean changed = true;
        while (changed) {
            changed = false;
            for (String g : GENERIC_TASK_WORDS) {
                if (t.length() > g.length() && t.endsWith(g)) {
                    t = t.substring(0, t.length() - g.length());
                    changed = true;
                }
            }
        }
        return t.length() >= 2 ? t : taskName.trim().toLowerCase(Locale.ROOT);
    }

    /**
     * 用户原话与「任务核心词」的最长公共子串；片段本身是通用词（或长度<2）时返回空串。
     *
     * <p>用途仅限 Tier B 判「像不像」：如「我要报销差旅费」× 核心词「费用报销」⇒「报销」（2 字）。</p>
     */
    static String coreOverlap(String userTextLower, String taskName) {
        String core = coreTaskName(taskName);
        if (core.length() < 2 || userTextLower == null || userTextLower.length() < 2) {
            return "";
        }
        int bestLen = 0;
        int bestEnd = 0;
        int[] prev = new int[core.length() + 1];
        int[] cur = new int[core.length() + 1];
        for (int i = 1; i <= userTextLower.length(); i++) {
            char a = userTextLower.charAt(i - 1);
            for (int j = 1; j <= core.length(); j++) {
                if (a == core.charAt(j - 1)) {
                    cur[j] = prev[j - 1] + 1;
                    if (cur[j] > bestLen) {
                        bestLen = cur[j];
                        bestEnd = i;
                    }
                } else {
                    cur[j] = 0;
                }
            }
            int[] tmp = prev;
            prev = cur;
            cur = tmp;
            java.util.Arrays.fill(cur, 0);
        }
        if (bestLen < 2) {
            return "";
        }
        String fragment = userTextLower.substring(bestEnd - bestLen, bestEnd);
        return GENERIC_TASK_WORDS.contains(fragment) ? "" : fragment;
    }

    /**
     * 解析是否需要转交（同一会话内改绑数字人）。
     *
     * <p><b>当前数字人必须留在候选里</b>（2026-10-18 修）：{@link #matchHandoff} 的闸 #1 是
     * 「当前数字人自己也命中 ⇒ 不转」，这个判据要靠候选里的当前行才成立。此前这里
     * {@code continue} 排除了当前 worker ⇒ 闸 #1 结构上永不生效 ⇒ Tier B 把所有「带同一个
     * 尾缀」的任务都判成「像」，43 个数字人互转（公文起草↔合同起草、看板配置→门户布局配置），
     * 表单路由普查 43 PASS → 27 PASS。{@code matchHandoff} 内部本来就不会把当前 worker 当目标。
     *
     * <p>只取本租户启用中的数字人，按其 {@code worker_capability} 组装候选后
     * 调 {@link #matchHandoff}。整个解析包在 try/catch 内：任何异常都只记 warn 并返回 null，
     * <b>绝不打断对话主链</b>。无当前 worker / 无候选 / 命中 null 均返回 null。</p>
     */
    private HandoffDecision resolveHandoff(String text, ChatConversation conversation) {
        if (conversation == null || conversation.getWorkerId() == null) {
            return null;
        }
        try {
            return matchHandoff(text, conversation.getWorkerId(), candidatesOf(conversation.getTenantId()));
        } catch (Exception e) {
            log.warn("resolve handoff failed (no effect on conversation): {}", e.getMessage());
            return null;
        }
    }

    /**
     * 本租户「可承接任务」的数字人候选（任务名/编码来自 worker_capability）。
     *
     * <p>抽出来是因为两个判定点都要用它：run 前的转交（{@link #matchHandoff}）与
     * 流末的越界建议（{@link #suggestWorker}）。两边口径必须一致，否则会出现
     * 「能转过去的」和「建议你转过去的」是两批人。</p>
     */
    private List<HandoffCandidate> candidatesOf(Long tenantId) {
        List<AgentWorker> workers = workerMapper.selectList(new LambdaQueryWrapper<AgentWorker>()
                .eq(AgentWorker::getTenantId, tenantId)
                .ne(AgentWorker::getEnabled, 0));
        List<Long> ids = new ArrayList<>();
        java.util.Map<Long, AgentWorker> workerById = new java.util.LinkedHashMap<>();
        for (AgentWorker w : workers) {
            ids.add(w.getId());
            workerById.put(w.getId(), w);
        }
        if (ids.isEmpty()) {
            return List.of();
        }
        List<WorkerCapability> caps = workerCapabilityService.listByWorkers(ids);
        List<HandoffCandidate> candidates = new ArrayList<>();
        for (WorkerCapability cap : caps) {
            AgentWorker w = workerById.get(cap.getWorkerId());
            if (w == null) {
                continue;
            }
            candidates.add(new HandoffCandidate(cap.getWorkerId(), w.getName(),
                    cap.getTaskName(), cap.getTaskCode()));
        }
        return candidates;
    }

    /**
     * 流结束收口（FR-H3 输出侧内容审核）：
     *   · 回答全文未命中 → 正常落库（含 citations/tool_calls）
     *   · 命中违规词 → 中止应答：不落正文，落合规提示消息，run 置 FAILED，并向前端发 error 帧
     */
    private void completeRun(AgentRun run, SseEmitter emitter, AtomicReference<String> lastId,
                             StringBuilder assistant, AtomicReference<Usage> usageRef,
                             AtomicReference<StartedInfo> startedRef,
                             AtomicReference<List<Object>> citationsRef,
                             AtomicReference<List<Object>> toolCallsRef,
                             AtomicReference<String> failureRef,
                             AtomicReference<String> clarificationRef,
                             Long currentWorkerId) {
        // ask_user 暂停：本轮没有回答、没花词元、run 未终结——挂起等 /resume 回填。
        // 不落 assistant 消息、不发 run.completed、不计费（多轮澄清同理）。
        if (clarificationRef != null && clarificationRef.get() != null) {
            markWaitingInput(run);
            return;
        }
        // Agent 侧已宣告失败（模型未配置/上游报错等）：按 FAILED 收口，不落正文；
        // 但 token 若已花掉（跑完才失败、上游只回半截）必须照记（H7）。
        String failure = failureRef.get();
        if (failure != null && !failure.isBlank()) {
            log.warn("run {} ended with agent failure: {}", run.getRunId(), failure);
            billOnly(run, usageRef.get(), startedRef.get());
            markFailed(run, failure);
            return;
        }
        String content = assistant.toString();
        String hit = contentGuard.findHit(content);
        if (hit != null) {
            String tip = contentGuard.outputBlockMessage(hit);
            log.warn("run {} output blocked by content guard (hit={})", run.getRunId(), hit);
            safeSend(emitter, EVENT_ERROR, lastId.get(), blockedJson(tip));
            // 正文已经生成完才被拦下 ⇒ 上游 token 全额花掉，同样要记账（H7）
            billOnly(run, usageRef.get(), startedRef.get());
            finishBlocked(run, tip);
            return;
        }
        // 越界建议（2026-11-06）：模型在正文里承认「超出我的职责、请改问 XX 数字员工」时，
        // 把这句话变成一个**可点的跳转**。放在落库之前发，是为了让卡片随本轮回答一起出现；
        // 帧只是建议、不改绑会话（用户点了才跳，见 ConversationController#handoff）。
        suggestWorkerIfOutOfScope(run, emitter, lastId, content, currentWorkerId);
        finish(run, content, citationsRef.get(), toolCallsRef.get(), usageRef.get(), startedRef.get());
    }

    /**
     * 越界建议：判定见 {@link #suggestWorker}（纯函数）。任何异常都只记 warn ——
     * 建议是锦上添花，绝不能因为它让一条正常回答落不了库。
     */
    private void suggestWorkerIfOutOfScope(AgentRun run, SseEmitter emitter,
                                           AtomicReference<String> lastId,
                                           String content, Long currentWorkerId) {
        if (currentWorkerId == null || content == null || content.isBlank()) {
            return;
        }
        try {
            if (!isOutOfScope(content)) {
                return;   // 正常回答（哪怕顺嘴提到别的数字人）一律不加卡
            }
            WorkerSuggestion s = suggestWorker(content, currentWorkerId, candidatesOf(run.getTenantId()));
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("out_of_scope", true);
            if (s != null) {
                payload.put("to_worker_id", s.workerId());
                payload.put("to_worker_name", s.workerName());
                payload.put("task_name", s.taskName());
            }
            /* s == null 也发帧：正文说了「请改问 XX 数字员工」但那个名字在库里不存在
               （模型自己编的名字，2026-11-06 截图即此情形）或压根没点名 —— 那时给**挑人入口**，
               也不能只剩一句办不了的话。指错人比不给更糟，所以不猜。 */
            // 不带 question：前端就是这条消息的发起方，原话在它手里（多传一份反而可能不同步）。
            log.info("run {} 越界建议：worker {} → {}", run.getRunId(), currentWorkerId,
                    s == null ? "(未点名，给挑人入口)" : s.workerId() + "（" + s.taskName() + "）");
            safeSend(emitter, EVENT_SUGGEST_WORKER, lastId.get(),
                    objectMapper.writeValueAsString(payload));
        } catch (Exception e) {
            log.warn("suggest worker failed (no effect on answer): {}", e.getMessage());
        }
    }

    /** 输出命中：落合规提示 assistant 消息 + run 置 FAILED。 */
    private void finishBlocked(AgentRun run, String tip) {
        LocalDateTime endedAt = LocalDateTime.now();
        ChatMessage message = new ChatMessage();
        message.setTenantId(run.getTenantId());
        message.setConversationId(run.getConversationId());
        message.setRunId(run.getRunId());
        message.setRole(ChatMessage.ROLE_ASSISTANT);
        message.setContent(tip);
        message.setContentType("text");
        message.setStatus(ChatMessage.STATUS_FAILED);
        message.setSeq(nextSeq(run.getConversationId()));
        message.setCreatedAt(endedAt);
        message.setCreatedBy(run.getUserId());
        messageMapper.insert(message);
        markFailed(run, "输出命中内容安全策略");
    }

    private void finish(AgentRun run, String content, List<Object> citations, List<Object> toolCalls,
                        Usage usage, StartedInfo started) {
        LocalDateTime endedAt = LocalDateTime.now();
        if (content != null && !content.isBlank()) {
            // 幂等：同一 run 只落一条回答（并发双订阅时后到者跳过，避免重复消息与重复计数）
            Long existing = messageMapper.selectCount(new LambdaQueryWrapper<ChatMessage>()
                    .eq(ChatMessage::getRunId, run.getRunId())
                    .eq(ChatMessage::getRole, ChatMessage.ROLE_ASSISTANT)
                    .eq(ChatMessage::getStatus, ChatMessage.STATUS_OK));
            if (existing != null && existing > 0) {
                log.info("run {} already has assistant message, skip duplicate persist", run.getRunId());
                return;
            }
            ChatMessage message = new ChatMessage();
            message.setTenantId(run.getTenantId());
            message.setConversationId(run.getConversationId());
            message.setRunId(run.getRunId());
            message.setRole(ChatMessage.ROLE_ASSISTANT);
            message.setContent(content);
            message.setContentType("text");
            message.setCitations(citations == null ? List.of() : citations);
            message.setToolCalls(toolCalls == null ? List.of() : toolCalls);
            message.setStatus(ChatMessage.STATUS_OK);
            message.setSeq(nextSeq(run.getConversationId()));
            message.setCreatedAt(endedAt);
            message.setCreatedBy(run.getUserId());
            messageMapper.insert(message);
            conversationMapper.update(null,
                    new com.baomidou.mybatisplus.core.conditions.update.LambdaUpdateWrapper<ChatConversation>()
                            .eq(ChatConversation::getId, run.getConversationId())
                            .setSql("msg_count = COALESCE(msg_count, 0) + 1")
                            .set(ChatConversation::getLastMsgAt, endedAt));
            // 工具级审计：随回答一起落 agent_run_step（原先这张表**一行都没写过**，
            // 排查「模型传给企微的参数到底是什么」只能翻正文反推）。
            persistToolSteps(run, toolCalls);
        }
        Usage u = usage == null ? Usage.ZERO : usage;
        AgentRun patch = new AgentRun();
        patch.setId(run.getId());
        patch.setStatus(AgentRun.STATUS_SUCCEEDED);
        patch.setTokensIn(u.prompt());
        patch.setTokensOut(u.completion());
        patch.setEndedAt(endedAt);
        patch.setDurationMs(elapsedMillis(run.getStartedAt()));
        agentRunMapper.updateById(patch);

        // 词元计费：一次 run 只记一笔（run_id 唯一），失败不影响会话结果
        billOnly(run, u, started);
    }

    /**
     * 落一笔词元账（成功、失败两条收口路径共用）。
     *
     * <p><b>H7（2026-11-28）</b>：原来只有 SUCCEEDED 分支记账，注释还写着「失败不计费」。
     * 但「失败」发生在**模型已经跑完**之后（内容审核命中、收尾异常、上游只回了半截），
     * 上游 token 是真的花掉了 —— 不记账的结果是 {@code quota.used} 系统性偏低，
     * 平台实亏、用户看到的「已用」也比真实用量少。这里改成失败也记，用同一套口径。</p>
     *
     * <p>「零用量」直接跳过：模型未配置 / 401 秒失败这类情况根本没花 token，
     * 记一笔 0 会在账单里造出无数空行。</p>
     */
    private void billOnly(AgentRun run, Usage usage, StartedInfo started) {
        Usage u = usage == null ? Usage.ZERO : usage;
        if (u.prompt() <= 0 && u.completion() <= 0) {
            return;
        }
        // 归属取<b>run 启动时快照</b>的 charge_ctx（见 start）：
        //   · 被邀请同事用别人的账号 ⇒ bearer = 被邀请人、charge = 邀请者；
        //   · 公司账号 ⇒ charge = 0（公司池），并标注 company_charged = 1。
        // 取不到快照（历史 run / 未绑定账号）时按老口径记账：使用者即承担者、未标注。
        try {
            BillingService.ChargeContext charge = chargeContextOf(run);
            // 平台默认通道没有 charge_ctx 快照：用 run.started 的真实模型补一份「归属未标注、
            // 但模型身份明确」的上下文，否则单价只能走代码兜底，model_price 配置形同虚设。
            if (started != null && (charge == null || charge.providerKey() == null
                    || charge.providerKey().isBlank() || charge.modelName() == null)) {
                charge = new BillingService.ChargeContext(
                        charge == null ? null : charge.credentialId(),
                        charge == null ? run.getUserId() : charge.bearerUserId(),
                        charge == null ? run.getUserId() : charge.chargeUserId(),
                        charge == null ? null : charge.ownerType(),
                        charge != null && charge.providerKey() != null && !charge.providerKey().isBlank()
                                ? charge.providerKey() : started.providerKey(),
                        charge != null && charge.modelName() != null
                                ? charge.modelName() : started.model());
            }
            billingService.recordUsage(run.getRunId(), run.getTenantId(), run.getUserId(),
                    TokenLedger.BIZ_CHAT, conversationTitle(run.getConversationId()),
                    u.prompt(), u.completion(), u.cacheHit(), u.cacheMiss(), charge);
        } catch (Exception e) {
            log.warn("record token usage failed for run {}: {}", run.getRunId(), e.getMessage());
        }
    }

    /**
     * 从 user 消息的 context 快照里读回记账归属（2026-11-03，docs/71）。
     *
     * <p>为什么不把归属放在 {@link AgentRun} 上：那张表是「运行态」，
     * 而归属是<b>会话级</b>事实（同一会话每一轮都用同一个账号），
     * 放在消息快照里天然覆盖首发与续跑两条路径，不必给 agent_run 加列再迁移历史数据。</p>
     *
     * <p>返回 null = 未标注（历史 run / 未绑定账号），记账按老口径走，
     * {@code company_charged} 留 NULL —— 不编一个「个人自付」的假值。</p>
     */
    /**
     * 下发本轮使用的模型账号（2026-11-03，docs/71）。
     *
     * <p>账号 id 从 context 快照读（首发时由 start 写入，续跑沿用同一份），
     * 保证「首帧与续跑用同一个 Key」。</p>
     *
     * <p>解析失败时<b>不下发</b>该字段：agent 回落平台默认通道，对话仍能继续 ——
     * 账号问题由账号页暴露，不该由一条回答的失败来暴露。</p>
     */
    private void applyModelCredential(AgentRunRequest request, AgentRun run, AuthUser user,
                                      Map<String, Object> context) {
        Long credentialId = null;
        if (context != null) {
            credentialId = longOf(context.get("credential_id"));
        }
        if (credentialId == null || credentialId <= 0) {
            return;
        }
        try {
            ModelCredentialService.Resolved resolved = modelCredentialService.resolve(user, credentialId);
            if (resolved == null || resolved.apiKey() == null || resolved.apiKey().isBlank()) {
                log.warn("run {} credential {} has no usable api_key, fallback to platform default",
                        run.getRunId(), credentialId);
                return;
            }
            Map<String, Object> cred = new java.util.LinkedHashMap<>();
            cred.put("credentialId", resolved.credentialId());
            cred.put("providerKey", resolved.providerKey());
            cred.put("baseUrl", resolved.baseUrl());
            cred.put("model", resolved.model());
            cred.put("apiKey", resolved.apiKey());
            cred.put("ownerType", resolved.ownerType());
            cred.put("chargeUserId", resolved.chargeUserId());
            cred.put("companyCharged", resolved.companyCharged());
            // 采样/传输参数（2026-11-04，docs/72）：随凭证一起下发，agent 侧按
            // 「用户配置 > 平台配置 > 内置默认」回落；空值不发，避免把平台配置覆盖成 null
            putIfNotNull(cred, "temperature", resolved.temperature());
            putIfNotNull(cred, "topP", resolved.topP());
            putIfNotNull(cred, "maxTokens", resolved.maxTokens());
            putIfNotNull(cred, "maxContext", resolved.maxContext());
            putIfNotNull(cred, "presencePenalty", resolved.presencePenalty());
            putIfNotNull(cred, "frequencyPenalty", resolved.frequencyPenalty());
            putIfNotNull(cred, "timeoutSeconds", resolved.timeoutSeconds());
            putIfNotNull(cred, "retryAttempts", resolved.retryAttempts());
            putIfNotNull(cred, "streamEnabled", resolved.streamEnabled());
            request.setModelCredential(cred);
        } catch (BizException e) {
            // 订阅时账号已被撤销：不回放失败帧（回答已经产生了），只记日志，回落平台默认
            log.warn("run {} credential {} unavailable on subscribe: {}",
                    run.getRunId(), credentialId, e.getMessage());
        } catch (Exception e) {
            log.warn("apply model credential failed for run {}: {}", run.getRunId(), e.getMessage());
        }
    }

    private BillingService.ChargeContext chargeContextOf(AgentRun run) {
        try {
            ChatMessage userMessage = messageMapper.selectOne(new LambdaQueryWrapper<ChatMessage>()
                    .eq(ChatMessage::getRunId, run.getRunId())
                    .eq(ChatMessage::getRole, ChatMessage.ROLE_USER)
                    .last("limit 1"));
            if (userMessage == null || userMessage.getContextSnapshot() == null) {
                return null;
            }
            Object raw = userMessage.getContextSnapshot().get("charge_ctx");
            if (!(raw instanceof Map<?, ?> m)) {
                return null;
            }
            Long credentialId = longOf(m.get("credentialId"));
            Long bearer = longOf(m.get("bearerUserId"));
            Long charge = longOf(m.get("chargeUserId"));
            if (bearer == null && charge == null) {
                return null;
            }
            String ownerType = strOf(m.get("ownerType"));
            return new BillingService.ChargeContext(
                    credentialId,
                    bearer != null ? bearer : run.getUserId(),
                    charge != null ? charge : (bearer != null ? bearer : run.getUserId()),
                    ownerType,
                    strOf(m.get("providerKey")),
                    strOf(m.get("model")));
        } catch (Exception e) {
            // 记账归属读不到绝不能把计费整个跳掉（那会丢账），退化成未标注
            log.warn("read charge context failed for run {}: {}", run.getRunId(), e.getMessage());
            return null;
        }
    }

    /** 只把有值的参数放进下发体：空值代表「这一层没配」，交给下一层回落。 */
    private static void putIfNotNull(Map<String, Object> target, String key, Object value) {
        if (value != null) {
            target.put(key, value);
        }
    }

    private static Long longOf(Object o) {        if (o == null) {
            return null;
        }
        try {
            return Long.valueOf(String.valueOf(o).trim());
        } catch (RuntimeException e) {
            return null;
        }
    }

    private static String strOf(Object o) {
        if (o == null) {
            return null;
        }
        String v = String.valueOf(o).trim();
        return v.isEmpty() ? null : v;
    }

    /**
     * 解析本轮使用的模型账号（2026-11-03，docs/71 §6）。
     *
     * <p>显式指定却不可用 ⇒ <b>抛错，不静默降级</b>：悄悄换成平台 Key 跑，
     * 账单会挂到公司头上，而用户以为自己用的是自己的账号，这比报错更糟。
     * 只有「没指定」才走自动顺序（自己 → 公司 → 平台默认）。</p>
     */
    private ModelCredentialService.Resolved resolveCredential(AuthUser user, Long credentialId) {
        return resolveCredential(user, credentialId, null);
    }

    /**
     * 「自动/默认」不是真实的 provider key。
     *
     * <p>老前端与历史会话里存过字符串 {@code "default"}，若原样透传给 Agent，
     * 它会打一条「unknown model_ref 'default', fallback to default 'xxx'」的 WARNING ——
     * 行为没错但日志像在报警，排查时极易误判成「配置错了」。这里统一归一成 null
     * （= 不点名，走平台默认），也让「是否显式选了模型」的判断只需判空。</p>
     */
    private static String normalizeModelRef(String modelRef) {
        if (modelRef == null) {
            return null;
        }
        String t = modelRef.trim();
        if (t.isEmpty() || "default".equalsIgnoreCase(t) || "auto".equalsIgnoreCase(t)) {
            return null;
        }
        return t;
    }

    /**
     * 平台模型闸门（2026-12-05 用户要求）：管理端删掉 / 停用的模型，用户端不能再调用。
     *
     * <p>删除后 {@code push()} 可能失败（agent 离线），agent 内存里仍留着那个 provider；
     * 而且 agent 遇到 unknown model_ref 会<b>静默回落默认模型</b>。两者叠加的结果是
     * 「管理端已经删了，用户端还在用，甚至用的其实是另一个模型」。
     * 库是唯一事实源，这里按 {@code model_config} 判定：不在库里 / 已停用 ⇒ 明确报错，
     * 不静默降级（与「显式指定却不可用就抛错」同一口径）。</p>
     *
     * <p>查库自身失败时<b>放行</b>：闸门是防「删了还能用」，不该因为一次数据库抖动
     * 把所有人的对话打死；agent 侧仍按自己的注册表处理。</p>
     */
    private void requirePlatformModelUsable(String modelRef) {
        String key = normalizeModelRef(modelRef);
        if (key == null) {
            return;                       // 没点名 = 走平台默认，不受此闸门约束
        }
        java.util.List<java.util.Map<String, Object>> rows;
        try {
            rows = modelGateJdbc.queryForList(
                    "SELECT enabled FROM model_config WHERE provider_key = ? LIMIT 1", key);
        } catch (Exception e) {
            log.warn("平台模型闸门查库失败（本次放行）ref={}：{}", key, e.getMessage());
            return;
        }
        if (rows.isEmpty()) {
            throw BizException.badRequest("所选模型已被管理员删除，请在顶部重新选择模型");
        }
        Object raw = rows.get(0).get("enabled");
        boolean on = raw instanceof Boolean b ? b
                : (raw instanceof Number n && n.intValue() == 1);
        if (!on) {
            throw BizException.badRequest("所选模型已被管理员停用，请在顶部重新选择模型");
        }
    }

    /**
     * 解析本轮使用的模型账号（2026-11-03，docs/71 §6；2026-11-04 补 modelRef 语义）。
     *
     * <p>显式指定却不可用 ⇒ <b>抛错，不静默降级</b>：悄悄换成平台 Key 跑，
     * 账单会挂到公司头上，而用户以为自己用的是自己的账号，这比报错更糟。
     * 只有「没指定」才走自动顺序（自己 → 公司 → 平台默认）。</p>
     *
     * <p><b>modelRef 优先级</b>：用户端顶部选了「平台模型」（如 deepseek/reasoner），
     * 说明这一轮就是要用平台配的那条通道，此时不能再 autoResolve 到本人账号 ——
     * 否则账号里填的 base_url/model 会把用户刚选的模型覆盖掉（界面上选了 A 实际跑 B）。</p>
     */
    private ModelCredentialService.Resolved resolveCredential(AuthUser user, Long credentialId, String modelRef) {
        try {
            if (credentialId != null && credentialId > 0) {
                return modelCredentialService.resolve(user, credentialId);
            }
            if (normalizeModelRef(modelRef) != null) {
                // 显式选了平台模型：不使用个人/公司账号，直接走平台通道
                return null;
            }
            return modelCredentialService.autoResolve(user);
        } catch (BizException e) {
            throw e;   // 明确的「无权限 / 已撤销 / 已停用」，原样抛给用户看
        } catch (Exception e) {
            // 账号表不存在 / 解密失败等环境问题：绝不让它把对话打死
            log.warn("解析模型账号失败，回落平台默认通道：{}", e.getMessage());
            return null;
        }
    }

    // ---------- 工具级审计（agent_run_step） ----------

    /** 入参里要整值抹掉的键（凭据类）。其余照录 —— 审计的价值就在于能看真实的 chat_id / 群名。 */
    private static final java.util.Set<String> SECRET_ARG_KEYS = java.util.Set.of(
            "password", "token", "accesstoken", "authorization", "cookie", "secret",
            "clientsecret", "apikey");

    /**
     * 把一次 run 的 `tool_calls` 逐条落成 `agent_run_step`。
     *
     * <p>形状来自 agent 的 `tool_calls_log`：`[{name, arguments, ok, digest}]`。
     * 这张表在 V1 就建好了却**从来没有写入方**（`select count(*)` 恒为 0），
     * 导致 2026-11-02 排查「企微回 40073 非法的 chat_id」时，无法回答
     * 「模型这一轮到底把什么值当 chat_id 传了进去」，只能靠会话正文反推。</p>
     *
     * <p>审计是**旁路**：任何异常只告警，绝不影响回答落库。</p>
     */
    private void persistToolSteps(AgentRun run, List<Object> toolCalls) {
        if (toolCalls == null || toolCalls.isEmpty()) {
            return;
        }
        int seq = 0;
        for (Object o : toolCalls) {
            if (!(o instanceof Map<?, ?> m)) {
                continue;
            }
            Object name = m.get("name");
            if (name == null || String.valueOf(name).isBlank()) {
                continue;
            }
            try {
                AgentRunStep step = new AgentRunStep();
                step.setTenantId(run.getTenantId());
                step.setRunId(run.getRunId());
                step.setStepSeq(++seq);
                step.setStepType("tool");
                step.setToolCode(truncate(String.valueOf(name), 64));
                step.setInputMasked(maskArgs(m.get("arguments")));
                Object digest = m.get("digest");
                step.setOutputDigest(truncate(digest == null ? "" : String.valueOf(digest), 128));
                step.setStatus(Boolean.FALSE.equals(m.get("ok")) ? "FAILED" : "OK");
                step.setCreatedAt(LocalDateTime.now());
                step.setCreatedBy(run.getUserId());
                runStepMapper.insert(step);
            } catch (Exception e) {
                log.warn("persist tool step failed for run {} tool {}: {}",
                        run.getRunId(), name, e.getMessage());
            }
        }
    }

    /** 入参打码：凭据键整值抹掉，超长字符串截断，最多保留 30 个键。 */
    private static Map<String, Object> maskArgs(Object args) {
        if (!(args instanceof Map<?, ?> raw) || raw.isEmpty()) {
            return null;
        }
        Map<String, Object> out = new LinkedHashMap<>();
        int kept = 0;
        for (Map.Entry<?, ?> e : raw.entrySet()) {
            if (kept++ >= 30) {
                break;
            }
            String key = String.valueOf(e.getKey());
            Object value = e.getValue();
            if (SECRET_ARG_KEYS.contains(key.toLowerCase(Locale.ROOT))) {
                out.put(key, "***");
            } else if (value instanceof String s && s.length() > 200) {
                out.put(key, truncate(s, 200));
            } else {
                out.put(key, value);
            }
        }
        return out;
    }

    /** 截断到列宽上限（超长就砍尾并加省略号，不做静默丢弃）。 */
    private static String truncate(String s, int max) {
        if (s == null) {
            return null;
        }
        return s.length() <= max ? s : s.substring(0, Math.max(0, max - 1)) + "…";
    }

    /** 账单标题取会话标题（前端建会话时形如「政策咨询专家 · 会话」）。 */
    private String conversationTitle(Long conversationId) {
        ChatConversation conversation = conversationId == null ? null : conversationMapper.selectById(conversationId);
        return conversation == null ? "会话" : displayTitle(conversation);
    }

    private static String displayTitle(ChatConversation conversation) {
        String title = conversation.getTitle();
        if (title == null || title.isBlank()) {
            return "会话";
        }
        return title.replace(" · 会话", "").trim();
    }

    /** 自动标题的字数上限（手机「最近」列表一行放得下，超出补省略号）。 */
    static final int TITLE_MAX = 30;

    /**
     * 把用户第一句问题浓缩成会话标题（「用户的问题总结」，V108）。
     *
     * <p>只做<b>确定性</b>清洗，不调模型：① 折叠换行与连续空白；② 去掉「帮我/麻烦你」这类
     * 口语前缀（标题要的是问题本身）；③ 按<b>码点</b>截断到 {@link #TITLE_MAX} 并补省略号。</p>
     *
     * <p>为什么不调模型：标题要在第一轮就出现在「最近」列表里，等一次模型调用意味着
     * 刚建的会话几秒内还叫「新会话」；而标题只需「看得出在问什么」，30 字足够。</p>
     */
    static String summarizeQuestion(String text) {
        if (text == null) {
            return null;
        }
        String t = text.replaceAll("\\s+", " ").trim();
        // 口语前缀与 agent 侧 _ASK_PREFIX 同口径（长词在前，否则「替我」会吃掉「替我看看」）
        t = t.replaceAll("^(?:你好|您好|hi|hello|请帮我|麻烦你|帮我看看|帮我|麻烦|请|给我|替我看看|替我"
                + "|我想问一下|我想问|我想|我要)+[\\s，,。.：:、!！?？]*", "");
        t = t.trim();
        if (t.isEmpty()) {
            return null;
        }
        // 按码点截断：substring 按 char 切会把 emoji 切成半个代理对，存库后就是乱码
        if (t.codePointCount(0, t.length()) <= TITLE_MAX) {
            return t;
        }
        return t.substring(0, t.offsetByCodePoints(0, TITLE_MAX)) + "…";
    }

    private void markFailed(AgentRun run, String message) {
        AgentRun patch = new AgentRun();
        patch.setId(run.getId());
        patch.setStatus(AgentRun.STATUS_FAILED);
        patch.setError(message == null ? "unknown" : (message.length() > 500 ? message.substring(0, 500) : message));
        patch.setEndedAt(LocalDateTime.now());
        patch.setDurationMs(elapsedMillis(run.getStartedAt()));
        agentRunMapper.updateById(patch);
    }

    /**
     * 客户端断连兜底：把仍处于 RUNNING 的 run 收口成 CANCELLED。
     *
     * <p>为什么需要：H5 用 {@code fetch + ReadableStream} 读 SSE（不能带 Authorization 头，
     * 所以用不了 EventSource），**不会自动重连**。用户刷新页面 / 关掉标签 / 切网时，
     * 连接直接断开，agent 侧的流被 dispose，`completeRun` 永远不会执行 ——
     * run 就永远停在 RUNNING，AI 回答也不落库，历史记录里只剩用户那一句提问。</p>
     *
     * <p><b>必须带 {@code status = RUNNING} 条件</b>：`emitter.complete()` 也会触发
     * onCompletion，此时 completeRun 已写好 SUCCEEDED/WAITING_INPUT，
     * 无条件更新会把正常的 run 误标成取消。</p>
     */
    private void markInterruptedIfRunning(AgentRun run) {
        if (run == null || run.getId() == null) {
            return;
        }
        try {
            AgentRun patch = new AgentRun();
            patch.setStatus(AgentRun.STATUS_CANCELLED);
            patch.setError("CLIENT_DISCONNECTED: 客户端中途断开，本轮未生成回答");
            patch.setEndedAt(LocalDateTime.now());
            patch.setDurationMs(elapsedMillis(run.getStartedAt()));
            int updated = agentRunMapper.update(patch,
                    new com.baomidou.mybatisplus.core.conditions.update.LambdaUpdateWrapper<AgentRun>()
                            .eq(AgentRun::getId, run.getId())
                            .eq(AgentRun::getStatus, AgentRun.STATUS_RUNNING));
            if (updated > 0) {
                log.warn("run {} 客户端中途断开，已置 CANCELLED（避免永远停在 RUNNING）", run.getRunId());
            }
        } catch (Exception e) {
            // 兜底失败绝不能影响连接清理
            log.warn("run {} 中断兜底失败：{}", run == null ? null : run.getRunId(), e.getMessage());
        }
    }

    /**
     * ask_user 暂停：把 run 置 WAITING_INPUT 挂起。
     * 有意不写 endedAt/durationMs——本轮尚未结束，resume 后仍是同一条 run（同一条 agent_run 记录）。
     * MyBatis-Plus updateById 默认 FieldStrategy.NOT_NULL，null 字段不参与 SET，
     * 故不写 endedAt 不会被清空（不要用 UpdateWrapper.set(null)）。
     */
    private void markWaitingInput(AgentRun run) {
        AgentRun patch = new AgentRun();
        patch.setId(run.getId());
        patch.setStatus(AgentRun.STATUS_WAITING_INPUT);
        agentRunMapper.updateById(patch);
    }

    private long nextSeq(Long conversationId) {
        ChatMessage last = messageMapper.selectOne(new LambdaQueryWrapper<ChatMessage>()
                .eq(ChatMessage::getConversationId, conversationId)
                .orderByDesc(ChatMessage::getSeq)
                .last("limit 1"));
        return last == null || last.getSeq() == null ? 1L : last.getSeq() + 1;
    }

    private long elapsedMillis(LocalDateTime startedAt) {
        if (startedAt == null) {
            return 0L;
        }
        return Duration.between(startedAt, LocalDateTime.now()).toMillis();
    }

    private void safeSend(SseEmitter emitter, String name, String id, String data) {
        try {
            emitter.send(SseEmitter.event().id(id).name(name).data(data));
        } catch (Exception e) {
            log.debug("send sse event {} failed: {}", name, e.getMessage());
        }
    }

    private String errorJson(Throwable error) {
        try {
            return objectMapper.writeValueAsString(Map.of(
                    "code", "AGENT_STREAM_ERROR",
                    "message", String.valueOf(error.getMessage()),
                    "retryable", true));
        } catch (Exception e) {
            return "{\"code\":\"AGENT_STREAM_ERROR\",\"message\":\"agent stream error\",\"retryable\":true}";
        }
    }

    /** 输出内容被内容安全策略拦截时下发的 error 帧。 */
    private String blockedJson(String tip) {
        try {
            return objectMapper.writeValueAsString(Map.of(
                    "code", "CONTENT_BLOCKED",
                    "message", tip,
                    "retryable", false));
        } catch (Exception e) {
            return "{\"code\":\"CONTENT_BLOCKED\",\"message\":\"content blocked\",\"retryable\":false}";
        }
    }

    /** FR-D6 审批卡点演示：输出涉及对外发布场景时下发的卡片事件。 */
    private String approvalCardJson(String scenario) {
        try {
            return objectMapper.writeValueAsString(Map.of(
                    "title", "对外发布审批",
                    "bizType", "doc_publish",
                    "scenario", scenario,
                    "reason", "回答内容涉及对外发布场景，需按合规流程提交审批"));
        } catch (Exception e) {
            return "{\"title\":\"对外发布审批\",\"bizType\":\"doc_publish\"}";
        }
    }

    /** 从 SSE data 中读取数组字段（citations / tool_calls），异常返回空列表。 */
    private List<Object> readListField(String data, String field) {
        if (data == null || data.isBlank()) {
            return List.of();
        }
        try {
            Map<?, ?> map = objectMapper.readValue(data, Map.class);
            Object value = map.get(field);
            if (value instanceof List<?> list) {
                return new java.util.ArrayList<>(list);
            }
            return List.of();
        } catch (Exception e) {
            log.debug("unable to read list field {} from sse data", field);
            return List.of();
        }
    }

    private String readField(String data, String field) {
        if (data == null || data.isBlank()) {
            return null;
        }
        try {
            Map<?, ?> map = objectMapper.readValue(data, Map.class);
            Object value = map.get(field);
            return value == null ? null : String.valueOf(value);
        } catch (Exception e) {
            log.debug("unable to parse sse data as json: {}", data);
            return null;
        }
    }

    /** 词元用量快照：SSE 帧中的 usage，含官方返回的缓存命中/未命中字段。 */
    private record Usage(int prompt, int completion, int cacheHit, int cacheMiss) {

        static final Usage ZERO = new Usage(0, 0, 0, 0);
    }

    /** run.started 的真实模型身份：平台默认通道也要按实际模型查单价。 */
    private record StartedInfo(String providerKey, String model) {
    }

    /** 从 SSE data 中读取用量，兼容 {usage:{}} 与 {data:{usage:{}}} 两种形态。 */
    private Usage readUsage(String data) {
        if (data == null || data.isBlank()) {
            return Usage.ZERO;
        }
        try {
            Map<?, ?> map = objectMapper.readValue(data, Map.class);
            Map<?, ?> usage = firstUsage(map);
            if (usage == null) {
                return Usage.ZERO;
            }
            return new Usage(toInt(usage.get("prompt_tokens"), usage.get("input_tokens")),
                    toInt(usage.get("completion_tokens"), usage.get("output_tokens")),
                    toInt(usage.get("prompt_cache_hit_tokens"), usage.get("cache_hit_tokens")),
                    toInt(usage.get("prompt_cache_miss_tokens"), usage.get("cache_miss_tokens")));
        } catch (Exception e) {
            log.debug("unable to read usage from sse data: {}", data);
            return Usage.ZERO;
        }
    }

    /** 解析 run.started 的 model / gateway_key，供记账按实际模型解析单价。 */
    private StartedInfo readStartedInfo(String data) {
        if (data == null || data.isBlank()) {
            return null;
        }
        try {
            Map<?, ?> map = objectMapper.readValue(data, Map.class);
            return new StartedInfo(strOf(map.get("gateway_key")), strOf(map.get("model")));
        } catch (Exception e) {
            log.debug("unable to read run.started model: {}", data);
            return null;
        }
    }

    private Map<?, ?> firstUsage(Map<?, ?> map) {
        if (map.get("usage") instanceof Map<?, ?> direct) {
            return direct;
        }
        if (map.get("data") instanceof Map<?, ?> nested && nested.get("usage") instanceof Map<?, ?> inner) {
            return inner;
        }
        return null;
    }

    private static int toInt(Object... candidates) {
        for (Object value : candidates) {
            if (value instanceof Number number) {
                return Math.max(0, number.intValue());
            }
            if (value instanceof String text && !text.isBlank()) {
                try {
                    return Math.max(0, Integer.parseInt(text.trim()));
                } catch (NumberFormatException ignored) {
                    // 继续尝试下一个候选键
                }
            }
        }
        return 0;
    }

    private static String newRunId() {
        String random = String.format("%06d", new Random().nextInt(1_000_000));
        return "run_" + LocalDateTime.now().format(RUN_ID_TS) + "_" + random;
    }
}
