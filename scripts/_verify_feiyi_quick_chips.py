# -*- coding: utf-8 -*-
"""H5 非遗快捷问哨兵（2026-12-10，2026-12-10 晚第二次改口径）。

锁定：
  1. 四个快捷问使用「一张表 + 关键字段」问法；
  2. 点击快捷问**跟随用户「思考」开关**（不再写死 forceFast）；
  3. `forceFast` 这条通道本身仍可用（其它入口可能用），落到 body.thinking=false；
  4. 快速模式 12s 预算配置存在。

⚠️ 第 2 条是**改口径**：上一版写死 `oaSend({forceFast:true})`，导致「思考」开着也
永远看不到思考过程（快速模式按设计不外发 think.delta），且重问句在 12s 内写不完。
现在思考关（默认）仍是快速响应，思考开就走深度、能折叠看思考。

运行：
    ./agent/.venv/Scripts/python.exe scripts/_verify_feiyi_quick_chips.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "user-client" / "index.html"
sys.path.insert(0, str(ROOT / "agent"))

MUST_HTML = (
    'data-feiyi="请直接输出一张表，列出四川国家级非遗代表性项目',
    'data-feiyi="请用一张表列出四川各市州非遗代表性传承人数量前 10 名',
    'data-feiyi="请用一张表列出四川非遗工坊的市州分布',
    'data-feiyi="请用一张表列出四川文化生态保护区的名称、级别和一句简介',
    ">非遗概览</button>",
    ">传承人排行</button>",
    ">工坊分布</button>",
    ">生态保护区</button>",
    "        oaSend();",                      # 跟随思考开关
    "var _forceFast = !!(opts && opts.forceFast);",
    "body.thinking = _forceFast ? false : thinkEnabled();",
)
MUST_NOT_HTML = (
    "oaSend({forceFast:true})",   # 写死快速会让「思考」永远不显示
    "快捷问使用快速模式",          # 用户明确要求不再每次弹这个提示
)
MUST_FAST = ("agent_fast_deadline_seconds", "12.0")


def main() -> int:
    text = HTML.read_text(encoding="utf-8", errors="replace")
    fails = [m for m in MUST_HTML if m not in text]
    for m in MUST_HTML:
        print(("PASS " if m not in fails else "FAIL ") + m[:60])
    for m in MUST_NOT_HTML:
        ok = m not in text
        print(("PASS " if ok else "FAIL ") + "NOT " + m[:50])
        if not ok:
            fails.append(m)
    if fails:
        print(f"\nFAILED: {len(fails)} 项")
        return 1

    from aios_ai.config import settings
    fast_ok = settings.agent_fast_deadline_seconds == 12.0
    print(("PASS " if fast_ok else "FAIL ") +
          f"fast deadline = {settings.agent_fast_deadline_seconds}s")
    if not fast_ok:
        return 1
    print("\nALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
