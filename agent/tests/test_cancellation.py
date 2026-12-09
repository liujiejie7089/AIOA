# -*- coding: utf-8 -*-
"""docs/126 §1：协作式取消注册表与 HTTP 端点。"""
import pytest

from aios_ai import cancellation


@pytest.fixture(autouse=True)
def _clean():
    cancellation.clear()
    yield
    cancellation.clear()


def test_cancel_is_idempotent_and_scoped():
    cancellation.ensure("r1")
    assert cancellation.cancel("r1") is True
    assert cancellation.cancel("r1") is False
    assert cancellation.is_cancelled("r1") is True
    assert cancellation.is_cancelled("r2") is False
    assert cancellation.is_cancelled(None) is False


def test_check_raises_only_for_cancelled_run():
    from aios_ai.cancellation import RunCancelled, check
    cancellation.ensure("r1")
    check("r1")                       # 未取消不抛
    cancellation.cancel("r1")
    with pytest.raises(RunCancelled) as ei:
        check("r1")
    assert ei.value.run_id == "r1"
    check("r2")                       # 别的 run 不受影响


def test_mark_done_and_prune():
    cancellation.ensure("r1")
    cancellation.ensure("r2")
    cancellation.mark_done("r1")
    removed = cancellation.prune()
    assert removed >= 1
    assert "r1" not in cancellation._events
    assert "r2" in cancellation._events   # 未结束的 run 不受影响


def test_agent_cancel_http_endpoint():
    from fastapi.testclient import TestClient
    from app.main import app
    from tests._svc import svc_headers
    c = TestClient(app)
    h = svc_headers()
    assert c.post("/internal/v1/runs/run-abc/cancel").status_code == 401  # 无票必挡
    r1 = c.post("/internal/v1/runs/run-abc/cancel", headers=h)
    assert r1.status_code == 200, r1.text
    assert r1.json()["changed"] is True
    assert cancellation.is_cancelled("run-abc") is True
    r2 = c.post("/internal/v1/runs/run-abc/cancel", headers=h)
    assert r2.json()["changed"] is False   # 幂等
