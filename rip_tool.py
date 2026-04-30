#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rip_tool.py — 打印机 RIP 工具

功能：
    输入：带透明通道的 ARGB 图像（PNG / TIFF / TGA 等）
    输出：CMYKWA 六个通道的 1-bit 黑白位图（TIFF）

通道含义：
    C — 青色油墨
    M — 品红油墨
    Y — 黄色油墨
    K — 黑色油墨
    W — 白色油墨（UV / DTG / 软包装常用，本工具默认按 "亮度反向" 生成）
    A — Alpha 印刷遮罩（决定哪些区域需要喷墨，常用于异形切割 / 上光）

算法：
    1. RGB → CMYK ：算法分色 + GCR (灰成分替换)
    2. W 通道     ：根据图像亮度反向生成，再用 Alpha 遮罩
    3. A 通道     ：直接来自输入 Alpha（默认硬阈值，保持锐利切割边缘）
    4. 半色调     ：Floyd-Steinberg 误差扩散 (默认) 或 50% 阈值

依赖：
    pip install pillow numpy
    pip install numba           # 可选，约 50x 加速 Floyd-Steinberg

CLI 用法：
    python rip_tool.py input.png
    python rip_tool.py input.png -o ./seps -p job001 --dpi 720
    python rip_tool.py input.png --no-dither
    python rip_tool.py input.png --white-mode solid --gcr 0.8
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Dict

import numpy as np
from PIL import Image

# ----------------------------------------------------------------------------- #
# 可选 numba 加速：若已安装则 JIT 编译核心循环
# ----------------------------------------------------------------------------- #
try:
    from numba import njit  # type: ignore
    HAVE_NUMBA = True
except ImportError:                                                          # pragma: no cover
    HAVE_NUMBA = False

    def njit(*args, **kwargs):                                               # type: ignore
        """numba 缺失时的占位装饰器：直接返回原函数。"""
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return args[0]

        def _decorator(func):
            return func
        return _decorator


# ----------------------------------------------------------------------------- #
# 颜色空间转换
# ----------------------------------------------------------------------------- #
def rgb_to_cmyk(rgb: np.ndarray, gcr: float = 1.0) -> np.ndarray:
    """RGB(0..255) → CMYK(0..255)，含 GCR 灰成分替换。

    参数:
        rgb : (H,W,3) uint8
        gcr : 0..1，1 表示完全 GCR（最大黑色油墨替换）；
              0 表示完全 UCR off（不抽黑），CMY 表达全部颜色
    返回:
        (H,W,4) uint8 顺序 C, M, Y, K
    """
    rgb_f = rgb.astype(np.float32) / 255.0
    c1 = 1.0 - rgb_f[..., 0]
    m1 = 1.0 - rgb_f[..., 1]
    y1 = 1.0 - rgb_f[..., 2]

    k_full = np.minimum(np.minimum(c1, m1), y1)
    k = k_full * float(gcr)

    denom = 1.0 - k
    safe = denom > 1e-6
    inv = np.where(safe, 1.0 / np.where(safe, denom, 1.0), 0.0)

    c = (c1 - k) * inv
    m = (m1 - k) * inv
    y = (y1 - k) * inv

    out = np.stack([c, m, y, k], axis=-1)
    return (np.clip(out, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)


def generate_white(rgb: np.ndarray, alpha: np.ndarray, mode: str = "luminance") -> np.ndarray:
    """生成白墨 W 通道。

    mode:
        luminance — W = 255 - L (亮度反向)，深色处更厚白墨用于增强彩色饱和
        alpha    — W 直接 = Alpha 强度（按印区铺满白底）
        solid    — W = 255（满版白底，再受 alpha 遮罩）
        none     — W = 0（不喷白）
    """
    h, w = rgb.shape[:2]
    if mode == "luminance":
        l = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
        white = 255.0 - l.astype(np.float32)
    elif mode == "alpha":
        white = alpha.astype(np.float32)
    elif mode == "solid":
        white = np.full((h, w), 255.0, dtype=np.float32)
    elif mode == "none":
        white = np.zeros((h, w), dtype=np.float32)
    else:
        raise ValueError(f"未知白墨模式: {mode}")

    # 任何模式下，白墨都不能跑出印区（受 alpha 限制）
    white *= alpha.astype(np.float32) / 255.0
    return np.clip(white, 0, 255).astype(np.uint8)


# ----------------------------------------------------------------------------- #
# Floyd-Steinberg 误差扩散
# ----------------------------------------------------------------------------- #
@njit(cache=True)
def _fs_kernel(arr: np.ndarray) -> np.ndarray:
    """就地修改 arr，arr 是 float32 (H,W)，最终阈值化前的累积值。"""
    h, w = arr.shape
    for y in range(h):
        for x in range(w):
            old = arr[y, x]
            new = 255.0 if old >= 127.5 else 0.0
            err = old - new
            arr[y, x] = new
            if x + 1 < w:
                arr[y, x + 1] += err * 0.4375          # 7/16
            if y + 1 < h:
                if x > 0:
                    arr[y + 1, x - 1] += err * 0.1875  # 3/16
                arr[y + 1, x] += err * 0.3125          # 5/16
                if x + 1 < w:
                    arr[y + 1, x + 1] += err * 0.0625  # 1/16
    return arr


def floyd_steinberg(img: np.ndarray) -> np.ndarray:
    """对单通道 uint8 图执行 FS 误差扩散，返回 0/255 二值数组。"""
    buf = img.astype(np.float32).copy()
    _fs_kernel(buf)
    return np.where(buf >= 127.5, 255, 0).astype(np.uint8)


def threshold_50(img: np.ndarray, level: int = 127) -> np.ndarray:
    """50% 阈值二值化。"""
    return np.where(img >= level, 255, 0).astype(np.uint8)


# ----------------------------------------------------------------------------- #
# 1-bit TIFF 输出
# ----------------------------------------------------------------------------- #
def save_1bit_tiff(arr: np.ndarray, path: str, dpi: int = 600,
                   compression: str = "group4") -> None:
    """保存 0/255 的 uint8 数组为 1-bit TIFF。

    约定：油墨喷射处显示为 BLACK（值 0），无墨处为 WHITE（值 255）。
    这样在普通图像查看器中打开时，所见即所喷。
    """
    inverted = np.where(arr >= 127, 0, 255).astype(np.uint8)
    img = Image.fromarray(inverted, mode="L").convert("1", dither=Image.NONE)
    save_kwargs = {"format": "TIFF", "dpi": (dpi, dpi)}
    if compression and compression.lower() != "none":
        save_kwargs["compression"] = compression
    img.save(path, **save_kwargs)


# ----------------------------------------------------------------------------- #
# 主流程
# ----------------------------------------------------------------------------- #
def rip_image(input_path: str,
              output_dir: str = ".",
              prefix: str | None = None,
              dpi: int = 600,
              gcr: float = 1.0,
              white_mode: str = "luminance",
              dither: bool = True,
              hard_alpha: bool = True,
              compression: str = "group4",
              verbose: bool = True) -> Dict[str, str]:
    """执行 ARGB → CMYKWA 分色与半色调，返回 {通道名: 文件路径}。"""

    def log(msg):
        if verbose:
            print(msg, flush=True)

    log(f"[读取] {input_path}")
    src = Image.open(input_path)
    if src.mode != "RGBA":
        if src.mode in ("LA", "PA") or "A" in src.mode:
            src = src.convert("RGBA")
        else:
            log(f"[警告] 输入图像无 Alpha 通道(mode={src.mode})，按全不透明处理。")
            src = src.convert("RGBA")
    arr = np.array(src)
    rgb, alpha = arr[..., :3], arr[..., 3]
    h, w = rgb.shape[:2]
    log(f"[尺寸] {w} x {h} 像素")

    log(f"[分色] RGB → CMYK  (GCR={gcr:.2f})")
    cmyk = rgb_to_cmyk(rgb, gcr=gcr)

    # 任何油墨都不能跑出印区
    alpha_norm = alpha.astype(np.float32) / 255.0
    cmyk_masked = (cmyk.astype(np.float32) *
                   alpha_norm[..., None]).astype(np.uint8)

    log(f"[分色] 生成 W 通道 (mode={white_mode})")
    white = generate_white(rgb, alpha, mode=white_mode)

    a_chan = alpha  # A 通道直接来自输入 alpha

    if dither:
        log("[半色调] Floyd-Steinberg 误差扩散" +
            ("  [numba 加速]" if HAVE_NUMBA else "  [纯 Python，建议 pip install numba]"))
        process = floyd_steinberg
    else:
        log("[半色调] 50% 阈值（无抖动）")
        process = threshold_50

    channels = {
        "C": cmyk_masked[..., 0],
        "M": cmyk_masked[..., 1],
        "Y": cmyk_masked[..., 2],
        "K": cmyk_masked[..., 3],
        "W": white,
        "A": a_chan,
    }

    base = prefix or os.path.splitext(os.path.basename(input_path))[0]
    os.makedirs(output_dir, exist_ok=True)

    out_paths: Dict[str, str] = {}
    for name, data in channels.items():
        t0 = time.perf_counter()
        if name == "A" and hard_alpha:
            # A 一般是切割轮廓，硬阈值更合适；此举保持边缘锐利
            bilevel = threshold_50(data)
        else:
            bilevel = process(data)
        out_path = os.path.join(output_dir, f"{base}_{name}.tif")
        save_1bit_tiff(bilevel, out_path, dpi=dpi, compression=compression)
        coverage = (bilevel > 127).sum() / bilevel.size * 100.0
        log(f"        [{name}] 覆盖率 {coverage:5.1f}%  耗时 {time.perf_counter()-t0:5.2f}s  → {out_path}")
        out_paths[name] = out_path

    log(f"[完成] 共生成 {len(out_paths)} 个 1-bit TIFF, DPI={dpi}, 压缩={compression}")
    return out_paths


# ----------------------------------------------------------------------------- #
# CLI 入口
# ----------------------------------------------------------------------------- #
def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="rip_tool",
        description="打印机 RIP 工具：ARGB 图像 → CMYKWA 六通道 1-bit 黑白位图(TIFF)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python rip_tool.py logo.png\n"
            "  python rip_tool.py logo.png -o seps -p job001 --dpi 720\n"
            "  python rip_tool.py logo.png --white-mode solid --gcr 0.8\n"
            "  python rip_tool.py logo.png --no-dither\n"
        ),
    )
    p.add_argument("input", help="输入图像路径(应含 alpha 通道, 推荐 PNG/TIFF)")
    p.add_argument("-o", "--output-dir", default=".", help="输出目录, 默认当前目录")
    p.add_argument("-p", "--prefix", default=None, help="输出文件前缀, 默认输入文件主名")
    p.add_argument("--dpi", type=int, default=600, help="输出 DPI, 默认 600")
    p.add_argument("--gcr", type=float, default=1.0,
                   help="灰成分替换量 0..1, 默认 1.0(完全 GCR)")
    p.add_argument("--white-mode", choices=["luminance", "alpha", "solid", "none"],
                   default="luminance", help="白墨生成方式, 默认 luminance")
    p.add_argument("--no-dither", action="store_true",
                   help="不做误差扩散, 改用 50%% 阈值化")
    p.add_argument("--soft-alpha", action="store_true",
                   help="A 通道也使用误差扩散(默认硬阈值, 保持切割边缘锐利)")
    p.add_argument("--compression", default="group4",
                   choices=["group4", "lzw", "tiff_lzw", "packbits", "none"],
                   help="TIFF 压缩方式, 默认 group4")
    return p


def main(argv=None) -> int:
    args = _build_parser().parse_args(argv)
    if not os.path.isfile(args.input):
        print(f"[错误] 找不到输入文件: {args.input}", file=sys.stderr)
        return 2
    if not (0.0 <= args.gcr <= 1.0):
        print("[错误] --gcr 必须在 [0, 1]", file=sys.stderr)
        return 2

    rip_image(
        input_path=args.input,
        output_dir=args.output_dir,
        prefix=args.prefix,
        dpi=args.dpi,
        gcr=args.gcr,
        white_mode=args.white_mode,
        dither=not args.no_dither,
        hard_alpha=not args.soft_alpha,
        compression=args.compression,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
