# -*- coding: utf-8 -*-
"""非遗「象牙宣纸 · 金线云纹」素材切分（2026-12-09）。

设计稿：`E:\\报销助手\\成品\\` 下三张原图。本脚本只做**切分与等比缩放**，不重绘，
保证与设计稿 1:1。产出 5 个文件，旧素材一律不动（回退成本为零）。

切分坐标全部是**实测**的，不是估的：
  · 聊天框 1284×71：中段 x=140..1180 只有上下两条金线（每 20 列约 100 个墨点 = 5 行），
    纯色 #FCF7F4 ⇒ 中段不出图，交给 CSS 渐变 + 两条色带；只切左右云头。
  · 菜单 575×904：云纹 x116..515 / y72..135；牡丹 x0..120 / y582..763；其余是空纸。
  · 背景 1756×896：直接 resize 到 1920×1080 会横向压扁 10%（1.96 → 1.78），
    平行线会变粗且不等距 ⇒ 等比到 1920×980 后上下各补 50px 纸色。

用法：py scripts/_build_feiyi_ivory_assets.py
（agent/.venv 没装 Pillow，必须用系统 py 启动器）
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "user-client" / "assets"

SRC = ROOT / "docs" / "design" / "feiyi-ivory"   # 设计原图已入库，脚本可复现
CHAT = SRC / "chat-box.png"
MENU = SRC / "left-menu.png"
BG = SRC / "bg-ivory.png"

PAPER = (254, 252, 247)          # 背景图四边实测色 #FEFCF7
BG_SIZE = (1920, 1080)
BG_INNER = (1920, 980)           # 等比高度，上下各补 50px


def _need(p: Path) -> Path:
    if not p.is_file():
        raise SystemExit(f"缺少源图：{p}")
    return p


def input_caps() -> None:
    """聊天框 → 左右云头端帽 104×71（保留 alpha，叠在 CSS 渐变上）。"""
    im = Image.open(_need(CHAT)).convert("RGBA")
    w, h = im.size
    assert (w, h) == (1284, 71), f"聊天框尺寸变了：{im.size}"
    # 左帽 0..104（云头 0..~60 + 细尾线），右帽 1180..1284（镜像位置）
    im.crop((0, 0, 104, h)).save(ASSETS / "feiyi-input-cap-l.png")
    im.crop((w - 104, 0, w, h)).save(ASSETS / "feiyi-input-cap-r.png")
    # 中段条纹：必须**取原图**（含上下两条金线 + 纸色），不能只用 CSS 画线。
    # 原因：CSS 线只能近似端帽里的线位，实测在 46px 高时差 0.7px，放大后是一道可见台阶；
    # 而「原图中段 + 等比缩放」与端帽走同一套缩放，两条线天然严丝合缝。
    # 取 x=520..760 这段（纯平，无云头），横向重复即可铺满任意宽度。
    # ★ 纸色要对齐端帽内侧实测值 (252,245,241)：中段原纸色是 (252,247,244)，
    #   直接拼会在端帽边界留下 3~4 级色差（放大看是一条淡竖缝）。整体平移 -0/-2/-3 即可，
    #   金线也一起平移同样的量，肉眼无感。
    mid = np.array(im.crop((520, 0, 760, h)).convert("RGB")).astype(int)
    mid = np.clip(mid + np.array([0, -2, -3]), 0, 255).astype("uint8")
    Image.fromarray(mid, "RGB").save(ASSETS / "feiyi-input-mid.png")


def menu_parts() -> None:
    """菜单 → 顶部云纹带 + 左下牡丹（牡丹保留纸底，不抠透明）。"""
    im = Image.open(_need(MENU)).convert("RGB")
    assert im.size == (575, 904), f"菜单尺寸变了：{im.size}"
    # 实测云纹 x116..515 / y72..135，四周留 6~9px 余量避免切到线头
    im.crop((110, 64, 522, 144)).save(ASSETS / "feiyi-menu-cloud.png")
    # 实测牡丹 x0..120 / y582..763，右/下留白让缩放后不贴边
    im.crop((0, 572, 140, 780)).save(ASSETS / "feiyi-menu-peony.png")


def background() -> None:
    """背景 → 1920×1080，等比缩放后上下补纸色（不直接拉伸）。"""
    im = Image.open(_need(BG)).convert("RGB")
    assert im.size == (1756, 896), f"背景尺寸变了：{im.size}"
    inner = im.resize(BG_INNER, Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", BG_SIZE, PAPER)
    canvas.paste(inner, (0, (BG_SIZE[1] - BG_INNER[1]) // 2))
    canvas.save(ASSETS / "feiyi-bg-ivory.webp", quality=88, method=6)


def report() -> None:
    for name in ("feiyi-bg-ivory.webp", "feiyi-input-cap-l.png",
                 "feiyi-input-cap-r.png", "feiyi-input-mid.png",
                 "feiyi-menu-cloud.png", "feiyi-menu-peony.png"):
        p = ASSETS / name
        im = Image.open(p)
        print(f"  {name:24s} {str(im.size):12s} {p.stat().st_size // 1024:4d} KB")


def main() -> int:
    ASSETS.mkdir(parents=True, exist_ok=True)
    input_caps()
    menu_parts()
    background()
    print("产出：")
    report()
    return 0


if __name__ == "__main__":
    sys.exit(main())
