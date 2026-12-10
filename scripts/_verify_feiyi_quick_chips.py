# -*- coding: utf-8 -*-
"""H5 非遗快捷问哨兵（2026-12-10）。

锁定：
  1. 四个快捷问使用「一张表 + 关键字段」问法；
  2. 点击快捷问强制 fast（thinking=false），不走全局思考开关；
  3. createRun 第 5 个参数 forceFast 真的落到 body.thinking=false；
  4. 快速模式 12s 预算配置存在。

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
    'data-feiyi="请用一张表汇总四川国家级非遗代表性项目',
    'data-feiyi="请用一张表列出四川各市州非遗代表性传承人数量前 10 名',
    'data-feiyi="请用一张表列出四川非遗工坊的市州分布',
    'data-feiyi="请用一张表列出四川文化生态保护区的名称、级别和一句简介',
    ">非遗概览</button>",
    ">传承人排行</button>",
    ">工坊分布</button>",
    ">生态保护区</button>",
    "oaSend({forceFast:true})",
    "var _forceFast = !!(opts && opts.forceFast);",
    "body.thinking = _forceFast ? false : thinkEnabled();",
    "(opts && opts.forceFast) ? {forceFast:true} : null",
)
MUST_FAST = ("agent_fast_deadline_seconds", "12.0")


def main() -> int:
    text = HTML.read_text(encoding="utf-8", errors="replace")
    fails = [m for m in MUST_HTML if m not in text]
    for m in MUST_HTML:
        print(("PASS " if m not in fails else "FAIL ") + m[:60])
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
