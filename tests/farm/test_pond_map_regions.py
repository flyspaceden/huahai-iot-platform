"""只用合成图片测试分区和坐标，不外呼、读取凭据或连接数据库。"""

import hashlib
import io
import json
import random
import struct
import zlib
from dataclasses import FrozenInstanceError

import pytest
from PIL import Image, ImageFile, JpegImagePlugin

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


@pytest.fixture(scope="module", params=[(512, 384), (384, 512)])
def context(request):
    return regions.build_regions(picture(request.param))


def candidate(**changes):
    return {"crop_id": 1, "bbox": [0, 0, 1, 1], "code_text": "0034", "area_text": "24亩",
            "source_text": "0034 24亩", "uncertainties": ["原图局部模糊"], **changes}


def test_six_cell_geometry_bytes_hashes_and_immutable_context(context):
    width, height = context.original_size
    raw = picture((width, height))
    assert context.image_sha256 == hashlib.sha256(raw).hexdigest()
    cores = [(0, 0, 170, 192), (170, 0, 341, 192), (341, 0, 512, 192),
             (0, 192, 170, 384), (170, 192, 341, 384), (341, 192, 512, 384)]
    crops = [(0, 0, 187, 212), (152, 0, 359, 212), (323, 0, 512, 212),
             (0, 172, 187, 384), (152, 172, 359, 384), (323, 172, 512, 384)]
    sizes = [(187, 212), (207, 212), (189, 212)] * 2
    if width < height:
        cores = [(0, 0, 192, 170), (192, 0, 384, 170), (0, 170, 192, 341),
                 (192, 170, 384, 341), (0, 341, 192, 512), (192, 341, 384, 512)]
        crops = [(0, 0, 212, 187), (172, 0, 384, 187), (0, 152, 212, 359),
                 (172, 152, 384, 359), (0, 323, 212, 512), (172, 323, 384, 512)]
        sizes = [(212, 187)] * 2 + [(212, 207)] * 2 + [(212, 189)] * 2
    assert [view.bounds for view in context.views] == crops
    assert [view.core_bounds for view in context.views] == cores
    assert isinstance(context.views, tuple)
    for index, view in enumerate(context.views, 1):
        assert view.crop_id == index and view.size == sizes[index - 1]
        assert 0 < view.size[0] * view.size[1] <= regions.MAX_IMAGE_PIXELS
        assert len(view.content) <= regions.MAX_IMAGE_BYTES
        assert hashlib.sha256(view.content).hexdigest() == view.sha256
        assert view.content_type == "image/jpeg"
        with Image.open(io.BytesIO(view.content)) as image:
            assert image.format == "JPEG" and image.size == view.size and image.mode == "RGB"
            assert JpegImagePlugin.get_sampling(image) == 0
            assert image.quantization[0][:8] == [2, 1, 1, 2, 2, 4, 5, 6]
            image.verify()
    with pytest.raises(FrozenInstanceError):
        context.views[0].crop_id = 10
    assert raw == picture((width, height))


@pytest.mark.parametrize("size", [(1, 1), (255, 400)])
def test_small_opaque_image_keeps_single_original_size_jpeg_and_identity_mapping(size):
    raw = picture(size, format="JPEG")
    context = regions.build_regions(raw)
    view, = context.views
    assert view.bounds == view.core_bounds == (0, 0, *size) and view.size == size
    item = candidate(crop_id=1, bbox=[0.1, 0.2, 0.8, 0.9])
    result = regions.project_candidate(item, context)
    assert result["bbox"] == pytest.approx(item["bbox"])
    assert result["uncertainties"] == item["uncertainties"] and "crop_id" not in result
    assert raw.startswith(b"\xff\xd8") and view.content.startswith(b"\xff\xd8")
    assert view.content_type == "image/jpeg"
    assert regions.project_candidate(candidate(crop_id=None), context)["bbox"] is None
    missing = dict(item)
    missing.pop("crop_id")
    uncertain = regions.project_candidate(missing, context)
    assert uncertain["bbox"] is None and regions.LOCATION_INVALID in uncertain["uncertainties"]


def test_256_pixel_boundary_starts_three_columns_two_rows_for_square():
    context = regions.build_regions(picture((256, 256)))
    assert len(context.views) == 6 and context.views[0].bounds == (0, 0, 94, 141)
    assert [view.core_bounds for view in context.views] == [
        (0, 0, 85, 128), (85, 0, 170, 128), (170, 0, 256, 128),
        (0, 128, 85, 256), (85, 128, 170, 256), (170, 128, 256, 256),
    ]
    assert [view.size for view in context.views] == [(94, 141), (103, 141), (95, 141)] * 2


@pytest.mark.parametrize("crop_id", [1, 2, 3, 4, 5, 6])
def test_each_crop_endpoints_and_asymmetric_local_box_map_to_original(context, crop_id):
    view = context.views[crop_id - 1]
    left, top, right, bottom = view.bounds
    width, height = context.original_size
    full = regions.project_candidate(candidate(crop_id=crop_id), context)
    assert full["bbox"] == [left / width, top / height, right / width, bottom / height]
    item = candidate(crop_id=crop_id, bbox=[0.2, 0.3, 0.8, 0.9])
    original = json.dumps(item, ensure_ascii=False)
    result = regions.project_candidate(item, context)
    assert result["bbox"] == pytest.approx([
        (left + 0.2 * (right - left)) / width, (top + 0.3 * (bottom - top)) / height,
        (left + 0.8 * (right - left)) / width, (top + 0.9 * (bottom - top)) / height,
    ])
    assert {key: value for key, value in result.items() if key != "bbox"} == {
        key: value for key, value in item.items() if key not in ("bbox", "crop_id")
    }
    assert json.dumps(item, ensure_ascii=False) == original


@pytest.mark.parametrize("crop_id", [None, True, False, 0, 7, 8, -1, "1", 1.0])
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
    assert manifest["profile"] == "native-grid6-jpeg95-444-alpha-png-v2"
    assert set(manifest["views"][0]) == {"crop_id", "bounds", "core_bounds", "size", "sha256", "content_type"}
    assert all(view["content_type"] == "image/jpeg" for view in manifest["views"])
    assert "content" not in manifest and all("content" not in view for view in manifest["views"])
    assert "base64" not in json.dumps(manifest)
    manifest["views"][0]["bounds"][0] = 99
    assert context.views[0].bounds[0] == 0


def test_random_dimensions_cores_cover_without_gaps_and_half_open_boundaries():
    rng = random.Random(0)
    sizes = [(1, 40000), (255, 1000), (256, 256), (257, 771), (771, 257)]
    sizes += [(rng.randrange(256, 6000), rng.randrange(256, 6000)) for _ in range(100)]
    for width, height in sizes:
        boxes = regions._region_bounds(width, height)
        assert len(boxes) == (1 if min(width, height) < 256 else 6)
        assert sum((core[2] - core[0]) * (core[3] - core[1]) for core, _ in boxes) == width * height
        for index, (core, crop) in enumerate(boxes):
            assert 0 <= crop[0] <= core[0] < core[2] <= crop[2] <= width
            assert 0 <= crop[1] <= core[1] < core[3] <= crop[3] <= height
            point = (core[0], core[1])
            owners = [i for i, (other, _) in enumerate(boxes)
                      if regions._owns_point(point, other, (width, height))]
            assert owners == [index]
            for other, _ in boxes[index + 1:]:
                assert (min(core[2], other[2]) <= max(core[0], other[0])
                        or min(core[3], other[3]) <= max(core[1], other[1]))
        xs = sorted({v for core, _ in boxes for v in (core[0], core[2])})
        ys = sorted({v for core, _ in boxes for v in (core[1], core[3])})
        xs += [(a + b) / 2 for a, b in zip(xs[:-1], xs[1:], strict=True)]
        ys += [(a + b) / 2 for a, b in zip(ys[:-1], ys[1:], strict=True)]
        for x in xs:
            for y in ys:
                assert sum(regions._owns_point((x, y), core, (width, height)) for core, _ in boxes) == 1
        assert regions._owns_point((width, height), boxes[-1][0], (width, height))


def test_overlap_observation_keeps_text_and_projected_box_but_requires_review(context):
    view = context.views[0]
    width, height = context.original_size
    horizontal = width >= height
    box = [175 / 187, 0.1, 181 / 187, 0.2] if horizontal else [0.1, 175 / 187, 0.2, 181 / 187]
    item = candidate(bbox=box)
    original = json.dumps(item, ensure_ascii=False)
    result = regions.project_candidate(item, context)
    assert result["bbox"] is not None
    assert result["source_text"] == item["source_text"] and result["code_text"] == item["code_text"]
    assert result["uncertainties"] == ["原图局部模糊", regions.OWNERSHIP_CONFLICT]
    assert result["bbox"] == pytest.approx([box[0] * view.bounds[2] / width, box[1] * view.bounds[3] / height,
                                           box[2] * view.bounds[2] / width, box[3] * view.bounds[3] / height])
    assert json.dumps(item, ensure_ascii=False) == original


def test_exact_core_boundaries_in_both_axes_and_intersection_have_one_owner(context):
    cases = [((170, 96), (1, 2), 2), ((85, 192), (1, 4), 4), ((170, 192), (1, 2, 4, 5), 5)]
    if context.original_size[0] < context.original_size[1]:
        cases = [((192, 85), (1, 2), 2), ((96, 170), (1, 3), 3), ((192, 170), (1, 2, 3, 4), 4)]
    for (x, y), ids, owner in cases:
        for crop_id in ids:
            view = context.views[crop_id - 1]
            left, top, right, bottom = view.bounds
            box = [(x - 1 - left) / (right - left), (y - 1 - top) / (bottom - top),
                   (x + 1 - left) / (right - left), (y + 1 - top) / (bottom - top)]
            result = regions.project_candidate(candidate(crop_id=view.crop_id, bbox=box), context)
            assert result["bbox"] is not None
            assert (regions.OWNERSHIP_CONFLICT in result["uncertainties"]) is (crop_id != owner)


def test_saved_three_strip_geometry_is_used_as_frozen_evidence_without_repartition():
    saved = {"profile": "native-jpeg95-444-alpha-png-v1", "original_size": [512, 384],
             "views": [{"crop_id": 1, "bounds": [0, 0, 187, 384],
                        "core_bounds": [0, 0, 170, 384], "size": [187, 384]},
                       {"crop_id": 2, "bounds": [152, 0, 359, 384],
                        "core_bounds": [170, 0, 341, 384], "size": [207, 384]},
                       {"crop_id": 3, "bounds": [323, 0, 512, 384],
                        "core_bounds": [341, 0, 512, 384], "size": [189, 384]}]}
    original = json.dumps(saved, sort_keys=True)
    views = tuple(regions.PondMapRegion(v["crop_id"], tuple(v["bounds"]), tuple(v["size"]), b"", "frozen",
                                       tuple(v["core_bounds"])) for v in saved["views"])
    context = regions.PondMapRegions((512, 384), "frozen", views)
    result = regions.project_candidate(candidate(crop_id=2, bbox=[0.2, 0.25, 0.8, 0.75]), context)
    assert result["bbox"] == pytest.approx([193.4 / 512, 0.25, 317.6 / 512, 0.75])
    assert result["uncertainties"] == ["原图局部模糊"]
    assert json.dumps(saved, sort_keys=True) == original


@pytest.mark.parametrize("kind", ["RGBA", "LA", "PALETTE", "RGB_TRNS"])
def test_actual_transparency_keeps_native_png_alpha_without_compositing(kind):
    if kind == "RGBA":
        source = Image.new("RGBA", (8, 4), (21, 43, 65, 255))
        source.putpixel((0, 0), (200, 100, 50, 0))
        source.putpixel((1, 1), (40, 70, 90, 128))
    elif kind == "LA":
        source = Image.new("LA", (8, 4), (80, 255))
        source.putpixel((0, 0), (30, 0))
    elif kind == "PALETTE":
        source = Image.new("P", (8, 4), 0)
        source.putpalette([21, 43, 65, 200, 100, 50] + [0] * (768 - 6))
        source.putpixel((0, 0), 1)
        source.info["transparency"] = 1
    else:
        source = Image.new("RGB", (8, 4), (21, 43, 65))
        source.putpixel((0, 0), (200, 100, 50))
        source.info["transparency"] = (200, 100, 50)
    output = io.BytesIO()
    source.save(output, format="PNG")
    raw = output.getvalue()
    context = regions.build_regions(raw)
    view, = context.views
    assert view.size == source.size and view.content_type == "image/png"
    with Image.open(io.BytesIO(raw)) as original, Image.open(io.BytesIO(view.content)) as encoded:
        assert encoded.format == "PNG" and encoded.mode == "RGBA"
        assert encoded.tobytes() == original.convert("RGBA").tobytes()
    assert context.image_sha256 == hashlib.sha256(raw).hexdigest()
    assert context.manifest()["views"][0]["content_type"] == "image/png"


def test_nominal_alpha_without_transparent_pixels_uses_rgb_jpeg():
    source = Image.new("RGBA", (8, 4), (21, 43, 65, 255))
    output = io.BytesIO()
    source.save(output, format="PNG")
    view, = regions.build_regions(output.getvalue()).views
    assert view.content_type == "image/jpeg"
    with Image.open(io.BytesIO(view.content)) as encoded:
        assert encoded.format == "JPEG" and encoded.mode == "RGB" and encoded.size == (8, 4)


def test_each_crop_reports_its_actual_native_format_when_only_one_contains_alpha():
    source = Image.new("RGBA", (512, 384), (21, 43, 65, 255))
    source.putpixel((0, 0), (200, 100, 50, 0))
    output = io.BytesIO()
    source.save(output, format="PNG")
    context = regions.build_regions(output.getvalue())
    assert [view.content_type for view in context.views] == ["image/png"] + ["image/jpeg"] * 5
    for view in context.views:
        left, top, right, bottom = view.bounds
        assert view.size == (right - left, bottom - top)
        with Image.open(io.BytesIO(view.content)) as encoded:
            assert encoded.size == view.size


@pytest.mark.parametrize("size", [(512, 384), (384, 512)])
def test_grid_crops_preserve_every_native_transparent_pixel_without_resize(size):
    width, height = size
    source = Image.frombytes("RGBA", size, random.Random(8).randbytes(width * height * 4))
    output = io.BytesIO()
    source.save(output, format="PNG")
    raw = output.getvalue()
    context = regions.build_regions(raw)
    for view in context.views:
        assert view.content_type == "image/png"
        with Image.open(io.BytesIO(view.content)) as encoded:
            assert encoded.size == source.crop(view.bounds).size
            assert encoded.tobytes() == source.crop(view.bounds).tobytes()
    assert context.image_sha256 == hashlib.sha256(raw).hexdigest()


def test_encoding_failure_is_a_fixed_safe_error(monkeypatch):
    raw = picture((8, 4))
    def fail(*args, **kwargs):
        raise OSError("codec-specific internal metadata")
    monkeypatch.setattr(Image.Image, "save", fail)
    with pytest.raises(ValueError) as caught:
        regions.build_regions(raw)
    assert str(caught.value) == "POND_MAP_REGION_VIEW_ENCODING_FAILED"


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
