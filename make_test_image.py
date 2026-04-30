"""生成一张带 Alpha 的彩色测试图：彩色渐变 + 圆形透明遮罩。"""
import numpy as np
from PIL import Image

W, H = 256, 256
xs = np.linspace(0, 1, W, dtype=np.float32)
ys = np.linspace(0, 1, H, dtype=np.float32)
xv, yv = np.meshgrid(xs, ys)

# 彩色渐变： R 横向, G 纵向, B 对角
r = (xv * 255).astype(np.uint8)
g = (yv * 255).astype(np.uint8)
b = (((xv + yv) * 0.5) * 255).astype(np.uint8)

# 圆形 alpha：圆内不透明，边缘软羽化
cx, cy = 0.5, 0.5
dist = np.sqrt((xv - cx) ** 2 + (yv - cy) ** 2)
a = np.clip((0.45 - dist) * 12, 0, 1)
a = (a * 255).astype(np.uint8)

rgba = np.dstack([r, g, b, a])
Image.fromarray(rgba, mode="RGBA").save("test_input.png")
print("test_input.png saved", rgba.shape)
