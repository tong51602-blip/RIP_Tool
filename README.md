# RIP Tool — ARGB → CMYKWA 分色工具

一个用 Python 写的轻量级打印机 RIP（Raster Image Processor）工具，把一张带 Alpha
通道的 ARGB 图像转成 **6 个 1-bit 黑白位图 TIFF 文件**，分别对应：

| 通道 | 含义 | 备注 |
|----|----|----|
| C  | 青色油墨   | 来自算法分色 |
| M  | 品红油墨   | 来自算法分色 |
| Y  | 黄色油墨   | 来自算法分色 |
| K  | 黑色油墨   | 来自 GCR 灰成分替换 |
| W  | 白色油墨   | 默认按 "亮度反向" 生成（深色处更厚白底） |
| A  | Alpha 印区 | 决定哪些像素需要喷墨；常作为切割轮廓 / 上光遮罩 |

输出 TIFF 中：**黑色像素 = 喷墨**，白色像素 = 不喷。在任何普通图像查看器里所见即所喷。

---

## 安装

```bash
pip install pillow numpy
pip install numba          # 可选，会把 Floyd-Steinberg 加速 ~50x
```

只需 Pillow + NumPy 即可运行；安装 numba 后大幅提速，建议生产环境安装。

---

## 用法

最简单的调用：

```bash
python rip_tool.py input.png
```

会在当前目录生成 6 个文件：`input_C.tif`、`input_M.tif`、`input_Y.tif`、`input_K.tif`、`input_W.tif`、`input_A.tif`。

完整参数：

```text
usage: rip_tool [-h] [-o OUTPUT_DIR] [-p PREFIX] [--dpi DPI] [--gcr GCR]
                [--white-mode {luminance,alpha,solid,none}]
                [--no-dither] [--soft-alpha]
                [--compression {group4,lzw,tiff_lzw,packbits,none}]
                input

input             输入图像路径(应含 alpha 通道, 推荐 PNG/TIFF)
-o, --output-dir  输出目录, 默认当前目录
-p, --prefix      输出文件前缀, 默认输入文件主名
--dpi             输出 DPI, 默认 600
--gcr             灰成分替换量 0..1, 默认 1.0(完全 GCR)
--white-mode      白墨生成方式: luminance/alpha/solid/none
--no-dither       关闭误差扩散, 改用 50% 硬阈值
--soft-alpha      A 通道也做半色调(默认硬阈值, 保持切割边沿锐利)
--compression     TIFF 压缩, 默认 group4(行业最常用)
```

常见示例：

```bash
# 720 DPI, 输出到 ./seps, 文件名前缀 job001
python rip_tool.py logo.png -o seps -p job001 --dpi 720

# 调低 GCR, 让画面更"鲜艳"(CMY 多, K 少)
python rip_tool.py logo.png --gcr 0.5

# UV 平板：满版铺白底
python rip_tool.py logo.png --white-mode solid

# 透明贴纸/即时预览：关闭抖动, 速度最快
python rip_tool.py logo.png --no-dither
```

---

## 算法说明

### 1. RGB → CMYK 算法分色 + GCR

经典的算法分色公式（Naive CMYK with Gray Component Replacement）：

```
C' = 1 - R / 255
M' = 1 - G / 255
Y' = 1 - B / 255
K  = gcr · min(C', M', Y')
C  = (C' - K) / (1 - K)
M  = (M' - K) / (1 - K)
Y  = (Y' - K) / (1 - K)
```

- `--gcr 1.0`: 完全 GCR，灰色成分用 K 替代，CMY 油墨用量最少。
- `--gcr 0.0`: 不抽黑，画面靠 CMY 表达灰色，色彩更"厚"但费墨。
- 实际生产请使用 ICC profile（本工具未实现，需自行接入 `littlecms`）。

### 2. W 白墨生成

`--white-mode luminance`（默认）：`W = (255 - 亮度) × Alpha`。
深色像素需要更厚白底来保证 CMYK 在深色介质上仍然可见，是 UV / DTG / 软包装常用做法。

`--white-mode alpha`：`W = Alpha`。整张印区铺一层白底。

`--white-mode solid`：`W = 255 × Alpha`。满版纯白。

`--white-mode none`：`W = 0`。仅占位文件。

### 3. A 印区遮罩

直接来自输入 Alpha；默认硬阈值二值化，避免切割边缘出现抖动噪点。
若需要软边羽化，可加 `--soft-alpha`。

### 4. Floyd-Steinberg 误差扩散

工业 RIP 最常用的 FM（频率调制）网点。误差按经典 7/16、3/16、5/16、1/16 模板扩散：

```
        *   7/16
3/16  5/16  1/16
```

加 `--no-dither` 切到 50% 阈值，速度最快但只适合纯黑白图。

---

## 作为库调用

```python
from rip_tool import rip_image

paths = rip_image(
    input_path="logo.png",
    output_dir="seps",
    prefix="job001",
    dpi=720,
    gcr=0.8,
    white_mode="luminance",
    dither=True,
)
print(paths)
# {'C': 'seps/job001_C.tif', 'M': '...', 'Y': '...', 'K': '...', 'W': '...', 'A': '...'}
```

---

## 局限与后续扩展方向

| 当前实现 | 工业级 RIP 还需要 |
|---|---|
| 算法分色 | ICC profile 色彩管理 (`littlecms` / `ImageCms`) |
| 单一 FM 网点 | AM 网点（角度+lpi）、混合网点、Stochastic |
| 单一 GCR | UCR / UCA / 黑版曲线、印量限制 (TIL) |
| 6 通道固定 | 可配置通道数（含 Lc/Lm/Or/Gr/Vi 等专色 / 浅色 / 金属色） |
| 单页 TIFF | 多页 TIFF / 统一作业票 / PJL / PrintTicket |

如需对接具体打印机（Epson F2100、Ricoh Ri、Mimaki UJF 等），常见做法是：
本工具产生 1-bit 分色 → 第三方打印机管理软件（OnyxRIP / Caldera / 自家驱动）打包发送。
