# -*- coding: utf-8 -*-
"""模型拉取可靠性 + 候选清单同源 + 参数语义化 静态守卫（2026-12-08）。

防三类回归：
  1. agent/Java 两侧 discover 超时再次对齐成同一个值（Java 先断 ⇒ 用户永远看到「不可达」）；
  2. 前端 COMMON_MODELS 私自加回厂商从未提供的模型名（deepseek-coder / deepseek-v3 等）；
  3. 参数语义化只改了 label，却把 value 一起改了（会破坏保存与热更新契约）。

用法：
    python scripts/_verify_model_discover_and_catalog.py             # 校验
    python scripts/_verify_model_discover_and_catalog.py --selftest  # 负向自检
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FILES = {
    "agent": "agent/app/main.py",
    "java": "server/aios-admin/src/main/java/cn/aios/admin/service/ModelConfigService.java",
    "admin": "web/apps/shell/src/views/PlatformConfigView.vue",
    "h5": "user-client/index.html",
}

MUST_CONTAIN = {
    "agent": (
        "trust_env=trust_env",
        "AIOS_MODEL_DISCOVER_TRUST_ENV",
        "AIOS_MODEL_DISCOVER_TIMEOUT",
        "httpx.Timeout(timeout_s, connect=connect_s)",
        "_describe_discover_error",
        "不提供 OpenAI 兼容的 /models 端点",
        'payload.get("providerType")',
        "厂商 /models 返回空列表",
    ),
    "java": (
        "DISCOVER_TIMEOUT = Duration.ofSeconds(45)",
        ".timeout(DISCOVER_TIMEOUT)",
        "HttpTimeoutException",
        '\\"providerKey\\":',
    ),
    "admin": (
        "const PARAM_LABEL",
        "paramLabel('temperature', v)",
        "回答风格（严谨 ←→ 个性化）",
    ),
    "h5": (
        "var MF_NUM_LABEL",
        "mfNumOptions(MF_NUM.temp, MF_NUM_HINT.temp, 'temp')",
        "回答风格（严谨 ←→ 个性化）",
    ),
}

# 这些名字厂商从未提供或已下线，绝不允许出现在候选下拉里。
FORBIDDEN_MODELS = (
    "deepseek-coder", "deepseek-v3", "doubao-seed-1.6", "doubao-pro-32k",
    "doubao-lite-32k", "kimi-k3-1-pro-261024", "deepseek-v4-flash-ga-260731",
    "glm-5-2-260617",
)

DEEPSEEK = {"deepseek-chat", "deepseek-reasoner"}

# 语义化只许换 label；这些真实档位一旦被改，保存/下发链路就废了。
NUM_VALUES = (
    "temperature: [0, 0.1, 0.2, 0.3, 0.5, 0.7, 1.0, 1.3, 1.5, 2.0]",
    "topP: [null, 0.1, 0.3, 0.5, 0.7, 0.8, 0.9, 0.95, 1.0]",
    "maxTokens: [0, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536]",
)


def _block(text: str, start: str, end: str) -> str | None:
    i = text.find(start)
    if i < 0:
        return None
    j = text.find(end, i + len(start))
    return text[i:j] if j > 0 else None


def _names(raw: str) -> set[str]:
    out: set[str] = set()
    for single, double in re.findall(r"'([^']+)'|\"([^\"]+)\"", raw):
        value = (single or double).strip()
        if value:
            out.add(value)
    return out


def check(sources: dict[str, str]) -> tuple[list[str], int]:
    """返回 (失败项, 判据总数)。每个判据在空源码下必须报红。"""
    fails: list[str] = []

    def want(ok: bool, label: str) -> None:
        if not ok:
            fails.append(label)

    for key, markers in MUST_CONTAIN.items():
        text = sources.get(key, "")
        for marker in markers:
            want(marker in text, f"{FILES[key]} 缺少 {marker!r}")

    admin = sources.get("admin", "")
    block = _block(admin, "const COMMON_MODELS", "\n}")
    want(block is not None, "管理端 COMMON_MODELS 块缺失")
    if block is None:
        for bad in FORBIDDEN_MODELS:
            want(False, f"管理端候选仍含失效模型 {bad!r}（块缺失）")
        want(False, "管理端 deepseek 候选必须与 H5/后端同源（仅两个真实模型）")
    else:
        for bad in FORBIDDEN_MODELS:
            want(bad not in block, f"管理端候选仍含失效模型 {bad!r}")
        m = re.search(r"deepseek:\s*\[([^\]]*)\]", block)
        want(bool(m) and _names(m.group(1)) == DEEPSEEK,
             "管理端 deepseek 候选必须与 H5/后端同源（仅两个真实模型）")

    h5 = sources.get("h5", "")
    m = re.search(r"deepseek:\s*\{[^}]*?models:\s*\[([^\]]*)\]", h5)
    want(bool(m) and _names(m.group(1)) == DEEPSEEK,
         "H5 PROVIDER_CATALOG deepseek 候选必须只有两个真实模型")

    for marker in NUM_VALUES:
        want(marker in admin, f"参数档位 value 被改动：{marker!r}")

    return fails, (sum(len(v) for v in MUST_CONTAIN.values())
                   + 1 + len(FORBIDDEN_MODELS) + 2 + len(NUM_VALUES))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true", help="负向自检：空源码必须全红")
    args = ap.parse_args()

    if args.selftest:
        fails, required = check({k: "" for k in FILES})
        if len(fails) != required:
            print(f"[FAIL] 负向自检未全红：{len(fails)}/{required}")
            for f in fails[:3]:
                print("  ", f)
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
    print(f"PASS 模型拉取/候选/参数守卫：{checked}/{checked} 条判据通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
