"""照片预处理和抠图后处理，口径与训练脚本（锦鲤/scripts/segment.py、predict.py）逐行一致。

训练照片长边都是 750 像素、没有 EXIF；手机原图要先摆正、缩小，否则抠图和原图对不上。
"""

from __future__ import annotations

import io
import math

import cv2
import numpy as np
from PIL import Image, ImageOps

cv2.setNumThreads(1)  # 评分是后台活，同 torch / onnxruntime 只开 1 个线程

MAX_SIDE = 750
OUT_W, OUT_H = 256, 512
BG = (128, 128, 128)
ISNET_SIZE = (1024, 1024)


def normalize_input(image: Image.Image) -> Image.Image:
    """EXIF 摆正 → RGB → 长边大于 750 时 LANCZOS 缩到 750；返回的图不带 EXIF。"""
    im = ImageOps.exif_transpose(image).convert("RGB")
    w, h = im.size
    if max(w, h) > MAX_SIDE:
        s = MAX_SIDE / max(w, h)
        im = im.resize((max(1, round(w * s)), max(1, round(h * s))), Image.Resampling.LANCZOS)
    # 重新建一张图，丢掉 info 里残留的 EXIF / ICC 等元数据
    return Image.fromarray(np.asarray(im))


class Segmenter:
    """ISNet 抠图，直接跑 isnet-general-use.onnx，步骤同 rembg 2.0.88 的 DisSession.predict。"""

    def __init__(self, onnx_path):
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self._session = ort.InferenceSession(str(onnx_path), sess_options=opts,
                                             providers=["CPUExecutionProvider"])
        self._input = self._session.get_inputs()[0].name

    def mask(self, image: Image.Image) -> np.ndarray:
        """返回和输入同尺寸的 uint8 0/1 掩膜。"""
        im = image.convert("RGB")
        a = np.array(im.resize(ISNET_SIZE, Image.Resampling.LANCZOS))
        a = a / max(np.max(a), 1e-6) - 0.5
        x = np.expand_dims(a.transpose((2, 0, 1)), 0).astype(np.float32)
        pred = self._session.run(None, {self._input: x})[0][:, 0, :, :]
        ma, mi = np.max(pred), np.min(pred)
        # 预测图是常数时（如纯色图）除零得 NaN，转 uint8 后为 0 → 全空掩膜 → NO_FISH，不报警告
        with np.errstate(invalid="ignore", divide="ignore"):
            pred = np.squeeze((pred - mi) / (ma - mi))
            alpha = Image.fromarray((pred * 255).astype("uint8"), mode="L")
        alpha = alpha.resize(im.size, Image.Resampling.LANCZOS)
        return (np.array(alpha) > 127).astype(np.uint8)


def _clean(mask):
    """保留最大连通域并填洞；返回（掩膜，其余碎块面积 / 主体面积）。"""
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if n <= 1:
        return mask, 0
    k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    m = (lab == k).astype(np.uint8)
    ff = m.copy()
    h, w = m.shape
    pad = np.zeros((h + 2, w + 2), np.uint8)
    cv2.floodFill(ff, pad, (0, 0), 1)
    m = m | (1 - ff)
    others = stats[1:, cv2.CC_STAT_AREA].sum() - stats[k, cv2.CC_STAT_AREA]
    return m, others / max(1, stats[k, cv2.CC_STAT_AREA])


def _align(img, m):
    """主轴（PCA）转到竖直，头端（面积大）朝上；返回（图，掩膜，头尾比，细长比）。"""
    ys, xs = np.nonzero(m)
    cx, cy = xs.mean(), ys.mean()
    cov = np.cov(np.stack([xs - cx, ys - cy]))
    evals, evecs = np.linalg.eigh(cov)
    vx, vy = evecs[:, 1]
    angle = math.degrees(math.atan2(vy, vx)) - 90
    h, w = m.shape
    M = cv2.getRotationMatrix2D((cx, cy), angle, 1.0)
    cos, sin = abs(M[0, 0]), abs(M[0, 1])
    nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
    M[0, 2] += nw / 2 - cx
    M[1, 2] += nh / 2 - cy
    img_r = cv2.warpAffine(img, M, (nw, nh), flags=cv2.INTER_LINEAR, borderValue=BG)
    m_r = cv2.warpAffine(m, M, (nw, nh), flags=cv2.INTER_NEAREST, borderValue=0)
    ys, xs = np.nonzero(m_r)
    y0, y1 = ys.min(), ys.max()
    mid = (y0 + y1) / 2
    top, bot = (ys < mid).sum(), (ys >= mid).sum()
    head_ratio = max(top, bot) / max(1, min(top, bot))
    if bot > top:   # 头在下 -> 旋转 180°（不做镜像）
        img_r, m_r = img_r[::-1, ::-1].copy(), m_r[::-1, ::-1].copy()
    elong = math.sqrt(evals[1] / max(evals[0], 1e-6))
    return img_r, m_r, head_ratio, elong


def _crop(img, m):
    """按掩膜外接框裁切（留 4% 边），背景填中性灰，补成 1:2 后缩放到 256×512。"""
    ys, xs = np.nonzero(m)
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    mg = int(0.04 * (y1 - y0))
    out = np.full_like(img, BG)
    out[m > 0] = img[m > 0]
    h, w = m.shape
    y0, y1, x0, x1 = max(0, y0 - mg), min(h, y1 + mg + 1), max(0, x0 - mg), min(w, x1 + mg + 1)
    c = out[y0:y1, x0:x1]
    ch, cw = c.shape[:2]
    th, tw = max(ch, 2 * cw), max(cw, math.ceil(ch / 2))
    canvas = np.full((th, tw, 3), BG, np.uint8)
    oy, ox = (th - ch) // 2, (tw - cw) // 2
    canvas[oy:oy + ch, ox:ox + cw] = c
    return cv2.resize(canvas, (OUT_W, OUT_H), interpolation=cv2.INTER_AREA)


def crop_fish(image: Image.Image, mask: np.ndarray) -> tuple[np.ndarray | None, list[str]]:
    """返回（256×512 RGB 抠图，原因码列表）；有任一原因码时抠图为 None。阈值同 segment.py 的 process。"""
    img = np.array(image.convert("RGB"))
    m, frag = _clean(np.asarray(mask, dtype=np.uint8))
    h, w = m.shape
    area = m.sum() / (h * w)
    if area < 0.02:
        return None, ["NO_FISH"]
    ys, xs = np.nonzero(m)
    touches = ys.min() <= 1 or xs.min() <= 1 or ys.max() >= h - 2 or xs.max() >= w - 2
    img_r, m_r, head_ratio, elong = _align(img, m)
    reasons = []
    if area < 0.08:
        reasons.append("AREA_SMALL")
    elif area > 0.6:
        reasons.append("AREA_LARGE")
    if touches:
        reasons.append("TOUCHES_BORDER")
    if frag > 0.15:
        reasons.append("FRAGMENTS")
    if elong < 1.8:
        reasons.append("NOT_ELONGATED")
    if head_ratio < 1.08:
        reasons.append("HEAD_UNCERTAIN")
    if reasons:
        return None, reasons
    # 训练用的抠图按 JPEG 质量 95 存过盘，模型对这点差异也敏感，这里同样过一遍
    buf = io.BytesIO()
    Image.fromarray(_crop(img_r, m_r)).save(buf, "JPEG", quality=95)
    return np.array(Image.open(buf).convert("RGB")), reasons
