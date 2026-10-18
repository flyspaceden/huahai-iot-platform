"""只用合成图片测试分区和坐标，不外呼、读取凭据或连接数据库。"""

import hashlib
import io
import json
import random
import struct
import zlib
from dataclasses import FrozenInstanceError

import pytest
from PIL import Image, ImageFile

from huahai_iot_farm import pond_map_regions as regions


def picture(size=(512, 384), *, format="PNG", orientation=None):
    output = io.BytesIO()
    image = Image.new("RGB", size, "white")
    options = {}
    if orientation is not None:
        exif = Image.Exif()
        exif[274] = orientation
        options["exif"] = exif
    image.save(output, format=format, **options)
    return output.getvalue()


@pytest.fixture(scope="module")
def context():
    return regions.build_regions(picture())


def candidate(**changes):
    return {"crop_id": 1, "bbox": [0, 0, 1, 1], "code_text": "0034", "area_text": "24亩",
            "source_text": "0034 24亩", "uncertainties": ["原图局部模糊"], **changes}


def test_four_regions_geometry_bytes_hashes_and_immutable_context(context):
    raw = picture()
    assert context.original_size == (512, 384)
    assert context.image_sha256 == hashlib.sha256(raw).hexdigest()
    assert [view.bounds for view in context.views] == [
        (0, 0, 277, 208), (235, 0, 512, 208), (0, 176, 277, 384), (235, 176, 512, 384),
    ]
    assert isinstance(context.views, tuple)
    for index, view in enumerate(context.views, 1):
        assert view.crop_id == index and view.size == (3072, 2307)
        assert len(view.content) <= regions.MAX_IMAGE_BYTES
        assert hashlib.sha256(view.content).hexdigest() == view.sha256
        with Image.open(io.BytesIO(view.content)) as image:
            assert image.format == "PNG" and image.size == view.size
            image.verify()
    with pytest.raises(FrozenInstanceError):
        context.views[0].crop_id = 10
    assert raw == picture()


@pytest.mark.parametrize("size", [(1, 1), (255, 400)])
def test_small_image_keeps_single_original_size_png_and_identity_mapping(size):
    raw = picture(size, format="JPEG")
    context = regions.build_regions(raw)
    view, = context.views
    assert view.bounds == (0, 0, *size) and view.size == size
    item = candidate(crop_id=1, bbox=[0.1, 0.2, 0.8, 0.9])
    result = regions.project_candidate(item, context)
    assert result["bbox"] == pytest.approx(item["bbox"])
    assert result["uncertainties"] == item["uncertainties"] and "crop_id" not in result
    assert raw.startswith(b"\xff\xd8") and view.content.startswith(b"\x89PNG")
    assert regions.project_candidate(candidate(crop_id=None), context)["bbox"] is None
    missing = dict(item)
    missing.pop("crop_id")
    uncertain = regions.project_candidate(missing, context)
    assert uncertain["bbox"] is None and regions.LOCATION_INVALID in uncertain["uncertainties"]


def test_256_pixel_boundary_starts_four_regions():
    context = regions.build_regions(picture((256, 256)))
    assert len(context.views) == 4 and context.views[0].bounds == (0, 0, 139, 139)
    assert all(view.size == (3072, 3072) for view in context.views)


@pytest.mark.parametrize("crop_id", [1, 2, 3, 4])
def test_each_crop_endpoints_and_asymmetric_local_box_map_to_original(context, crop_id):
    view = context.views[crop_id - 1]
    left, top, right, bottom = view.bounds
    full = regions.project_candidate(candidate(crop_id=crop_id), context)
    assert full["bbox"] == [left / 512, top / 384, right / 512, bottom / 384]
    item = candidate(crop_id=crop_id, bbox=[0.2, 0.3, 0.8, 0.9])
    original = json.dumps(item, ensure_ascii=False)
    result = regions.project_candidate(item, context)
    assert result["bbox"] == pytest.approx([(left + 0.2 * 277) / 512, (top + 0.3 * 208) / 384,
                                           (left + 0.8 * 277) / 512, (top + 0.9 * 208) / 384])
    assert {key: value for key, value in result.items() if key != "bbox"} == {
        key: value for key, value in item.items() if key not in ("bbox", "crop_id")
    }
    assert json.dumps(item, ensure_ascii=False) == original


@pytest.mark.parametrize("crop_id", [None, True, False, 0, 5, -1, "1", 1.0])
def test_invalid_id_never_guesses_a_crop_and_keeps_other_evidence(context, crop_id):
    item = candidate(crop_id=crop_id)
    result = regions.project_candidate(item, context)
    assert result["bbox"] is None and "crop_id" not in result
    assert result["uncertainties"] == ["原图局部模糊", regions.LOCATION_INVALID]
    assert item["uncertainties"] == ["原图局部模糊"] and result["source_text"] == item["source_text"]


def test_missing_id_is_invalid_for_multiple_views(context):
    item = candidate()
    item.pop("crop_id")
    assert regions.project_candidate(item, context)["bbox"] is None


@pytest.mark.parametrize("box", [None, [], [0, 0, 1], [0, 0, 1, 1, 1], [False, 0, 1, 1],
                                 [0, 0, float("nan"), 1], [0, 0, 1, float("inf")],
                                 [0, 0, 10 ** 1000, 1],
                                 [-0.01, 0, 1, 1], [0, 0, 1.01, 1], [0, 0, 0, 1], [0, 1, 1, 0]])
def test_invalid_local_bbox_is_review_only(context, box):
    result = regions.project_candidate(candidate(bbox=box), context)
    assert result["bbox"] is None and regions.LOCATION_INVALID in result["uncertainties"]


def test_other_invalid_fields_are_not_repaired_or_swallowed(context):
    assert regions.project_candidate(candidate(code_text=77), context)["code_text"] == 77
    with pytest.raises(ValueError, match="CANDIDATE_INVALID"):
        regions.project_candidate(candidate(crop_id=None, uncertainties="invalid"), context)
    with pytest.raises(KeyError):
        regions.project_candidate({"bbox": None}, context)


def test_manifest_has_only_geometry_and_hashes_and_cannot_mutate_context(context):
    manifest = context.manifest()
    assert manifest["image_sha256"] == context.image_sha256
    assert set(manifest["views"][0]) == {"crop_id", "bounds", "size", "sha256"}
    assert "content" not in json.dumps(manifest) and "base64" not in json.dumps(manifest)
    manifest["views"][0]["bounds"][0] = 99
    assert context.views[0].bounds[0] == 0


@pytest.mark.parametrize("raw", [b"", b"not an image", picture((1, 1), format="BMP"),
                                 picture((1, 1))[:-8], picture((1, 1), format="JPEG")[:-2]])
def test_invalid_or_truncated_images_are_rejected(raw):
    with pytest.raises(ValueError, match="IMAGE_INVALID"):
        regions.build_regions(raw)


def test_pixel_limit_is_checked_before_decode_and_exif_orientation_fails_closed():
    raw = picture((1, 1))
    header = struct.pack(">IIBBBBB", 10001, 4000, 8, 2, 0, 0, 0)
    oversized = raw[:16] + header + struct.pack(">I", zlib.crc32(b"IHDR" + header)) + raw[33:]
    with pytest.raises(ValueError, match="PIXEL_LIMIT"):
        regions.build_regions(oversized)
    with pytest.raises(ValueError, match="ORIENTATION_UNSUPPORTED"):
        regions.build_regions(picture((1, 1), format="JPEG", orientation=6))


def test_strict_decoder_and_per_view_byte_limits_are_enforced(monkeypatch):
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", True)
    with pytest.raises(ValueError, match="STRICT_DECODE_REQUIRED"):
        regions.build_regions(picture((1, 1)))
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", False)
    raw = picture((1, 1), format="JPEG")
    monkeypatch.setattr(regions, "MAX_IMAGE_BYTES", len(raw))
    noisy = picture((255, 255))
    with pytest.raises(ValueError, match="IMAGE_INVALID"):
        regions.build_regions(noisy + b"x" * len(raw))
    noisy_image = Image.frombytes("RGB", (255, 255), random.Random(0).randbytes(255 * 255 * 3))
    output = io.BytesIO()
    noisy_image.save(output, format="JPEG", quality=10)
    compressed = output.getvalue()
    monkeypatch.setattr(regions, "MAX_IMAGE_BYTES", len(compressed))
    with pytest.raises(ValueError, match="VIEW_TOO_LARGE"):
        regions.build_regions(compressed)
