"""模型调用韧性五项要求（2026-11-29）。

对应需求原文：
  1. 捕获模型调用异常：key 无效、鉴权失败、超时、配额耗尽、服务异常；
  2. 故障仅本次任务失败，禁止整体服务崩溃、退出进程、阻塞其他任务；
  3. 鉴权错误不重试并告警；临时故障有限退避重试，失败则降级；
  4. 多 key 配置时自动切换备用 key；连续失败触发熔断；
  5. 异常输出结构化 {success:false, error, msg}。

测试手法：把 `_post_stream_once` / `_post_non_stream_once` 换成桩，
只验证「控制流与载荷」，不碰真实网络。退避用 0 秒以免拖慢套件。
"""
from __future__ import annotations

import asyncio
import logging
import time

import pytest

from aios_ai import errors
from aios_ai.llm import resilience, upstream

# --------------------------------------------------------------------------- 桩


class _P:
    """最小 provider 桩：字段与真实 Provider 同名同义，避免依赖注册表。"""

    def __init__(self, key="deepseek", model="deepseek-chat", env="DEEPSEEK_API_KEY",
                 key_value="sk-primary", retry_attempts=3, driver="openai_compatible"):
        self.key = key
        self.model = model
        self.api_key_env = env
        self.driver = driver
        self.retry_attempts = retry_attempts
        self.timeout_seconds = 5
        self.base_url = "http://example.invalid/v1"
        self.temperature = 0.3
        self.max_context = 0
        self.top_p = None
        self.max_tokens = 0
        self.presence_penalty = 0.0
        self.frequency_penalty = 0.0
        self.stream_enabled = True
        self._key_value = key_value

    def api_key(self):
        return self._key_value


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    """每个用例从干净状态出发：熔断与 Key 冷却都是进程级单例。"""
    resilience.BREAKER.reset()
    resilience.reset_keys()
    monkeypatch.setattr(upstream, "_backoff_seconds", lambda i: 0.0)
    for name in ("AIOS_MODEL_FALLBACK_REF", "AIOS_MODEL_BREAKER_THRESHOLD",
                 "AIOS_MODEL_BREAKER_COOLDOWN_SECONDS", "TESTKEY_BACKUP"):
        monkeypatch.delenv(name, raising=False)
    yield
    resilience.BREAKER.reset()
    resilience.reset_keys()


def _drain(provider, key="sk-primary", **kw):
    """把流式入口跑完，返回收到的事件列表。"""
    async def _run():
        out = []
        async for item in upstream._post_stream(None, provider, key, [], None, **kw):
            out.append(item)
        return out
    return asyncio.run(_run())


# ------------------------------------------------------- 要求 1：五类异常都能分类


def test_requirement1_five_error_kinds_are_classified():
    """key 无效 / 鉴权失败 / 超时 / 配额耗尽 / 服务异常 各有独立码。"""
    assert errors.upstream_payload(
        401, '{"error":{"message":"Invalid API key provided"}}')["code"] == "MODEL_KEY_INVALID"
    assert errors.upstream_payload(403, "denied")["code"] == "MODEL_AUTH_FAILED"
    assert errors.upstream_payload(408, "timeout")["code"] == "MODEL_TIMEOUT"
    assert errors.upstream_payload(
        429, '{"error":{"code":"insufficient_quota","message":"You exceeded your current quota"}}'
    )["code"] == "MODEL_QUOTA_EXCEEDED"
    assert errors.upstream_payload(503, "boom")["code"] == "MODEL_UPSTREAM_ERROR"


def test_requirement1_quota_is_not_retried():
    """配额耗尽重试没有意义：必须 retryable=False，否则用户白等三次退避。"""
    p = errors.upstream_payload(429, '{"error":{"type":"insufficient_quota"}}')
    assert p["retryable"] is False
    assert "配额" in p["message"]


# --------------------------------------------------- 要求 3：鉴权不重试、退避有限


def test_requirement3_auth_error_not_retried_and_warned(monkeypatch, caplog):
    calls = []

    async def _stub(*args, **kwargs):
        calls.append(args[2])
        raise upstream.UpstreamError(401, '{"error":{"message":"Invalid API key"}}')
        yield  # pragma: no cover

    monkeypatch.setattr(upstream, "_post_stream_once", _stub)
    provider = _P(env="TESTKEY")
    with caplog.at_level(logging.WARNING):
        with pytest.raises(upstream.UpstreamError) as ei:
            _drain(provider)
    assert ei.value.status == 401
    assert len(calls) == 1, "鉴权失败绝不能重试"
    assert "鉴权失败" in caplog.text and "不重试" in caplog.text


def test_requirement3_transient_error_retried_finitely(monkeypatch, caplog):
    calls = []

    async def _stub(*args, **kwargs):
        calls.append(args[2])
        raise upstream.UpstreamError(503, "boom")
        yield  # pragma: no cover

    monkeypatch.setattr(upstream, "_post_stream_once", _stub)
    provider = _P(env="TESTKEY", retry_attempts=3)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(upstream.UpstreamError):
            _drain(provider)
    assert len(calls) == 3, "临时故障应恰好尝试 retry_attempts 次（含首次）"
    assert caplog.text.count("后重试") == 2, "最后一次不再重试，也不打「重试」日志"


def test_requirement3_degrades_to_fallback_model(monkeypatch):
    """主模型彻底失败后按 AIOS_MODEL_FALLBACK_REF 换模型再跑一次。"""
    used = []

    async def _stub(client, provider, key, *args, **kwargs):
        used.append(provider.key)
        if provider.key == "deepseek":
            raise upstream.UpstreamError(503, "boom")
        yield ("delta", "来自备用模型")
        yield ("done", {"role": "assistant", "content": "来自备用模型"}, {})

    monkeypatch.setattr(upstream, "_post_stream_once", _stub)
    fb = _P(key="dashscope", key_value="sk-fb", env="DASHSCOPE_API_KEY")
    monkeypatch.setattr("aios_ai.llm.resolve", lambda ref: fb, raising=False)
    monkeypatch.setenv("AIOS_MODEL_FALLBACK_REF", "dashscope")

    out = _drain(_P(env="TESTKEY", retry_attempts=1))
    assert used == ["deepseek", "dashscope"]
    assert out[-1][1]["content"] == "来自备用模型"


# ------------------------------------------- 要求 4：多 Key 自动切换 + 连续失败熔断


def test_requirement4_switches_to_backup_key_on_auth_failure(monkeypatch):
    used = []

    async def _stub(client, provider, key, *args, **kwargs):
        used.append(key)
        if key == "sk-primary":
            raise upstream.UpstreamError(401, '{"error":{"message":"Invalid API key"}}')
        yield ("done", {"role": "assistant", "content": "备用 Key 成功"}, {})

    monkeypatch.setattr(upstream, "_post_stream_once", _stub)
    monkeypatch.setenv("TESTKEY_BACKUP", "sk-backup")

    out = _drain(_P(env="TESTKEY"))
    assert used == ["sk-primary", "sk-backup"], "鉴权失败应立刻换备用 Key，而不是重试同一把"
    assert out[-1][1]["content"] == "备用 Key 成功"
    assert resilience.key_cooling("sk-primary"), "失败的 Key 必须进入冷却"


def test_requirement4_all_keys_cooling_fails_fast(monkeypatch):
    """所有 Key 都在冷却 ⇒ 直接报鉴权失败，不再打上游。"""
    calls = []

    async def _stub(*args, **kwargs):
        calls.append(1)
        raise AssertionError("不应发起请求")
        yield  # pragma: no cover

    monkeypatch.setattr(upstream, "_post_stream_once", _stub)
    resilience.mark_key_bad("sk-primary", "test")
    provider = _P(env="TESTKEY")
    with pytest.raises(upstream.UpstreamError) as ei:
        _drain(provider)
    assert ei.value.status == 401
    assert calls == []


def test_requirement4_circuit_opens_and_fast_fails(monkeypatch):
    """连续临时失败达阈值 ⇒ 开路，后续请求不打上游、直接给 MODEL_CIRCUIT_OPEN。"""
    calls = []

    async def _stub(*args, **kwargs):
        calls.append(1)
        raise upstream.UpstreamError(503, "boom")

    monkeypatch.setattr(upstream, "_post_non_stream_once", _stub)
    monkeypatch.setenv("AIOS_MODEL_BREAKER_THRESHOLD", "2")
    monkeypatch.setenv("AIOS_MODEL_BREAKER_COOLDOWN_SECONDS", "60")
    provider = _P(env="TESTKEY", retry_attempts=1)

    for _ in range(2):
        with pytest.raises(upstream.UpstreamError):
            asyncio.run(upstream._post_non_stream(None, provider, "sk-x", [], None))
    assert resilience.BREAKER.state("deepseek") == "open"
    assert len(calls) == 2

    with pytest.raises(upstream.CircuitOpenError) as ei:
        asyncio.run(upstream._post_non_stream(None, provider, "sk-x", [], None))
    assert len(calls) == 2, "熔断期间绝不能打上游"
    assert ei.value.payload["code"] == "MODEL_CIRCUIT_OPEN"
    assert ei.value.payload["retryable"] is False


def test_requirement4_account_level_errors_do_not_trip_breaker(monkeypatch):
    """余额/配额类失败是账号问题，**不得**计入熔断。

    否则一个用户把自己欠费的 Key 绑到默认模型上，连错几次就能让所有租户
    的默认模型被熔断 —— 一个人配错、全员受影响。
    """
    async def _stub(*args, **kwargs):
        raise upstream.UpstreamError(402, '{"error":{"message":"Insufficient Balance"}}')

    monkeypatch.setattr(upstream, "_post_non_stream_once", _stub)
    monkeypatch.setenv("AIOS_MODEL_BREAKER_THRESHOLD", "1")
    provider = _P(env="TESTKEY", retry_attempts=1)
    for _ in range(3):
        with pytest.raises(upstream.UpstreamError):
            asyncio.run(upstream._post_non_stream(None, provider, "sk-x", [], None))
    assert resilience.BREAKER.state("deepseek") == "closed"
    assert resilience.BREAKER.failures("deepseek") == 0


def test_requirement4_half_open_allows_exactly_one_probe(monkeypatch):
    monkeypatch.setenv("AIOS_MODEL_BREAKER_THRESHOLD", "1")
    monkeypatch.setenv("AIOS_MODEL_BREAKER_COOLDOWN_SECONDS", "10")
    now = [0.0]
    cb = resilience.CircuitBreaker(clock=lambda: now[0])
    cb.record_failure("m")
    assert cb.state("m") == "open"
    assert cb.allow("m")[0] is False

    now[0] = 11.0                      # 冷却结束
    assert cb.allow("m")[0] is True    # 放一个探测
    assert cb.allow("m")[0] is False   # 探测在途，其余拒绝
    cb.record_success("m")
    assert cb.state("m") == "closed" and cb.failures("m") == 0


def test_h3_half_open_auth_failure_releases_probe(monkeypatch):
    """H3（2026-11-30）：半开探测撞鉴权失败后，下一次 allow 必须能重新探测。

    旧实现只有 record_success/record_failure 清 _probing，而鉴权失败直接换 Key
    并 raise，不调用任何 record ⇒ 探测标记永久残留，provider 再也不能自愈。
    """
    monkeypatch.setenv("AIOS_MODEL_BREAKER_THRESHOLD", "1")
    monkeypatch.setenv("AIOS_MODEL_BREAKER_COOLDOWN_SECONDS", "10")
    now = [0.0]
    cb = resilience.CircuitBreaker(clock=lambda: now[0])
    cb.record_failure("m")
    now[0] = 11.0
    assert cb.allow("m")[0] is True
    assert cb.allow("m")[0] is False
    cb.end_probe("m")                  # 鉴权失败出口必须调用（end_probe 幂等）
    cb.end_probe("m")
    assert cb.allow("m")[0] is True    # 可再次探测，不再被「已有探测在途」卡死
    assert cb.failures("m") == 1       # end_probe 不动失败计数（鉴权不算 provider 故障）


def test_h3_stream_auth_failure_releases_probe(monkeypatch):
    """H3 端到端：_post_stream 全出口 finally 释放探测（鉴权 401 场景）。"""
    monkeypatch.setenv("AIOS_MODEL_BREAKER_THRESHOLD", "1")
    monkeypatch.setenv("AIOS_MODEL_BREAKER_COOLDOWN_SECONDS", "10")
    resilience.BREAKER.reset()
    resilience.reset_keys()

    mode = {"auth": False}
    up = {"status": 503}

    async def _stub(*args, **kwargs):
        # _post_stream_once 是 async generator；先 yield 再抛，确保桩形态一致
        if False:
            yield ("delta", "unreachable")
        if mode["auth"]:
            raise upstream.UpstreamError(401, "invalid api key", "m")
        raise upstream.UpstreamError(up["status"], "upstream down", "m")

    monkeypatch.setattr(upstream, "_post_stream_once", _stub)
    # 2026-12-09：降级接口由「单个 _fallback_provider」改成「候选列表 _fallback_candidates」。
    # 本用例要验的是「鉴权失败后半开探测必须释放」，与降级无关，故显式关掉降级。
    monkeypatch.setattr(upstream, "_fallback_candidates", lambda p, limit=3: [])
    monkeypatch.setattr(upstream, "_backoff_seconds", lambda i: 0.0)
    provider = _P(env="H3KEY", retry_attempts=1)

    # ① 上游 5xx 开路（_post_stream 是 async generator，必须 async for 消费）
    with pytest.raises(upstream.UpstreamError):
        _drain(provider, "sk-x")
    key = upstream._pkey(provider)
    assert resilience.BREAKER.state(key) == "open"

    # ② 冷却结束后放行一个探测；探测撞鉴权失败（不 record，旧实现会永久卡住）
    with resilience.BREAKER._lock:
        resilience.BREAKER._opened_at[key] -= 100.0
    mode["auth"] = True
    with pytest.raises(upstream.UpstreamError):
        _drain(provider, "sk-x")

    # ③ 探测标记必须已由 finally 的 end_probe 释放，下一次 allow 可重新探测
    ok, why = resilience.BREAKER.allow(key)
    assert ok is True, why


# ------------------------------------- 要求 2：只影响本次任务、不阻塞、不退出进程


def test_requirement2_failure_does_not_block_concurrent_tasks(monkeypatch):
    """慢失败的 run 不得阻塞另一个 run：两者都在同一事件循环里并发。"""
    def _backoff(i):                   # 让失败路径真的有等待，才能测出「是否阻塞」
        return 0.2

    monkeypatch.setattr(upstream, "_backoff_seconds", _backoff)

    async def _stub(client, provider, key, *args, **kwargs):
        if provider.key == "slow":
            await asyncio.sleep(0.1)
            raise upstream.UpstreamError(503, "boom")
        yield ("delta", "ok")
        yield ("done", {"role": "assistant", "content": "ok"}, {})

    monkeypatch.setattr(upstream, "_post_stream_once", _stub)
    slow, fast = _P(key="slow", env="T1"), _P(key="fast", env="T2")
    order: list[str] = []

    async def _run(provider, tag):
        try:
            async for _ in upstream._post_stream(None, provider, "sk-1", [], None):
                pass
        except upstream.UpstreamError:
            pass           # 失败是本用例的前提，不影响「是否阻塞」的判定
        finally:
            order.append(tag)

    async def _both():
        await asyncio.gather(_run(slow, "slow"), _run(fast, "fast"))

    t0 = time.monotonic()
    asyncio.run(_both())
    elapsed = time.monotonic() - t0
    assert order[0] == "fast", "快任务应先完成，说明慢任务没有阻塞它"
    # slow 至少要等 0.1s + 0.2s*2，fast 应远早于此；总耗时按并发计仍在 0.6s 内
    assert elapsed < 1.0


def test_requirement2_failure_is_a_normal_exception_not_process_exit(monkeypatch):
    """失败必须是普通异常（可被 catch），不能是 SystemExit 之类把进程带走。"""
    async def _stub(*args, **kwargs):
        raise upstream.UpstreamError(503, "boom")
        yield  # pragma: no cover

    monkeypatch.setattr(upstream, "_post_stream_once", _stub)
    with pytest.raises(upstream.UpstreamError) as ei:
        _drain(_P(env="TESTKEY", retry_attempts=1))
    assert isinstance(ei.value, Exception)
    assert not isinstance(ei.value, (SystemExit, KeyboardInterrupt))


def test_requirement2_retry_uses_async_sleep_not_blocking_sleep():
    """静态契约：重试等待必须是 asyncio.sleep —— time.sleep 会卡死整个事件循环。"""
    import inspect
    src = inspect.getsource(upstream)
    assert "asyncio.sleep(_backoff_seconds" in src
    assert "time.sleep" not in src


# ----------------------------------------------- 要求 5：结构化异常输出


def test_requirement5_structured_payload_shape():
    p = errors.upstream_payload(503, "boom")
    assert p["success"] is False
    assert p["error"] == p["code"] == "MODEL_UPSTREAM_ERROR"
    assert p["msg"] == p["message"] and p["msg"]
    # 既有契约字段仍在（Java / 前端在用），只加不改
    for k in ("category", "suggestion", "retryable"):
        assert k in p
    assert p["error"] in errors.CATALOG


def test_requirement5_every_catalog_code_has_friendly_message():
    """码表里每个码都必须有「一句人话 + 一条下一步」，否则等于没设计完。"""
    for code in errors.CATALOG:
        p = errors.error_payload(code)
        assert p["msg"] and len(p["msg"]) > 4
        assert p["suggestion"]
        assert p["success"] is False


def test_requirement5_raw_upstream_json_never_leaks():
    body = '{"error":{"message":"bad key sk-abcdef123456"},"request_id":"req-12345678"}'
    p = errors.upstream_payload(401, body)
    assert "sk-abcdef" not in str(p)
    assert p["errorId"] == "req-12345678"


def test_observability_endpoint_keeps_health_contract(monkeypatch):
    """`/health` 返回体是既有契约；熔断快照另开 `/health/model`，且不含任何 Key。"""
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    assert client.get("/health").json() == {"status": "UP"}

    monkeypatch.setenv("AIOS_MODEL_BREAKER_THRESHOLD", "1")
    resilience.BREAKER.record_failure("deepseek")
    body = client.get("/health/model").json()
    assert body["breaker"]["deepseek"]["state"] == "open"
    assert body["cooling_keys"] == 0
    assert "sk-" not in str(body), "观测端点不得回显任何 Key"
