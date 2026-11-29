#!/usr/bin/env python3
"""用真实数据报告渲染非遗多维查询「前 / 后」截图。

输入是 ``_verify_scfy_multi_query.py`` 用公网真实接口生成的 JSON 报告；
渲染走 H5 的**真实 formatAnswer + 真实 CSS**（不是另画一份实现）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "docs" / "assets" / "scfy-multi-query" / "2026-11-29-real-data.json"
HTML = ROOT / "user-client" / "index.html"
OUT_DIR = ROOT / ".tmp_shots"

CHROME_CANDIDATES = [
    Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright" /
    "chromium_headless_shell-1243" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright" /
    "chromium_headless_shell-1234" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe",
]


def main() -> int:
    if not REPORT.exists():
        print("✗ 先跑 scripts/_verify_scfy_multi_query.py 生成真实数据报告")
        return 2
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    src = HTML.read_text(encoding="utf-8")
    styles = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", src, re.S))
    blocks = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", src, re.S)
    main_js = max(blocks, key=len).replace("</script", "<\\/script")

    before = report["before"]
    after_proj = report["after_project"]
    after_inh = report["after_inheritor"]
    after_web = report["after_web_fallback"]

    project_rows = [r for r in after_proj["results"] if r["kind"] == "project"]
    proj = project_rows[0]["fields"] if project_rows else {}
    inh_rows = [r for r in after_inh["results"] if r["kind"] == "inheritor"]
    inh = inh_rows[0]["fields"] if inh_rows else {}
    level_counts = (after_proj.get("stats") or {}).get("levelCount") or []
    lv = " / ".join(f"{r.get('level_name')} {r.get('num')}" for r in level_counts[:3])
    urls = [r["source"].get("url", "") for r in after_web["results"][:2]]

    md = f"""## 改动前 · 单接口只能拿整市州全量
| 调用 | 真实返回 | 问题 |
| --- | --- | --- |
| project_list_by_area(area=成都市) | totalCount {before.get('totalCount')}，本页 {before.get('pageRows')} 条 | 不带项目名过滤，用户要自己翻 |
| 同一接口加 level=county | 首条「{before['levelParamIgnored'].get('level=county首条')}」 | 与不传 level 完全一致 ⇒ 参数被静默忽略 |

## 改动后 · heritage_query 多维确定性查询
| 维度 | 输入 | 真实结果 | 数据来源 |
| --- | --- | --- | --- |
| 项目名称 + 地区 + 级别 | 蜀锦 / 成都市 / country | {proj.get('project_name')}（{proj.get('level_name')}，{proj.get('project_base_id')}） | scfy · project_list_by_area |
| 级别旁证 | country | {lv} | scfy · project_count_by_area |
| 传承人 | 樊德然 / 成都市 | {inh.get('name')}（{inh.get('level_name')}，{str(inh.get('id'))[:18]}…） | scfy · inheritor_list_by_area |

**结果逐字取自上游**，本地只做「删掉不匹配的行」，不新增任何字段。

## 联网兜底 · 接口未命中时标明来源
查询词：{after_web.get('searchQuery')}
来源：{ ' / '.join(urls) }
警告：{after_web['warnings'][-1] if after_web.get('warnings') else ''}
"""
    harness = f"""<!doctype html><html><head><meta charset="utf-8"><style>
{styles}
</style></head><body>
<div style="max-width:820px;margin:0 auto;padding:20px 16px 40px">
  <div style="font-size:13px;color:#666;margin-bottom:12px">
    全部数值来自 docs/assets/scfy-multi-query/2026-11-29-real-data.json（公网真实接口 + 真实联网检索）；
    气泡 HTML 由 index.html 的 formatAnswer 原样产出。
  </div>
  <div class="bubble"><div class="ans" id="answer"></div></div>
</div>
<script>
{main_js}
</script>
<script>
try{{ document.getElementById('answer').innerHTML = formatAnswer({json.dumps(md, ensure_ascii=False)}); }}
catch(e){{ document.body.insertAdjacentHTML('beforeend', '<div style="color:#c0392b">harness error: '+e+'</div>'); }}
</script>
</body></html>"""
    OUT_DIR.mkdir(exist_ok=True)
    page = OUT_DIR / "scfy_harness.html"
    page.write_text(harness, encoding="utf-8")
    png = OUT_DIR / "scfy-multi-query.png"
    chrome = next((p for p in CHROME_CANDIDATES if p.exists()), None)
    if not chrome:
        print("✗ 找不到 chrome-headless-shell")
        return 2
    r = subprocess.run([str(chrome), "--headless", "--disable-gpu", "--hide-scrollbars",
                        "--force-device-scale-factor=2", "--window-size=860,1100",
                        "--allow-file-access-from-files", "--virtual-time-budget=4000",
                        f"--screenshot={png}", page.as_uri()],
                       capture_output=True, text=True, timeout=120)
    if not png.exists():
        print("✗ 截图失败", r.stderr[-300:])
        return 1
    print(f"✓ {png}  ({png.stat().st_size} B)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
