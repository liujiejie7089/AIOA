# -*- coding: utf-8 -*-
"""docs/113 短期方案落地静态守卫：S1/S2 接线 + S5/S6/S7 配置面。

不是性能测量脚本：它只保证「开关存在且被透传、默认安全、接线没被回退」。
真正的延迟/词元/质量对比由 _eval_quality_baseline.py 与真机回归负责。

用法：
    python scripts/_verify_short_term_landing.py             # 校验
    python scripts/_verify_short_term_landing.py --selftest  # 负向自检（判据必须能报红）
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from _check_compose_env_wiring import compose_env_exprs  # noqa: E402

FILES = {
    "nodes": "agent/aios_ai/graph/nodes.py",
    "entry": "agent/aios_ai/entry.py",
    "cache": "agent/aios_ai/answer_cache.py",
    "routing": "agent/aios_ai/prompt/routing.py",
    "config": "agent/aios_ai/config.py",
    "compose": "deploy/docker-compose.yml",
    "env_example": "deploy/.env.example",
}

MUST_CONTAIN = {
    "nodes": ("choose_profile(req)", 'profile=profile', 'effective["promptProfile"]'),
    "entry": ("answer_cache.eligible(req)", "answer_cache.cache_key(req)",
              "_replay_cached", "answer_cache.storeable"),
    "cache": ("AIOS_ANSWER_CACHE_TTL", "AIOS_ANSWER_CACHE_VERSION",
              "disabled_connectors", "credential", "is_fact_question"),
    "routing": ("AIOS_PROMPT_PROFILE", "is_fact_question", "detect_mcp_intent"),
    "config": ('alias="AIOS_PROMPT_PROFILE"',),
    "env_example": ("AIOS_PROMPT_PROFILE=auto", "AIOS_ANSWER_CACHE_TTL=0",
                    "AGENT_STREAM", "AGENT_PARALLEL_TOOLS", "AGENT_MAX_CONCURRENCY"),
}

# S7：compose agent.environment 必须显式透传，否则 .env 写了也是空转。
AGENT_KEYS = ("AIOS_PROMPT_PROFILE", "AIOS_ANSWER_CACHE_TTL", "AIOS_ANSWER_CACHE_MAX",
              "AIOS_ANSWER_CACHE_VERSION", "AGENT_STREAM", "AGENT_PARALLEL_TOOLS",
              "AGENT_MAX_CONCURRENCY")

# S5/S6：默认必须保守；检索上限夹逼必须存在，防止 `topK=100000` 拖死向量库。
SAFE_DEFAULTS = (
    ("agent/aios_ai/config.py", 'prompt_profile: str = Field(default="auto"'),
    ("agent/aios_ai/answer_cache.py", 'get("AIOS_ANSWER_CACHE_TTL", "0")'),
    ("deploy/.env.example", "AIOS_ANSWER_CACHE_TTL=0"),
    ("agent/aios_ai/graph/nodes.py", 'default=5, low=1, high=50'),
    ("agent/aios_ai/graph/nodes.py", 'default=0.3, low=0.0, high=2.0'),
)


def check(sources: dict[str, str]) -> tuple[list[str], int]:
    fails: list[str] = []
    checked = 0
    for key, markers in MUST_CONTAIN.items():
        text = sources.get(key, "")
        for marker in markers:
            checked += 1
            if marker not in text:
                fails.append(f"{FILES[key]} 缺少 {marker!r}")
    path_to_key = {rel: key for key, rel in FILES.items()}
    for path, marker in SAFE_DEFAULTS:
        checked += 1
        if marker not in sources.get(path_to_key.get(path, ""), ""):
            fails.append(f"{path} 缺少安全默认 {marker!r}")

    compose_text = sources.get("compose", "")
    if compose_text:
        agent_env = compose_env_exprs(compose_text, "agent")
        for key in AGENT_KEYS:
            checked += 1
            if key not in agent_env:
                fails.append(f"deploy/docker-compose.yml 的 agent.environment 未透传 {key}")
    else:
        checked += len(AGENT_KEYS)
        fails.extend(f"deploy/docker-compose.yml 不可读，无法校验 {key} 透传"
                     for key in AGENT_KEYS)
    return fails, checked


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true", help="负向自检：空源码必须全红")
    args = ap.parse_args()

    if args.selftest:
        fails, checked = check({k: "" for k in FILES})
        required = (sum(len(v) for v in MUST_CONTAIN.values()) + len(SAFE_DEFAULTS)
                    + len(AGENT_KEYS))
        assert checked == required, f"判据数漂移：{checked} != {required}"
        if len(fails) != required:
            print(f"[FAIL] 负向自检未全红：{len(fails)}/{required}")
            return 1
        print(f"PASS 负向自检：{required} 条判据全部报红（非恒绿）")
        return 0

    sources: dict[str, str] = {}
    for key, rel in FILES.items():
        path = ROOT / rel
        sources[key] = path.read_text(encoding="utf-8") if path.is_file() else ""

    fails, checked = check(sources)
    for f in fails:
        print("[FAIL]", f)
    if fails:
        print(f"\n结论：FAIL（{len(fails)}/{checked}）")
        return 1
    print(f"PASS 短期落地守卫：{checked}/{checked} 条判据通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
