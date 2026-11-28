#!/usr/bin/env python3
"""验收「模型调用异常处理」五项要求（docs/102）。

    R1 捕获五类异常：Key 无效 / 鉴权失败 / 超时 / 配额耗尽 / 服务异常
    R2 只影响本次任务：不崩服务、不退出进程、不阻塞其他任务
    R3 鉴权不重试 + 告警；临时故障有限退避；失败降级
    R4 多 Key 自动切换；连续失败熔断
    R5 结构化输出 {success:false, error, msg}

前半段是**真实行为**（import 后直接调 errors 映射五类状态码），
后半段是静态契约（关键分支必须留在源码里，防止后续改动悄悄回退）。

用法（必须用 agent venv 的解释器，否则 aios_ai 的依赖缺失）：
    agent/.venv/Scripts/python.exe scripts/_check_model_resilience.py      # Windows
    agent/.venv/bin/python          scripts/_check_model_resilience.py      # Linux
"""
from __future__ import annotations

import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))


def text(rel: str) -> str:
    p = ROOT / rel
    return p.read_text(encoding="utf-8") if p.exists() else ""


# --------------------------------------------------------------- R1 / R5 行为
try:
    from aios_ai import errors
    from aios_ai.llm import resilience, upstream
except Exception as exc:  # noqa: BLE001
    print(f"✗ 无法导入 aios_ai（{exc}）")
    print("  请用 agent 的虚拟环境解释器运行本脚本：agent/.venv/Scripts/python.exe")
    sys.exit(2)

R1_CASES = (
    ("Key 无效", 401, '{"error":{"message":"Invalid API key provided"}}', "MODEL_KEY_INVALID"),
    ("鉴权失败", 403, "permission denied", "MODEL_AUTH_FAILED"),
    ("超时", 408, "request timeout", "MODEL_TIMEOUT"),
    ("配额耗尽", 429, '{"error":{"type":"insufficient_quota","message":"exceeded your current quota"}}',
     "MODEL_QUOTA_EXCEEDED"),
    ("服务异常", 503, "upstream unavailable", "MODEL_UPSTREAM_ERROR"),
)
for label, status, body, want in R1_CASES:
    got = errors.upstream_payload(status, body)["code"]
    check(f"C1 {label} → {want}", got == want, f"实际 {got}")

p = errors.upstream_payload(503, "boom")
check("C2 结构化输出含 success/error/msg",
      p.get("success") is False and p.get("error") == p["code"] and p.get("msg") == p["message"],
      f"keys={sorted(p)}")
check("C3 既有契约字段未被破坏（Java/前端在用）",
      all(k in p for k in ("code", "category", "message", "suggestion", "retryable")))

BALANCE = errors.upstream_payload(402, '{"error":{"message":"Insufficient Balance"}}')
check("C4 余额不足与配额耗尽分开报（建议不同）",
      BALANCE["code"] == "MODEL_BALANCE_INSUFFICIENT"
      and BALANCE["suggestion"] != errors.upstream_payload(
          429, '{"error":{"type":"insufficient_quota"}}')["suggestion"])
check("C5 原始上游 JSON 不外发（含 Key 形态必被洗掉）",
      "sk-abcdef" not in str(errors.upstream_payload(401, '{"message":"bad key sk-abcdef1234"}')))

# --------------------------------------------------------------- R2/R3/R4 静态契约
up = text("agent/aios_ai/llm/upstream.py")
res = text("agent/aios_ai/llm/resilience.py")
compose = text("deploy/docker-compose.yml")
envtpl = text("deploy/.env.production")
tests = text("agent/tests/test_model_resilience.py")

check("C6 流式/非流式都有独立入口与降级包装",
      "_stream_primary" in up and "_complete_primary" in up
      and "async def _post_stream(" in up and "async def _post_non_stream(" in up)
check("C7 熔断异常对既有 except 分支兼容（继承 UpstreamError）",
      "class CircuitOpenError(UpstreamError)" in up
      and 'error_payload("MODEL_CIRCUIT_OPEN"' in up)
check("C8 鉴权失败走「换 Key + 冷却」，不走重试",
      "if auth_status(exc.status):" in up and "mark_key_bad(" in up
      and up.count("break                   # 换 Key，不退避") == 1)
check("C9 只有临时故障才计入熔断（账号问题不毒化全局）",
      up.count("if transient:") == 2 and "BREAKER.record_failure" in up)
check("C10 重试等待用 asyncio.sleep（time.sleep 会卡死事件循环）",
      "asyncio.sleep(_backoff_seconds" in up and "time.sleep" not in up)
check("C11 降级目标可配置且默认关闭",
      "AIOS_MODEL_FALLBACK_REF" in up and "_fallback_provider" in up
      and 'os.getenv("AIOS_MODEL_FALLBACK_REF", "")' in up)
check("C12 多 Key 候选来自 <KEY>_BACKUP（缺省行为不变）",
      '_BACKUP", "")' in up and "def _key_candidates" in up)
check("C13 熔断器有阈值/冷却/半开探测三态",
      all(s in res for s in ("def allow(", "def record_failure(", "def record_success(",
                             "半开", "AIOS_MODEL_BREAKER_THRESHOLD")))
check("C14 冷却表只存指纹，不存 Key 明文",
      "def fingerprint(" in res and "sha256" in res
      and "_KEY_COOLING: dict[str, float]" in res)

# compose 必须显式透传（否则 .env 里写了进不了容器 —— 2026-11-28 502 同类缺陷）
for var in ("AIOS_MODEL_FALLBACK_REF", "AIOS_MODEL_BREAKER_THRESHOLD",
            "AIOS_MODEL_BREAKER_COOLDOWN_SECONDS", "AIOS_MODEL_KEY_COOLDOWN_SECONDS",
            "DEEPSEEK_API_KEY_BACKUP"):
    check(f"C15 compose 透传 {var}", f"{var}: ${{{var}:-" in compose)
check("C16 .env.production 模板登记了这些开关（含观测命令）",
      "AIOS_MODEL_BREAKER_THRESHOLD" in envtpl and "/health/model" in envtpl)

# 单测覆盖五项要求（缺一项就等于没验证）
for tag, needle in (
    ("R1", "test_requirement1_five_error_kinds_are_classified"),
    ("R2", "test_requirement2_failure_does_not_block_concurrent_tasks"),
    ("R3", "test_requirement3_auth_error_not_retried_and_warned"),
    ("R4", "test_requirement4_switches_to_backup_key_on_auth_failure"),
    ("R5", "test_requirement5_structured_payload_shape"),
):
    check(f"C17 {tag} 有对应回归用例", needle in tests)

failed = [r for r in results if not r[1]]
for name, ok, detail in results:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  -- {detail}" if detail else ""))
print(f"\n{len(results) - len(failed)}/{len(results)} PASS")
sys.exit(1 if failed else 0)
