"""锦鲤品相评分：照片预处理与抠图后处理（合成图，不需要模型文件）。"""

import io
from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")
from PIL import Image, ImageDraw  # noqa: E402

from huahai_koi_scoring.prepare import Segmenter, crop_fish, normalize_input  # noqa: E402

ISNET = Path.home() / ".rembg/models/isnet-general-use/isnet-general-use.onnx"


def big_rotated():
    """4000×3000 存储图，左上角涂红，EXIF Orientation=6（显示时需顺时针转 90°）。"""
    im = Image.new("RGB", (4000, 3000), (40, 90, 140))
    ImageDraw.Draw(im).rectangle((0, 0, 400, 400), fill=(255, 0, 0))
    exif = Image.Exif()
    exif[0x0112] = 6
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=exif)
    buf.seek(0)
    return Image.open(buf)


def red_corner(im):
    a = np.asarray(im.convert("RGB")).astype(int)
    h, w = a.shape[:2]
    corners = {"top-left": a[5, 5], "top-right": a[5, w - 6],
               "bottom-left": a[h - 6, 5], "bottom-right": a[h - 6, w - 6]}
    return next(k for k, (r, g, b) in corners.items() if r > 200 and g < 60 and b < 60)


def synthetic_fish(canvas=(500, 350), fish=(120, 440), offset=(0, 0)):
    """合成俯拍图和掩膜。canvas=(高, 宽)；fish=(宽, 长)，竖直放置，上半身（头端）宽、下半身窄；
    offset=(上下, 左右) 偏移；fish=None 表示没有鱼。"""
    h, w = canvas
    image = Image.new("RGB", (w, h), (60, 110, 150))
    mask = Image.new("L", (w, h), 0)
    if fish is not None:
        fw, fl = fish
        cy, cx = h / 2 + offset[0], w / 2 + offset[1]
        for draw, color in ((ImageDraw.Draw(image), (230, 230, 225)), (ImageDraw.Draw(mask), 1)):
            draw.pieslice((cx - fw / 2, cy - fl / 2, cx + fw / 2, cy + fl / 2), 180, 360, fill=color)
            draw.pieslice((cx - fw * 0.3, cy - fl / 2, cx + fw * 0.3, cy + fl / 2), 0, 180, fill=color)
    return image, np.asarray(mask, dtype=np.uint8)


def test_normalize_applies_exif_and_shrinks():
    out = normalize_input(big_rotated())
    assert out.size == (562, 750) or out.size == (563, 750)
    assert not out.getexif()                                 # 不再带 EXIF
    assert red_corner(out) == "top-right"                    # 方向已摆正


def test_crop_fish_accepts_clean_overhead_shot():
    image, mask = synthetic_fish(canvas=(750, 500), fish=(120, 520), offset=(0, 0))
    crop, reasons = crop_fish(image, mask)
    assert reasons == [] and crop.shape == (512, 256, 3)


def test_crop_fish_rejections():
    assert crop_fish(*synthetic_fish(fish=None))[1] == ["NO_FISH"]
    assert "TOUCHES_BORDER" in crop_fish(*synthetic_fish(offset=(-300, 0)))[1]
    assert "AREA_SMALL" in crop_fish(*synthetic_fish(fish=(40, 170)))[1]
    assert "NOT_ELONGATED" in crop_fish(*synthetic_fish(fish=(300, 320)))[1]


@pytest.mark.skipif(not ISNET.exists(), reason="本机没有 isnet-general-use.onnx")
def test_segmenter_mask_shape():
    image, _ = synthetic_fish()
    m = Segmenter(ISNET).mask(image)
    assert m.shape == (500, 350) and m.dtype == np.uint8 and set(np.unique(m)) <= {0, 1}


def test_opencv_uses_one_thread(monkeypatch):
    """导入预处理模块时把 OpenCV 设成 1 个线程（评分是后台活）。

    macOS 的 GCD 后端 getNumThreads 不反映设定值，所以记下调用而不是读回线程数。"""
    import importlib

    from huahai_koi_scoring import prepare

    calls = []
    monkeypatch.setattr(cv2, "setNumThreads", calls.append)
    importlib.reload(prepare)
    assert calls == [1]
