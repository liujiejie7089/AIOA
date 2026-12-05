"""重做四川非遗租户的背景花色/蜀绣纹样（2026-12-05 四次反馈）。

旧做法：从 459px 的设计截图里抠花纹 → 放大后发糊、四角像贴纸、非遗识别弱。
新做法：用矢量式路径在 3× 分辨率绘制，再高质量降采样，输出清晰无缝纹样：
  - 蜀锦经纬菱格 + 回纹 + 竹叶 + 芙蓉 + 云纹（低饱和，非遗识别明确）
  - 四角装饰改为细线小纹样并大幅降低透明度，不再像独立贴纸
  - 主图改用原始 1920×1080 九寨沟底图，避免低清放大
输出沿用旧文件名，直接覆盖，前端无需改名。
"""
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
A = ROOT / "user-client" / "assets"
S = 3  # 先 3× 绘制再降采样，线条干净不发虚


def surface(w, h):
    return Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))


def finish(im, w, h, name):
    im.resize((w, h), Image.Resampling.LANCZOS).save(A / name, optimize=True)


def line(d, pts, color, width=1):
    d.line([(x * S, y * S) for x, y in pts], fill=color, width=max(1, int(width * S)), joint="curve")


def diamond(d, x, y, r, color, width=1):
    line(d, [(x, y - r), (x + r, y), (x, y + r), (x - r, y), (x, y - r)], color, width)


def huiwen(d, x, y, s, color):
    """回纹：方折螺旋，非遗窗棂语汇。"""
    p = [(x, y + s), (x, y), (x + s, y), (x + s, y + s),
         (x + s * .32, y + s), (x + s * .32, y + s * .34),
         (x + s * .72, y + s * .34), (x + s * .72, y + s * .7)]
    line(d, p, color, .9)


def bamboo(d, x, y, scale, color):
    """竹枝 + 三片尖叶，线描而非色块。"""
    line(d, [(x, y + 18 * scale), (x + 2 * scale, y + 6 * scale),
             (x + 7 * scale, y - 6 * scale)], color, 1.1)
    for dx, dy, rot in ((7, -6, -28), (2, 2, 18), (-5, -12, -52)):
        cx, cy = x + dx * scale, y + dy * scale
        ex = cx + (14 if rot < 0 else -12) * scale
        ey = cy + (-9 if rot < 0 else -5) * scale
        d.polygon([(cx * S, cy * S), (ex * S, ey * S),
                   ((cx + (ex - cx) * .3 + 4) * S, (cy + (ey - cy) * .75) * S)], fill=color)


def hibiscus(d, x, y, r, color, core):
    """芙蓉花：五瓣细线 + 花心，蜀锦常见纹样。"""
    for i in range(5):
        import math
        a = math.pi * 2 * i / 5 - math.pi / 2
        cx, cy = x + math.cos(a) * r * .56, y + math.sin(a) * r * .56
        d.ellipse(((cx - r * .48) * S, (cy - r * .48) * S,
                   (cx + r * .48) * S, (cy + r * .48) * S), outline=color, width=max(1, S))
    d.ellipse(((x - r * .18) * S, (y - r * .18) * S,
               (x + r * .18) * S, (y + r * .18) * S), fill=core)


def cloud(d, x, y, s, color):
    """如意云头：三段圆弧收尾。"""
    d.arc(((x - s) * S, (y - s * .55) * S, (x + s * .3) * S, (y + s * .55) * S),
          200, 340, fill=color, width=max(1, S))
    d.arc(((x - s * .2) * S, (y - s * .38) * S, (x + s * .75) * S, (y + s * .4) * S),
          210, 350, fill=color, width=max(1, S))
    line(d, [(x - s, y + s * .3), (x + s * .45, y + s * .3)], color, .9)


def tile():
    """240×240 无缝底纹：蜀锦菱格 + 回纹 + 竹叶 + 芙蓉，四象限镜像保证无缝。"""
    w = h = 120
    im = surface(w, h)
    d = ImageDraw.Draw(im)
    gold = (188, 148, 82, 120)
    ink = (47, 93, 80, 185)
    red = (178, 58, 72, 160)

    # 经纬菱格：两组交叉细线，间隔 20px
    for k in range(-h, w + h, 20):
        line(d, [(k, 0), (k + h, h)], gold, .6)
        line(d, [(k, h), (k + h, 0)], gold, .6)
    for x in range(0, w, 40):
        for y in range(0, h, 40):
            diamond(d, x + 20, y + 20, 7, (188, 148, 82, 140), .6)

    # 纹样：画在四象限镜像位置，跨边界自动接续
    for ox in (-w, 0, w):
        for oy in (-h, 0, h):
            huiwen(d, ox + 6, oy + 6, 15, ink)
            bamboo(d, ox + 84, oy + 18, .62, ink)
            hibiscus(d, ox + 30, oy + 72, 11, red, (188, 148, 82, 60))
            cloud(d, ox + 88, oy + 88, 12, (188, 148, 82, 150))
    finish(im, 240, 240, "feiyi-bg-tile.png")


def corners():
    """细线角花：云头+竹叶+小芙蓉，透明度低，融进底纹而非贴纸。"""
    w, h = 120, 46
    im = surface(w, h)
    d = ImageDraw.Draw(im)
    gold = (188, 148, 82, 78)
    ink = (47, 93, 80, 62)
    red = (178, 58, 72, 52)
    cloud(d, 22, 17, 16, gold)
    bamboo(d, 62, 8, .90, ink)
    hibiscus(d, 103, 25, 7, red, (188, 148, 82, 80))
    line(d, [(6, 41), (44, 41)], (188, 148, 82, 55), .8)
    finish(im, 240, 92, "feiyi-corner-left.png")

    mirror = Image.open(A / "feiyi-corner-left.png").transpose(
        Image.Transpose.FLIP_LEFT_RIGHT)
    mirror.save(A / "feiyi-corner-right.png", optimize=True)
    flip = Image.open(A / "feiyi-corner-left.png").transpose(
        Image.Transpose.FLIP_TOP_BOTTOM)
    flip.save(A / "feiyi-corner-left-bottom.png", optimize=True)
    Image.open(A / "feiyi-corner-right.png").transpose(
        Image.Transpose.FLIP_TOP_BOTTOM).save(A / "feiyi-corner-right-bottom.png", optimize=True)


def input_bar():
    """输入栏：清晰的金边 + 菱格织纹 + 两端竹叶芙蓉，不含任何文字/图标。"""
    w, h = 600, 50
    im = surface(w, h)
    d = ImageDraw.Draw(im)
    gold = (188, 148, 82, 190)
    faint = (188, 148, 82, 120)
    ink = (47, 93, 80, 120)
    red = (178, 58, 72, 110)
    d.rounded_rectangle((1 * S, 1 * S, (w - 2) * S, (h - 2) * S),
                        radius=22 * S, outline=gold, width=2 * S)
    for k in range(-h, w + h, 18):
        line(d, [(k, 4), (k + h - 8, h - 4)], faint, .55)
        line(d, [(k, h - 4), (k + h - 8, 4)], faint, .55)
    bamboo(d, 28, 6, .85, ink)
    hibiscus(d, 55, 28, 10, red, (188, 148, 82, 150))
    bamboo(d, w - 50, 8, .85, ink)
    hibiscus(d, w - 25, 28, 10, red, (188, 148, 82, 150))
    finish(im, 1200, 100, "feiyi-input-bg.png")


def nav():
    """导航透明花纹层：竹叶/芙蓉/菱格，图标文字区域保持全透明。"""
    w, h = 459, 78
    im = surface(w, h)
    d = ImageDraw.Draw(im)
    ink = (47, 93, 80, 78)
    red = (178, 58, 72, 70)
    gold = (188, 148, 82, 62)
    for k in range(-h, w + h, 15):
        line(d, [(k, 0), (k + h, h)], gold, .5)
        line(d, [(k, h), (k + h, 0)], gold, .5)
    bamboo(d, 160, 4, .72, ink)
    bamboo(d, 240, 6, .68, ink)
    bamboo(d, 400, 4, .78, ink)
    hibiscus(d, 355, 48, 13, red, (188, 148, 82, 100))
    for x1, x2 in ((44, 82), (120, 153), (198, 242), (278, 340), (378, 422)):
        d.rectangle((x1 * S, 0, x2 * S, h * S), fill=(0, 0, 0, 0))
    finish(im, 918, 156, "feiyi-nav-bg.png")


def stage():
    """用户 2026-12-05 再次指定 jiuzhaigou161.jpg 作背景。

    上传图与 `assets/feiyi-jiuzhaigou.jpg` 像素完全一致（1920×1080，diff=0）。
    这里直接复制原图，不再中心裁方/罩色，保证「背景就是这张图」。
    """
    src = Image.open(A / "feiyi-jiuzhaigou.jpg")
    src.save(A / "feiyi-stage-shujin.jpg", quality=95, subsampling=0)


def bamboo_and_leaf():
    """电脑端熊猫旁的白描竹枝 + 飘落竹叶，透明底、清晰不糊。"""
    w, h = 200, 400
    im = surface(w, h)
    d = ImageDraw.Draw(im)
    ink = (47, 93, 80, 165)
    soft = (62, 122, 90, 115)
    for bx, lean in ((58, 14), (138, -10)):
        line(d, [(bx, h - 8), (bx + lean * .5, h * .55), (bx + lean, 18)], ink, 2.4)
        for t in (0.18, 0.36, 0.54, 0.72):
            y = h * t
            x = bx + lean * (1 - t)
            line(d, [(x - 6, y), (x + 6, y)], ink, 1.6)
            side = 1 if int(t * 100) % 2 else -1
            d.polygon([(x * S, y * S),
                       ((x + side * 46) * S, (y - 22) * S),
                       ((x + side * 10) * S, (y + 4) * S)], fill=soft)
            d.polygon([(x * S, (y + 10) * S),
                       ((x - side * 38) * S, (y + 34) * S),
                       ((x - side * 8) * S, (y + 13) * S)], fill=soft)
    finish(im, 400, 800, "feiyi-bamboo.png")

    leaf = surface(40, 24)
    ld = ImageDraw.Draw(leaf)
    ld.polygon([(2 * S, 20 * S), (34 * S, 4 * S), (12 * S, 19 * S)], fill=(62, 122, 90, 170))
    finish(leaf, 80, 48, "feiyi-leaf.png")


def main():
    tile()
    corners()
    input_bar()
    nav()
    stage()
    bamboo_and_leaf()
    print("v2 assets written")


if __name__ == "__main__":
    main()
