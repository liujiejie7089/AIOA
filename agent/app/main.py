"""FastAPI 应用：路由挂载、健康检查、SSE 运行接口、全局异常。"""
from __future__ import annotations

import inspect
import json
import logging
import os
import threading

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse

# AI 能力统一由 aios_ai 提供（依赖方向：app -> aios_ai，单向）。
# 本文件只承担 HTTP 接入职责：路由挂载、SSE 帧化、异常信封。
from aios_ai import cancellation
from aios_ai import entry as runtime
from aios_ai import errors
from aios_ai.config import settings
from aios_ai.contracts import CompleteRequest, ResumeRequest, RunRequest, SseEvent, TaskPlanRequest
from aios_ai.events import to_frame
from aios_ai.guard import GuardError
from aios_ai.llm import resilience
from aios_ai.runtimes import multi_task
from aios_ai.speech import engine as asr_engine
from aios_ai.speech.router import router as asr_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("aios.agent")

app = FastAPI(title="AIOS Agent", version="0.1.0", description="AIOS Python agent service (M1, echo mode)")
app.include_router(asr_router)


@app.middleware("http")
async def _require_service_jwt(request: Request, call_next):
    """`/internal/v1/*` 强制校验服务间令牌（2026-10-18 补上，此前**零鉴权**）。

    为什么放在中间件而不是逐路由加依赖：这些端点有 10 个且还会增加，
    逐路由加必然漏；放在路径前缀上，**新增的内部端点自动受保护**。

    为什么必须校验：`/internal/v1/models/apply` 能把模型密钥热加载进进程，
    `/internal/v1/runs` 会消耗额度并执行工具 —— 同网段任何进程都能调。
    令牌由 Java `ServiceTokenProvider` 签发（HS256，`svc` claim，5min），
    本侧用同一密钥按同一口径验（`aios_ai/security/service_jwt.py`）。

    失败一律 401 且**不回显具体原因**（过期/签名错/claims 非法对外不可区分）。
    """
    path = request.url.path
    if not path.startswith("/internal/v1/"):
        return await call_next(request)
    from aios_ai.security.service_jwt import ServiceTokenError, bearer_value, verify

    token = bearer_value(request.headers.get("Authorization"))
    try:
        svc = verify(token, settings.service_jwt_secret)
    except ServiceTokenError as exc:
        logger.warning("internal api rejected path=%s reason=%s", path, exc)
        return JSONResponse(
            {"code": "UNAUTHORIZED_SERVICE", "message": "服务间令牌缺失或无效", "retryable": False},
            status_code=401,
        )
    request.state.service = svc
    return await call_next(request)


@app.on_event("startup")
def _log_service_jwt() -> None:
    """启动时打印服务间密钥指纹（只打 8 位 sha256，不泄漏密钥本身）。

    为什么值得单独一行日志：两端密钥不一致的症状是「全部 /internal/v1/* 401」，
    看起来像 agent 挂了或 Java 没带票，实际只是编排里变量名/取值不同。
    有了指纹就能直接和 Java 侧 `ServiceJwtProperties` 的值对比，不必逐层抓包。
    """
    import hashlib

    from aios_ai.security.service_jwt import DEV_SECRET

    secret = settings.service_jwt_secret or ""
    fingerprint = hashlib.sha256(secret.encode("utf-8")).hexdigest()[:8] if secret else "<empty>"
    logger.info(
        "service jwt ready: fingerprint=%s dev_placeholder=%s",
        fingerprint,
        secret == DEV_SECRET,
    )


@app.on_event("startup")
def _log_boot_model() -> None:
    """启动时打印「此刻生效的默认模型」及其来源。

    为什么值得单独一行：管理端推送会覆盖默认模型，但**刚启动、还没推送**的那几秒用的是
    `.env` 的 MODEL_DEFAULT。2026-11-04 用户现场「我配的是 deepseek，怎么跑了 minimax」
    就是因为 `.env` 里写死了 `MODEL_DEFAULT=minimax`，而日志里没有任何一行能看出来。
    """
    from aios_ai.llm import current_default_key, default_key_source

    logger.info(
        "model default at boot: %s (source=%s)",
        current_default_key(),
        default_key_source(),
    )


@app.on_event("startup")
def _warm_asr() -> None:
    """后台预热 ASR 模型：不阻塞启动；加载失败只记日志，真正不可用时接口回 503。"""
    threading.Thread(target=asr_engine.warmup, name="asr-warmup", daemon=True).start()


@app.on_event("startup")
async def _setup_hitl() -> None:
    """HITL 开启时建好挂起态存储（本地内存 / 生产 Redis），并让图按「带 checkpointer」重编译。

    必须在任何 run 之前完成：图是带 lru_cache 的单例，若先跑了无 checkpointer 的版本，
    之后 setup 也来不及 —— 故这里 setup 后立刻 reset 掉已编译的图。
    """
    if not settings.agent_hitl:
        # 关掉 HITL 不只是「少个澄清卡」：ask_user / request_form 两个工具根本不进工具表，
        # 于是数字人「只会写字面步骤、永远不弹自定义表单」。生产编排默认已置 true，
        # 这里把它喊出来，避免「本地修了、镜像里是 false」再排查一次。
        logger.warning(
            "HITL disabled (AIOS_HITL != true): ask_user / request_form 不会进模型工具表，"
            "数字人将无法弹澄清卡与自定义表单"
        )
        return
    from aios_ai.graph import builder, checkpoint

    await checkpoint.setup()
    builder.reset()
    logger.info("HITL enabled: checkpoint kind=%s", checkpoint.kind())
    if checkpoint.kind() == "memory":
        # B-2（审计遗留）：内存版挂起态随进程消失 —— 用户提交表单/澄清后若赶上重启，
        # /resume 找不到断点，表现为「表单提交了但 AI 不再回话」。生产必须配 Redis(Stack)。
        logger.warning(
            "HITL checkpoint = memory：挂起态只存在本进程内存，重启后 /resume 取不到断点。"
            "生产请配 AIOS_CHECKPOINT_URL=redis://…（Redis Stack）"
        )


@app.on_event("startup")
async def _pull_model_config() -> None:
    """启动时主动向 Java 拉一次模型配置（不能只等 Java 推）。

    为什么必须有这一步（2026-12-05 真机实测）：模型配置一直是 Java **推**给 agent，
    agent 自己不会来要。实测 agent 22:27:11 启动、Java 22:27:34 才推 —— 这 23 秒窗口里
    的所有请求都跑在 agent/.env 的默认值上（DEEPSEEK_MODEL=deepseek-chat），
    直接后果是「深度思考」拿不到 reasoning_content、管理端配的模型名不生效。
    生产上 agent 崩溃自愈 / 滚动重启 / Java 侧没有触发推送时同样会踩到。

    ★ 2026-12-09：**改成后台重试，且不阻塞启动**。
      `start-all.sh` 是**并行**起 Java 和 agent 的：Java 要 ~20s 才 Started，
      agent 3s 就 Uvicorn running 了 ⇒ 启动那一刻拉取必然
      `All connection attempts failed`。而 Java **不会**主动补推（只在管理端保存时推），
      于是 agent 永久沿用 .env 默认值 —— 真机后果：.env 里 `MODEL_DEFAULT=deepseek`
      （余额已耗尽），全站每轮 402，而管理端配的 dashscope 明明可用。
      两条约束一起决定了实现方式：
        · 必须重试（否则并行启动必失败，且没有第二次机会）；
        · 不能 await（否则 health 要等 ~20s，Java 自己的启动探活会超时）。
      故丢进 create_task，服务立即可用，配置稍后到位。
    """
    import asyncio

    asyncio.create_task(_pull_model_config_with_retry())


async def _pull_model_config_with_retry(attempts: int = 8, delay: float = 5.0) -> None:
    """后台重试拉取模型配置；任意一次成功即返回。全部失败才认命（等 Java 推送）。

    窗口必须**明显长于 Java 的启动时间**：本地实测 Java 从进程启动到
    `Started AiosBootApplication` 约 20s，容器冷启动更久。
    attempts×delay = 8×5 = 35s，留出余量；再长就没意义了（真起不来就该看日志）。
    """
    import asyncio

    for i in range(attempts):
        if await _pull_model_config_once():
            return
        if i < attempts - 1:
            logger.info("模型配置拉取未成功，%.0fs 后重试（第 %d/%d 次）", delay, i + 2, attempts)
            await asyncio.sleep(delay)
    logger.warning("模型配置拉取 %d 次均失败：本轮沿用 env 默认值，等 Java 推送", attempts)


async def _pull_model_config_once() -> bool:
    """拉一次并应用；返回是否成功应用（失败原因已记日志）。"""
    import httpx

    from aios_ai.llm import apply_overrides
    from aios_ai.security.service_jwt import issue

    base = (settings.aios_server_base_url or "").rstrip("/")
    if not base:
        logger.info("model config pull skipped: AIOS_SERVER_BASE_URL 未配置")
        return False
    url = f"{base}/internal/models/agent-payload"
    try:
        token = issue("agent", settings.service_jwt_secret)
    except Exception as exc:  # noqa: BLE001
        logger.warning("model config pull skipped: 服务令牌签发失败：%s", exc)
        return False
    try:
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        if resp.status_code != 200:
            logger.warning("model config pull failed: status=%s（沿用 env 默认值，等 Java 推送）",
                           resp.status_code)
            return False
        body = resp.json()
        # Java 用统一信封：data 为 null 表示本次不可下发（有 Key 解密失败）。
        # **绝不能把 null 当成「空配置」应用** —— apply 是全量替换，等于删光所有模型。
        data = body.get("data")
        if not isinstance(data, dict):
            logger.warning("model config pull: 服务端本次不可下发（data=%s），沿用 env 默认值",
                           type(data).__name__)
            return False
        models = data.get("models")
        if not isinstance(models, list) or not models:
            logger.warning("model config pull: 返回的模型列表为空，放弃应用（避免删光模型）")
            return False
        report = apply_overrides(models, data.get("default"))
        logger.info("model config pulled from server at startup (%d entries, %d rejected, default=%s)",
                    report.get("applied", 0), len(report.get("rejected") or []),
                    report.get("default"))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("model config pull failed: %s（沿用 env 默认值，等 Java 推送）", exc)
        return False


@app.on_event("startup")
async def _log_mcp_hub_switch() -> None:
    """启动即喊出 MCP 网关开关状态。

    2026-12-06 真机事故：agent 用「裸 uvicorn 命令」重启时漏了 ``AIOS_MCP_HUB=true``，
    于是**整轮对话一个连接器工具都没有**，用户侧表现为「非遗数据源本次未开通」——
    而 Java 侧授权、hub、manifest 全是好的，排查时完全看不出是 agent 少了个环境变量。
    默认值是 false（不接网关就不该产生任何外部依赖），所以这里必须显式告警，
    不能让「开关没开」伪装成「连接器没授权」。
    """
    if settings.mcp_hub_enabled:
        logger.info("MCP 网关已启用（AIOS_MCP_HUB=true）：本轮会请求 /api/v1/mcp/manifest 注入连接器工具")
    else:
        logger.warning(
            "MCP 网关未启用（AIOS_MCP_HUB 未设或为 false）：本进程**不会**请求 manifest、"
            "不会注入任何 mcp__* 连接器工具 —— 用户侧会看到「非遗数据源未开通」。"
            "本地起 agent 请用 bash start-all.sh，或手动加 AIOS_MCP_HUB=true"
        )


@app.on_event("shutdown")
async def _close_hitl() -> None:
    """关闭挂起态存储连接（未启用 HITL 时是空操作）。"""
    from aios_ai.graph import checkpoint

    await checkpoint.aclose()



@app.get("/health")
async def health() -> dict:
    """健康检查：{"status": "UP"}。"""
    return {"status": "UP"}


@app.get("/health/model")
async def health_model() -> dict:
    """模型调用韧性快照（运维观测用，**不含任何 Key 明文**）。

    为什么单独开一个端点而不并进 `/health`：`/health` 的返回体是既有契约
    （容器 healthcheck、探活脚本、单测都按 `{"status":"UP"}` 精确比对），
    往里加字段会改变契约；观测信息另开一路，互不影响。
    """
    return {
        "status": "UP",
        "breaker": resilience.BREAKER.snapshot(),
        "cooling_keys": resilience.cooling_count(),
        "fallback_ref": (os.getenv("AIOS_MODEL_FALLBACK_REF", "") or "").strip() or None,
    }


@app.post("/internal/v1/runs")
async def create_run(req: RunRequest, request: Request) -> StreamingResponse:
    """发起一次 agent 运行，响应为 SSE 事件流。

    M1 为回声模式。Authorization 头存在则记录日志，M1 不校验（M2 校验服务 JWT）。
    """
    authorization = request.headers.get("Authorization")
    if authorization:
        logger.info("run %s start (auth present, len=%d, trace=%s)", req.run_id, len(authorization), req.user_context.trace_id)
    else:
        logger.info("run %s start (no auth header, trace=%s)", req.run_id, req.user_context.trace_id)

    # 取消注册表：Java 的 cancel() 会调本服务的 cancel 端点 set 这个 Event。
    cancel_event = cancellation.ensure(req.run_id)

    async def event_stream():
        seq = 1
        trace_id = req.user_context.trace_id
        stream = runtime.run(req)
        try:
            async for event in stream:
                # ★ docs/126 §1：断连或显式取消后立即停止下发。
                #   `is_disconnected()` 处理「用户直接关页」（Java 还没来得及调 cancel），
                #   cancel_event 处理「点停止按钮」——两条路径都必须停。
                if cancel_event.is_set() or await request.is_disconnected():
                    logger.info("run %s: 客户端断开/已取消 ⇒ 停止下发 SSE", req.run_id)
                    break
                seq = event.seq + 1
                yield to_frame(event)
        except GuardError as exc:
            yield to_frame(SseEvent(seq=seq, type="error", data=errors.error_payload(
                exc.code, exc.message, retryable=exc.retryable, error_id=trace_id)))
            yield to_frame(SseEvent(seq=seq + 1, type="run.failed",
                                    data={"reason": "guard rejected", "error_code": exc.code}))
        except Exception as exc:  # 兜底：流内异常按 error + run.failed 上报
            logger.exception("run %s failed", req.run_id)
            yield to_frame(SseEvent(seq=seq, type="error", data=errors.internal_payload(trace_id)))
            yield to_frame(SseEvent(seq=seq + 1, type="run.failed",
                                    data={"reason": "internal error", "error_code": "INTERNAL_ERROR"}))
        finally:
            cancellation.mark_done(req.run_id)
            if inspect.isasyncgen(stream):
                await stream.aclose()
            logger.info("run %s finished", req.run_id)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@app.post("/internal/v1/runs/{run_id}/cancel")
async def cancel_run(run_id: str) -> JSONResponse:
    """协作式取消：set 该 run 的 Event，由 nodes 的流分片/工具边界检查点落地。

    幂等：重复取消返回同一个结果（``changed=False``），不报错。
    Java `RunService.cancel()` 在改完 DB 状态后调这里（docs/126 §1）。
    """
    changed = cancellation.cancel(run_id)
    logger.info("run %s: cancel requested (changed=%s)", run_id, changed)
    return JSONResponse({"ok": True, "run_id": run_id, "changed": changed})


@app.post("/internal/v1/tasks")
async def create_task_plan(req: TaskPlanRequest, request: Request) -> StreamingResponse:
    """多任务协同：执行一份显式计划（子任务 + 依赖 + 入参引用），响应为 SSE 事件流。

    与 /internal/v1/runs 的区别：runs 由模型逐步决定调什么工具；tasks 由调用方
    先把计划写出来，运行时只负责「依赖分层 → 同层并发 → 依赖失败则下游跳过」。
    对应架构第 8 条「主 agent 编排式」的执行侧。
    """
    logger.info("task plan %s start: tasks=%d (trace=%s)", req.run_id, len(req.tasks),
                req.user_context.trace_id)

    async def event_stream():
        seq = 1
        trace_id = req.user_context.trace_id
        try:
            async for event in multi_task.run(req):
                seq = event.seq + 1
                yield to_frame(event)
        except GuardError as exc:
            yield to_frame(SseEvent(seq=seq, type="error", data=errors.error_payload(
                exc.code, exc.message, retryable=exc.retryable, error_id=trace_id)))
            yield to_frame(SseEvent(seq=seq + 1, type="run.failed",
                                    data={"reason": "guard rejected", "error_code": exc.code}))
        except Exception as exc:
            logger.exception("task plan %s failed", req.run_id)
            yield to_frame(SseEvent(seq=seq, type="error",
                                    data=errors.internal_payload(trace_id)))
            yield to_frame(SseEvent(seq=seq + 1, type="run.failed",
                                    data={"reason": "internal error", "error_code": "INTERNAL_ERROR"}))
        finally:
            logger.info("task plan %s finished", req.run_id)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@app.post("/internal/v1/runs/{run_id}/resume")
async def resume_run(run_id: str, body: ResumeRequest, request: Request) -> StreamingResponse:
    """HITL 澄清回填：把用户的选择塞回**已暂停**的 run，从断点继续（SSE 事件流）。

    与 /internal/v1/runs 的区别：runs 发起一次新运行；resume 续跑暂停中的那一个
    （按 run_id 从挂起态存储取回）。``body.answer`` 为澄清卡选择；``body.decision``
    为审批形态（M3）。两者至少提供一个 —— 都缺则按「空答案」继续，由图自行处理。
    """
    answer = body.answer if body.answer is not None else body.decision
    logger.info("run %s resume (answer=%r, approval=%s)", run_id, answer, body.approval_id)

    async def event_stream():
        seq = 1
        # 2026-11-07 debug：这里原先误写 `req.user_context` —— 本端点参数名是 body，
        # 且 ResumeRequest 不含 user_context，模块里也没有全局 req。NameError 在 try
        # **之前**抛出，连一帧都发不出（真机实测 HTTP 200 + 空 body），Java 侧收不到
        # 任何事件，界面表现为「生成过程中断 / AI 不再回话」。编号退回请求头或 run_id。
        trace_id = request.headers.get("X-Trace-Id") or run_id
        try:
            async for event in runtime.resume(run_id, answer):
                seq = event.seq + 1
                yield to_frame(event)
        except GuardError as exc:
            yield to_frame(SseEvent(seq=seq, type="error", data=errors.error_payload(
                exc.code, exc.message, retryable=exc.retryable, error_id=trace_id)))
            yield to_frame(SseEvent(seq=seq + 1, type="run.failed",
                                    data={"reason": "guard rejected", "error_code": exc.code}))
        except Exception as exc:
            logger.exception("run %s resume failed", run_id)
            yield to_frame(SseEvent(seq=seq, type="error", data=errors.internal_payload(trace_id)))
            yield to_frame(SseEvent(seq=seq + 1, type="run.failed",
                                    data={"reason": "internal error", "error_code": "INTERNAL_ERROR"}))
        finally:
            logger.info("run %s resume finished", run_id)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@app.get("/internal/v1/models")
async def list_models_state() -> dict:
    """运维/管理端观测：当前注册表状态（密钥只暴露「是否已配置」）。"""
    from aios_ai.llm import configured_providers, current_default_key

    return {"providers": configured_providers(), "default": current_default_key()}


@app.post("/internal/v1/models/check")
async def check_model(payload: dict) -> dict:
    """连通性校验：用**本进程实际会用的配置**（含管理端推送下来的 Key）打一次最小补全。

    校验必须在持有密钥的一侧做：服务端进程通常没有供应商 Key，由它直接探测会
    把「服务端没配 Key」误报成「模型连不通」。返回 {ok, message, latency_ms}。
    """
    import time

    import httpx

    from aios_ai.llm import get_provider

    key = str(payload.get("key") or "").strip().lower()
    if not key:
        raise GuardError("BAD_REQUEST", "key 不能为空")
    provider = get_provider(key)
    if provider is None:
        return {"ok": False, "message": f"模型未注册：{key}（请先在管理端保存一次以推送配置）", "latency_ms": 0}
    if provider.driver == "echo":
        return {"ok": True, "message": "回声模型为本地兜底实现，无需联网校验", "latency_ms": 0}

    api_key = provider.api_key()
    if not api_key:
        return {"ok": False, "latency_ms": 0,
                "message": f"未配置 API Key：环境变量 {provider.api_key_env} 未设置，且管理端未填写密钥"}

    body: dict = {"model": provider.model, "messages": [{"role": "user", "content": "ping"}],
                  "max_tokens": 1, "stream": False}
    started = time.time()
    try:
        async with httpx.AsyncClient(timeout=15) as client_http:
            resp = await client_http.post(
                provider.base_url.rstrip("/") + "/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            )
        cost = int((time.time() - started) * 1000)
        if resp.status_code == 200:
            return {"ok": True, "message": "连通性校验通过（HTTP 200）", "latency_ms": cost}
        return {"ok": False, "latency_ms": cost,
                "message": _describe_upstream(resp.status_code, resp.text or "", provider.model)}
    except Exception as exc:  # noqa: BLE001
        cost = int((time.time() - started) * 1000)
        logger.warning("model check transport failed: model=%s exc=%s", provider.model, exc)
        return {"ok": False, "latency_ms": cost,
                "message": "连接失败：请检查接入地址与网络是否正常，或稍后重试"}


def _describe_upstream(status: int, body: str, model: str | None = None) -> str:
    """连通性校验失败原因：**只给人话 + 下一步**，上游原始 JSON 只进日志。

    2026-11-07 管理端截图：旧版把 `resp.text` 前 160 字直接拼进 message，
    `request_id`、供应商内部措辞、甚至模型下线提示整段抖到 toast 上；
    而且「404 模型已下线」被同一段 body 里的 `insufficient_balance` 带偏成余额问题。
    统一走 `errors.upstream_payload()`，和对话链路用同一套码与文案。
    """
    logger.warning("model check upstream failed: status=%s model=%s body=%s",
                   status, model, errors.mask_secrets(body[:500]))
    payload = errors.upstream_payload(status, body, model)
    return f"{payload['message']}（HTTP {status}）：{payload['suggestion']}"


def _describe_discover_error(exc: BaseException) -> str:
    """模型拉取传输失败 → 人话 + 下一步；原始异常只进日志，不外发。

    2026-12-08：旧版所有异常都回「请检查接入地址与网络是否正常，或稍后重试」，
    DNS 错、连接拒绝、超时、代理拦截、非 JSON 返回全都同一句，管理员无从下手。
    这里按 httpx 异常类型细分，并始终给「可直接手填模型名」这条兜底路径
    （部分厂商根本不提供 OpenAI 兼容的 /models 端点）。
    """
    import httpx

    if isinstance(exc, httpx.TimeoutException):
        return ("厂商接入地址在 20 秒内未返回 /models（连接 8 秒）。"
                "请确认地址正确、网络可达；若厂商不提供模型列表端点，可直接手填模型名。")
    if isinstance(exc, httpx.ConnectError):
        text = str(exc).lower()
        if "resolution" in text or "dns" in text or "nodename" in text or "name or service" in text:
            return "接入地址域名无法解析，请检查地址拼写与 DNS 配置。"
        return "无法连接接入地址，请确认域名/端口正确、服务已启动且容器可出网。"
    if isinstance(exc, httpx.ProxyError):
        return "代理转发失败：请确认该接入地址不需要走代理，或检查代理配置。"
    if isinstance(exc, httpx.UnsupportedProtocol):
        return "接入地址协议不受支持，请使用 http:// 或 https:// 开头的地址。"
    if isinstance(exc, (json.JSONDecodeError, ValueError)):
        return "厂商返回的不是 JSON 模型列表（可能不是 OpenAI 兼容 /models 端点），可直接手填模型名。"
    return f"拉取模型时发生传输错误（{type(exc).__name__}），请稍后重试或直接手填模型名。"


@app.post("/internal/v1/models/discover")
async def discover_models(payload: dict) -> dict:
    """管理端「一键拉取厂商模型」：用弹窗现填的 baseUrl / 密钥调厂商 `/models`。

    密钥只在持有它的 agent 侧使用；返回给管理端的只有模型 ID 列表和人类可读提示，
    上游原始响应（可能含账号/请求 ID）只进脱敏日志，不外泄。
    """
    import os
    import time

    import httpx

    from aios_ai.llm import get_provider

    base = str(payload.get("baseUrl") or "").strip().rstrip("/")
    if not base or not base.startswith(("http://", "https://")):
        raise GuardError("BAD_REQUEST", "拉取模型只支持 http/https 接入地址")

    api_key = str(payload.get("apiKey") or "").strip()
    env_name = str(payload.get("apiKeyEnv") or "").strip()
    if not api_key and env_name:
        api_key = os.environ.get(env_name, "").strip()
    # Java 侧 discoverModels 传的是 providerType；三种别名都收，避免密钥兜底失效。
    provider_key = str(payload.get("providerKey") or payload.get("providerType")
                       or payload.get("key") or "").strip()
    if not api_key and provider_key:
        provider = get_provider(provider_key)
        if provider is not None:
            api_key = provider.api_key() or ""
    if not api_key:
        return {"ok": False, "models": [], "message": "未配置密钥：请填写 API Key 或密钥环境变量名"}

    started = time.time()
    try:
        # 2026-12-08：Java 侧 discover 超时 45s、这里 20s（连接 8s）。两侧不能同为 15s，
        # 否则 Java 先断，agent 即使随后成功返回，用户也只看到「agent 不可达」。
        def _secs(name: str, default: float) -> float:
            try:
                return max(1.0, float(os.environ.get(name, "") or default))
            except ValueError:
                return default

        timeout_s = _secs("AIOS_MODEL_DISCOVER_TIMEOUT", 20)
        connect_s = _secs("AIOS_MODEL_DISCOVER_CONNECT_TIMEOUT", 8)
        # 本机/容器常带 HTTP_PROXY；httpx 默认 trust_env=True 会把厂商请求悄悄送进代理。
        # 默认直连，仅显式打开时走系统代理（AIOS_MODEL_DISCOVER_TRUST_ENV=1）。
        trust_env = os.environ.get("AIOS_MODEL_DISCOVER_TRUST_ENV", "").strip().lower() in (
            "1", "true", "yes")
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s, connect=connect_s), trust_env=trust_env,
        ) as client_http:
            resp = await client_http.get(
                base + "/models",
                headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            )
        cost = int((time.time() - started) * 1000)
        if resp.status_code == 404:
            # 部分厂商（含自建网关）只有 chat/completions，没有 /models。
            # 这不是「配置失败」，不该让人以为 Key 或网络有问题。
            return {"ok": False, "models": [], "latency_ms": cost,
                    "message": "该地址不提供 OpenAI 兼容的 /models 端点（HTTP 404）；"
                               "不影响配置，请在「后端模型名称」直接输入厂商控制台里的模型名。"}
        if resp.status_code != 200:
            return {"ok": False, "models": [], "latency_ms": cost,
                    "message": _describe_upstream(resp.status_code, resp.text or "")}
        try:
            data = resp.json()
        except ValueError:
            return {"ok": False, "models": [], "latency_ms": cost,
                    "message": "厂商返回的不是 JSON 模型列表（可能不是 OpenAI 兼容 /models 端点），"
                               "可直接手填模型名。"}
        if isinstance(data, dict):
            rows = data.get("data") or data.get("models") or []
            # 少数网关包一层 {"data": {"models": [...]}}
            if isinstance(rows, dict):
                rows = rows.get("models") or rows.get("data") or []
        elif isinstance(data, list):
            rows = data
        else:
            rows = []
        if not isinstance(rows, list):
            rows = []
        models: list[str] = []
        for row in rows:
            mid = row if isinstance(row, str) else (
                row.get("id") or row.get("name") or row.get("model") if isinstance(row, dict) else None
            )
            if mid:
                mid = str(mid).removeprefix("models/").strip()
                if mid and mid not in models:
                    models.append(mid)
        if not models:
            return {"ok": True, "models": [], "latency_ms": cost,
                    "message": "厂商 /models 返回空列表：该账号可能未开通模型，或返回格式不标准；"
                               "可直接手填模型名。"}
        return {"ok": True, "models": models, "latency_ms": cost,
                "message": f"已拉取 {len(models)} 个模型"}
    except Exception as exc:  # noqa: BLE001
        cost = int((time.time() - started) * 1000)
        logger.warning("model discover failed: base=%s exc=%s", base,
                       errors.mask_secrets(str(exc)[:300]))
        return {"ok": False, "models": [], "latency_ms": cost,
                "message": _describe_discover_error(exc)}


@app.post("/internal/v1/models/apply")
async def apply_models(payload: dict, request: Request) -> dict:
    """管理端「模型管理」配置热加载：{models:[{key,baseUrl,model,apiKeyEnv,enabled,isDefault}], default}。

    与 /internal/v1/runs 同为内网直信端点（M1）；管理端保存模型配置后调用，变更即时生效。
    """
    from aios_ai.llm import apply_overrides, configured_providers

    report = apply_overrides(payload.get("models") or [], payload.get("default"))
    logger.info("model config applied via admin push (%d entries, %d rejected)",
                report.get("applied", 0), len(report.get("rejected") or []))
    return {"applied": report.get("applied", 0), "rejected": report.get("rejected") or [],
            "default": report.get("default"), "providers": configured_providers()}


@app.post("/internal/v1/complete")
async def complete(req: CompleteRequest) -> dict:
    """非流式单轮补全（内部端点）：数字员工定时任务执行、批量摘要等后台调用。

    直接走模型网关（与 /internal/v1/runs 同一配置），不进入 agent 工具循环。
    """
    import httpx

    from aios_ai.llm import resolve as resolve_provider
    from aios_ai.llm.upstream import UpstreamError, _post_non_stream

    if not req.prompt or not req.prompt.strip():
        raise GuardError("BAD_REQUEST", "prompt 不能为空")
    provider = resolve_provider(req.model_ref)
    api_key = provider.api_key()
    if not api_key:
        return {"content": "", "model": provider.model, "usage": {"prompt_tokens": 0, "completion_tokens": 0},
                "error": f"provider '{provider.key}' 未配置 api_key（{provider.api_key_env}）"}
    messages: list[dict] = []
    if req.system:
        messages.append({"role": "system", "content": req.system})
    messages.append({"role": "user", "content": req.prompt})
    async with httpx.AsyncClient(timeout=120) as client_http:
        try:
            # 温度取模型配置（管理端可配），max_tokens 由调用方显式指定时才下发；
            # 请求体统一由 _post_non_stream 组装，避免「配了但没发出去」。
            message, usage = await _post_non_stream(
                client_http, provider, api_key, messages, None,
                getattr(provider, "temperature", 0.3) or 0.3, req.max_tokens)
        except UpstreamError as exc:
            # 这是内部端点（Java 调用），但仍遵守同一口径：原始上游 body 只进日志，
            # 对外给 code/message/suggestion/errorId，便于上层原样转成统一错误体。
            logger.warning("complete 上游失败：status=%s model=%s body=%s",
                           exc.status, provider.model, exc.text[:500])
            return {"content": "", "model": provider.model,
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0},
                    "error": exc.user_message,
                    "errorCode": exc.error_code,
                    "suggestion": exc.payload.get("suggestion"),
                    "errorId": exc.payload.get("errorId")}
    return {
        "content": str(message.get("content") or ""),
        "model": provider.model,
        "usage": {"prompt_tokens": int(usage.get("prompt_tokens") or 0),
                  "completion_tokens": int(usage.get("completion_tokens") or 0),
                  "prompt_cache_hit_tokens": int(usage.get("prompt_cache_hit_tokens")
                                                 or usage.get("cache_hit_tokens") or 0),
                  "prompt_cache_miss_tokens": int(usage.get("prompt_cache_miss_tokens")
                                                  or usage.get("cache_miss_tokens") or 0)},
    }


@app.post("/internal/v1/worker-intent")
async def worker_intent(payload: dict) -> dict:
    """数字员工「意图识别」：自然语言诉求 → 数字员工类型（内部端点，不调 LLM）。

    调用方：Java 侧 `POST /api/v1/workers/intent`。
    Java 收到类型后再补权限码、可申请性与申请路径 —— 权限映射属治理事实，只在 Java 侧定义一份。
    """
    from aios_ai.intent.intake import classify

    text = str(payload.get("text") or "").strip()
    if not text:
        raise GuardError("BAD_REQUEST", "text 不能为空")
    result = classify(text)
    logger.info("worker-intent role=%s confidence=%s", result.get("role"), result.get("confidence"))
    return result


@app.post("/internal/v1/answer-shape")
async def answer_shape(payload: dict) -> dict:
    """数字员工「回答」契约：确定性边界卡 + 回答风格规则 + 可选的结构化体检。

    调用方：需要展示「能力边界卡」的页面（当前仓库内暂无实际调用方，属预留端点）。
    三件事互相独立，因此一个端点同时返回：

      * ``card``   —— 不经模型的固定边界文案（角色类型元数据），前端可直接渲染成卡片；
      * ``rules``  —— 注入系统提示的**回答风格**规则（生成侧软约束）。2026-10-12 起
                      不再要求每次回答都按六段输出（否则「这个文件里有什么」这类简单提问
                      也会被撑成六段），详见 ``answer_shape.rules`` 的历史说明；
      * ``audit``  —— 传入 ``answer`` 时对回答做**可选**的结构化体检（判定侧结果；
                      其「缺失」已不再代表回答不合格，不要当质量扣分项提示用户）。

    ``card`` 之所以不走模型：边界必须与「创建前预览」「会话中提示」两处完全一致，
    而任何经模型的改写都会让两处口径漂移。
    """
    from aios_ai.prompt.answer import audit, audit_hint, card, rules

    role = str(payload.get("role") or "GENERAL")
    out = {"card": card(role), "rules": rules(payload.get("scope") or None)}
    answer = payload.get("answer")
    if answer is not None and str(answer).strip():
        result = audit(str(answer))
        result["hint"] = audit_hint(result)
        out["audit"] = result
    logger.info("answer-shape role=%s audit=%s", role, "audit" in out)
    return out


@app.exception_handler(RequestValidationError)
async def on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """入参校验失败：**对外只给字段 + 一句人话**，pydantic 的 loc/type/input 只进日志。

    原先直接把 `exc.errors()` 原样外发，里面有内部字段路径、类型名、甚至用户原文回显，
    既看不懂也可能带出敏感内容（docs/73 §6）。
    """
    logger.warning("bad request %s: %s", request.url.path,
                   json.dumps(exc.errors(), ensure_ascii=False, default=str))
    details = []
    for e in exc.errors()[:10]:
        loc = [str(x) for x in (e.get("loc") or []) if x not in ("body", "query", "header", "path")]
        field = ".".join(loc) or "请求体"
        details.append({"field": field, "message": _human_pydantic(e)})
    payload = errors.error_payload("BAD_REQUEST",
                                   "请求内容不合法：" + (details[0]["message"] if details else ""),
                                   None, retryable=False)
    payload["details"] = details
    return JSONResponse(status_code=422, content=payload)


def _human_pydantic(e: dict) -> str:
    """pydantic 的 type → 中文；未知类型一律「填写不正确」，不泄漏内部类型名。"""
    t = str(e.get("type") or "")
    if "missing" in t:
        return "不能为空"
    if "int" in t or "float" in t or "decimal" in t:
        return "应为数字"
    if "bool" in t:
        return "应为 true/false"
    if "datetime" in t or "date" in t:
        return "应为日期时间"
    if "string" in t or "str" in t:
        return "应为文本"
    if "list" in t or "tuple" in t:
        return "应为列表"
    if "dict" in t or "model" in t:
        return "应为对象"
    return "填写不正确"


@app.exception_handler(GuardError)
async def on_guard_error(request: Request, exc: GuardError) -> JSONResponse:
    """护栏/入参错误 → 4xx，而不是掉进兜底 500。

    2026-10-17 实测：`text 不能为空` 这类**调用方错误**原先被兜底处理器吞成 500，
    调用方（Java `WorkerIntakeService`）看到 5xx 只能当「agent 故障」降级，
    日志里也只剩一坨 ASGI traceback，真实原因（入参空）被埋掉。
    `BAD_REQUEST` 归 400，其余护栏（限流/超长/超时）按 429 回。
    """
    status = 400 if exc.code == "BAD_REQUEST" else 429
    logger.warning("guard rejected %s: %s (%s)", request.url.path, exc.message, exc.code)
    return JSONResponse(status_code=status, content=errors.error_payload(
        exc.code, exc.message, retryable=exc.retryable))


@app.exception_handler(Exception)
async def on_unhandled_error(request: Request, exc: Exception) -> JSONResponse:
    """兜底 5xx：堆栈只进日志，对外零信息 + 错误编号。"""
    logger.exception("unhandled error on %s", request.url.path)
    rid = request.headers.get("X-Trace-Id") or request.headers.get("X-Request-Id")
    return JSONResponse(status_code=500, content=errors.internal_payload(rid))
