"""【已被 _build_feiyi_pattern_v2.py 取代】从设计截图提取素材（低清、发糊）。

保留仅供追溯参考图坐标与熊猫抹除方法；2026-12-05 用户要求重做清晰纹样后，
实际出图脚本是 scripts/_build_feiyi_pattern_v2.py（矢量式绘制 + 原图背景）。

原脚本说明：从用户提供的蜀锦风设计参考图中提取装饰素材，保证花纹 1:1。

输入：user-client/assets/feiyi-shujin-ref.jpg（用户截图原文备份）
输出：
  user-client/assets/feiyi-stage-shujin.jpg  主图区（云纹/竹叶已烘焙进背景，熊猫已抹除）
  user-client/assets/feiyi-corner-left.png   左上角的芙蓉+竹叶+云纹（透明底）
  user-client/assets/feiyi-corner-right.png  右上角（透明底）
  user-client/assets/feiyi-input-bg.png      输入栏织锦花纹（文字/按钮已抹除）
  user-client/assets/feiyi-nav-bg.png        底部导航花纹（图标/文字已抹除）

可重复执行；只依赖 Pillow + OpenCV（用 py 启动器运行）。
"""
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "user-client" / "assets"
REF = ASSETS / "feiyi-shujin-ref.jpg"


def save_rgba(arr, name):
    Image.fromarray(arr, "RGBA").save(ASSETS / name, optimize=True)


def transparent_corners(ref):
    """按「与局部平滑背景的色差」生成 alpha，保留淡金细线，滤掉纸张噪点。"""
    for name, box in (
        ("feiyi-corner-left.png", (4, 3, 160, 62)),
        ("feiyi-corner-right.png", (299, 3, 455, 62)),
    ):
        crop = np.asarray(ref.crop(box).convert("RGB"), dtype=np.float32)
        blur = cv2.GaussianBlur(crop, (0, 0), 9)
        diff = np.linalg.norm(crop - blur, axis=2)
        alpha = np.clip((diff - 2.5) * 16, 0, 255).astype(np.uint8)
        # 纸张整体色偏不算花纹；只留线条/花瓣/叶片
        rgb = np.clip(crop, 0, 255).astype(np.uint8)
        save_rgba(np.dstack([rgb, alpha]), name)


def stage_background(ref, raw_bg):
    """把参考图主图区直接做成背景：花纹 1:1，熊猫用同源底图覆盖。

    ★ 抹除区域必须保留山水纹理：用 SIFT 把原底图对齐到参考主图，再做逐通道
      线性配色，最后羽化贴回。曲面拟合会抹平纹理，露出灰块；直接 inpaint
      会留下 X 形糊斑，都不能用。
    """
    stage = np.asarray(ref.crop((20, 145, 440, 560)).resize((420, 420)), dtype=np.uint8)
    bg = np.asarray(raw_bg.convert("RGB"))

    sift = cv2.SIFT_create(nfeatures=3000)
    k1, d1 = sift.detectAndCompute(cv2.cvtColor(stage, cv2.COLOR_RGB2GRAY), None)
    k2, d2 = sift.detectAndCompute(cv2.cvtColor(bg, cv2.COLOR_RGB2GRAY), None)
    good = [a for a, b in cv2.BFMatcher().knnMatch(d1, d2, k=2)
            if a.distance < 0.7 * b.distance]
    src = np.float32([k1[g.queryIdx].pt for g in good])
    dst = np.float32([k2[g.trainIdx].pt for g in good])
    homography, _ = cv2.findHomography(src, dst, cv2.RANSAC, 4)
    aligned = cv2.warpPerspective(bg, np.linalg.inv(homography), (420, 420)).astype(np.float32)

    yy, xx = np.mgrid[0:420, 0:420]
    valid = ~(
        ((xx < 145) & (yy < 105))
        | ((xx < 150) & (yy > 305))
        | ((xx > 285) & (yy > 305))
        | ((xx > 130) & (xx < 300) & (yy > 130) & (yy < 320))
    )
    fitted = np.zeros_like(aligned)
    for c in range(3):
        a, b = np.polyfit(aligned[:, :, c][valid], stage[:, :, c][valid], 1)
        fitted[:, :, c] = np.clip(aligned[:, :, c] * a + b, 0, 255)

    # 熊猫（含围巾与水面倒影）局部坐标 x145..285 / y145..300，边缘羽化
    mask = cv2.GaussianBlur(
        np.pad(np.ones((155, 140), np.float32), ((145, 420 - 300), (145, 420 - 285))),
        (0, 0), 6,
    )[:, :, None]
    out = stage.astype(np.float32) * (1 - mask) + fitted * mask
    Image.fromarray(np.clip(out, 0, 255).astype(np.uint8)).save(
        ASSETS / "feiyi-stage-shujin.jpg", quality=94, subsampling=0
    )


def page_background_assets(ref):
    """页面四周角花 + 贯穿背景的菱格暗纹（左右/上下对称）。"""
    for side in ("left", "right"):
        src = Image.open(ASSETS / f"feiyi-corner-{side}.png").convert("RGBA")
        src.transpose(Image.Transpose.FLIP_TOP_BOTTOM).save(
            ASSETS / f"feiyi-corner-{side}-bottom.png", optimize=True
        )

    # 取参考图输入栏中央的菱格织纹，四象限镜像成无缝平铺块
    # y 640..675 避开输入栏上下金边，否则平铺时出现横向接缝
    patch = np.asarray(ref.crop((175, 640, 235, 675)).resize((60, 60)).convert("RGB"),
                       dtype=np.float32)
    blur = cv2.GaussianBlur(patch, (0, 0), 8)
    diff = np.linalg.norm(patch - blur, axis=2)
    alpha = np.clip((diff - 1.2) * 10, 0, 90).astype(np.uint8)
    unit = np.dstack([patch.astype(np.uint8), alpha])
    tile = np.concatenate([
        np.concatenate([unit, unit[:, ::-1]], axis=1),
        np.concatenate([unit[::-1], unit[::-1, ::-1]], axis=1),
    ], axis=0)
    save_rgba(tile, "feiyi-bg-tile.png")


def decor_overlay(ref, box, zero_rects, name):
    """提取条纹/花朵等装饰为透明图层；图标/文字区域 alpha 清零，避免与真实控件重复。

    ★ 不用 inpaint：大面积文字修复会留下三角色块，透明叠加更干净。
    """
    crop = np.asarray(ref.crop(box).convert("RGB"), dtype=np.float32)
    blur = cv2.GaussianBlur(crop, (0, 0), 7)
    diff = np.linalg.norm(crop - blur, axis=2)
    alpha = np.clip((diff - 1.8) * 14, 0, 255).astype(np.uint8)
    for x1, y1, x2, y2 in zero_rects:
        alpha[y1:y2, x1:x2] = 0
    save_rgba(np.dstack([np.clip(crop, 0, 255).astype(np.uint8), alpha]), name)


def main():
    ref = Image.open(REF).convert("RGB")
    raw_bg = Image.open(ASSETS / "feiyi-jiuzhaigou.jpg").convert("RGB")
    transparent_corners(ref)
    page_background_assets(ref)
    stage_background(ref, raw_bg)
    # 输入栏：保留两端花朵+中央菱格，抹掉麦克风/占位文字/发送/加号
    decor_overlay(
        ref, (38, 632, 421, 683),
        [(26, 12, 46, 38), (58, 12, 126, 36), (260, 3, 303, 50), (320, 5, 358, 48)],
        "feiyi-input-bg.png",
    )
    # 底部导航：保留菱格暗纹、竹叶与芙蓉，抹掉五组图标+文字
    decor_overlay(
        ref, (0, 718, 459, 796),
        [(44, 8, 82, 62), (120, 8, 153, 62), (198, 8, 242, 62),
         (278, 8, 340, 62), (378, 8, 422, 62)],
        "feiyi-nav-bg.png",
    )
    print("assets written:", sorted(p.name for p in ASSETS.glob("feiyi-*")))


if __name__ == "__main__":
    main()
