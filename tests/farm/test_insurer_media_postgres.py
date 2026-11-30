"""保险查看的照片、报告和检测资料、文件凭据（第 2 期 Task 6）：
同公司没授权的塘的照片和资料，不出现在列表里，也换不到凭据；凭据只给本人本会话、120 秒内、授权仍在时用。
前提：本地专用测试库（已执行 070–074）。场景用 insurer_scene 的 ins；文件存在 scene 的 tmp_path。"""

import hashlib
import io
from uuid import uuid4

import psycopg
from insurer_scene import grant, ins, revoke, scene, second_insurer_client  # noqa: F401
from people_scene import OWNER_DSN, command, data, error

BASIC = ["PROFILE", "READINGS", "DEVICES", "WEATHER"]
INS = "/api/iot/farm/v1/insurer"


def _png(color):
    from PIL import Image

    raw = io.BytesIO()
    Image.new("RGB", (4, 4), color).save(raw, format="PNG")
    return raw.getvalue()


def _upload(ins, purpose, color):  # noqa: F811
    raw = _png(color)
    sha = hashlib.sha256(raw).hexdigest()
    ticket = data(ins.farm.post(ins.s.path("/media/upload-tickets"), json={
        "client_asset_id": str(uuid4()), "purpose": purpose, "content_type": "image/png",
        "byte_size": len(raw), "sha256": sha,
    }), 201)
    put = ins.farm.put(ticket["upload_url"], content=raw, headers={"Content-Type": "image/png"})
    assert put.status_code == 200
    data(ins.farm.post(ins.s.path(f"/media/{ticket['asset_id']}/complete"), json=command(sha256=sha)))
    return ticket["asset_id"], raw


def _photo(ins, unit_id, color):  # noqa: F811
    asset, raw = _upload(ins, "PHOTO", color)
    body = command(asset_id=asset, capture_kind="CAMERA", capture_at="2026-11-20T08:00:00+08:00",
                   time_source="DEVICE", latitude=30.1, longitude=120.1, coordinate_system="WGS84",
                   accuracy_m="5", note="塘边", **({"unit_id": unit_id} if unit_id else {}))
    data(ins.farm.post(ins.s.path("/photos"), json=body), 201)
    return asset, raw


def _lab(ins, title, units, color):  # noqa: F811
    from huahai_iot_farm.quality_report_models import LabSample

    asset, raw = _upload(ins, "LAB_REPORT", color)
    samples = [{
        "sample_id": str(uuid4()), "unit_id": unit, "batch_id": None,
        "sample": LabSample(sample_number=f"{title}{n}").model_dump(mode="json"),
        "results": [], "dirty_paths": ["sample.sample_number"],
    } for n, unit in enumerate(units)]
    created = data(ins.farm.post(ins.s.path("/lab-documents"), json=command(
        schema_version=2, expected_version=0, asset_id=asset, title=title, filename="lab.png",
        status="ACTIVE", samples=samples, reason="保险查看用例",
    )), 201)
    return created["document_id"], asset


def _plain(ins, title, category, scope_level, color, *, units=(), stations=()):  # noqa: F811
    """资质证照 / 其他资料（062 起）：不填样本，归属公司 / 基地 / 塘由 scope_level 决定。"""
    asset, raw = _upload(ins, "LAB_REPORT", color)
    created = data(ins.farm.post(ins.s.path("/lab-documents"), json=command(
        schema_version=2, expected_version=0, asset_id=asset, title=title, filename="doc.png",
        status="ACTIVE", samples=[], reason="保险查看用例", category=category, scope_level=scope_level,
        unit_ids=list(units), station_ids=list(stations),
    )), 201)
    return created["document_id"], asset, raw


def _report(ins, tmp_path, title, units, day):  # noqa: F811
    """不走生成任务，用属主连接直接插一份已生成的报告（报告行 + 第 1 版 + 已核验的 PDF 文件）。"""
    raw = b"%PDF-1.4\n% " + title.encode() + b"\n%%EOF\n"
    sha = hashlib.sha256(raw).hexdigest()
    report, asset = str(uuid4()), str(uuid4())
    with psycopg.connect(OWNER_DSN.read_text().strip()) as c:
        c.execute(
            "INSERT INTO farm.media_assets(asset_id,organization_id,uploaded_by,client_asset_id,"
            "object_key,sha256,content_type,byte_size,upload_state,upload_purpose) "
            "VALUES(%s,%s,%s,%s,%s,%s,'application/pdf',%s,'VERIFIED','QUALITY_REPORT')",
            (asset, ins.org, ins.person, str(uuid4()), asset, sha, len(raw)),
        )
        c.execute(
            "INSERT INTO farm.quality_reports(organization_id,report_id,report_type,unit_id,unit_ids,title,"
            "date_from,date_to,time_from,time_to,time_zone,latest_version,pending_update,created_by) "
            "VALUES(%s,%s,'POND_PERIOD',%s,%s::uuid[],%s,'2026-11-01',%s::date,"
            "'2026-11-01T00:00+08:00',%s::date+interval '1 day','Asia/Shanghai',1,false,%s)",
            (ins.org, report, units[0], units, title, day, day, ins.person),
        )
        c.execute(
            "INSERT INTO farm.quality_report_versions(organization_id,report_id,version,input_generation,"
            "content_sha256,sources_sha256,pdf_sha256,asset_id,snapshot_key,snapshot_sha256,unit_ids,"
            "data_cutoff_at,payload) VALUES(%s,%s,1,1,%s,%s,%s,%s,%s,%s,%s::uuid[],now(),'{}'::jsonb)",
            (ins.org, report, sha, sha, sha, asset, "snapshot-" + report, sha, units),
        )
    (tmp_path / asset).write_bytes(raw)
    return report, asset, raw


def _access(client, unit_id, asset_id):
    return client.post(f"{INS}/units/{unit_id}/media/{asset_id}/access")


def _download(client, lease):
    return client.get(lease["url"], headers=lease["headers"])


def test_photos_only_from_this_unit(ins):  # noqa: F811
    mine, _ = _photo(ins, ins.pond_a, "green")
    other, _ = _photo(ins, ins.pond_b, "blue")
    _photo(ins, None, "red")
    grant(ins, [ins.pond_a], BASIC + ["PHOTOS"])

    page = data(ins.client.get(f"{INS}/units/{ins.pond_a}/photos"))
    assert [p["asset_id"] for p in page["items"]] == [mine]
    assert set(page["items"][0]) == {"photo_id", "asset_id", "captured_at", "capture_date", "category_code"}
    assert page["next_cursor"] is None
    assert error(_access(ins.client, ins.pond_a, other), 404) == "RESOURCE_NOT_FOUND"


def test_document_needs_every_unit_granted(ins):  # noqa: F811
    first, first_asset = _lab(ins, "资料甲", [ins.pond_a], "green")
    second, second_asset = _lab(ins, "资料乙", [ins.pond_a, ins.pond_b], "blue")

    def listed():
        body = data(ins.client.get(f"{INS}/units/{ins.pond_a}/documents"))
        assert body["available"] is True and body["reports"] == []
        return [d["document_id"] for d in body["lab_documents"]]

    grant(ins, [ins.pond_a], BASIC + ["DOCUMENTS"])
    assert listed() == [first]
    item = data(ins.client.get(f"{INS}/units/{ins.pond_a}/documents"))["lab_documents"][0]
    assert set(item) == {"document_id", "title", "category", "updated_at", "asset_id", "content_type"}
    assert item["asset_id"] == first_asset and item["content_type"] == "image/png"
    assert item["category"] == "LAB_REPORT"
    assert error(_access(ins.client, ins.pond_a, second_asset), 404) == "RESOURCE_NOT_FOUND"

    grant(ins, [ins.pond_b], BASIC)
    assert listed() == [first]
    assert error(_access(ins.client, ins.pond_a, second_asset), 404) == "RESOURCE_NOT_FOUND"

    grant(ins, [ins.pond_b], BASIC + ["DOCUMENTS"])
    assert sorted(listed()) == sorted([first, second])
    lease = data(_access(ins.client, ins.pond_a, second_asset))
    assert lease["url"] == f"{INS}/media/{second_asset}/download"


def test_media_grant_is_bound_and_short_lived(ins, monkeypatch):  # noqa: F811
    from huahai_iot_farm import insurer_media

    asset, raw = _photo(ins, ins.pond_a, "green")
    grant_id = grant(ins, [ins.pond_a], BASIC + ["PHOTOS"])

    lease = data(_access(ins.client, ins.pond_a, asset))
    assert set(lease) == {"url", "headers", "expires_at"} and set(lease["headers"]) == {"X-Farm-Media-Grant"}
    got = _download(ins.client, lease)
    assert got.status_code == 200 and got.content == raw
    assert got.headers["cache-control"] == "private, no-store"

    assert error(_download(second_insurer_client(ins), lease), 404) == "RESOURCE_NOT_FOUND"

    now = insurer_media._now()
    monkeypatch.setattr(insurer_media, "_now", lambda: now + 121)
    assert error(_download(ins.client, lease), 410) == "MEDIA_GRANT_EXPIRED"
    monkeypatch.undo()

    fresh = data(_access(ins.client, ins.pond_a, asset))
    revoke(ins, grant_id)
    assert error(_download(ins.client, fresh), 404) == "RESOURCE_NOT_FOUND"


def test_photos_and_documents_are_gated(ins):  # noqa: F811
    asset, _ = _photo(ins, ins.pond_a, "green")
    _lab(ins, "资料甲", [ins.pond_a], "blue")
    grant(ins, [ins.pond_a], BASIC)

    assert error(ins.client.get(f"{INS}/units/{ins.pond_a}/photos"), 404) == "RESOURCE_NOT_FOUND"
    assert error(ins.client.get(f"{INS}/units/{ins.pond_a}/documents"), 404) == "RESOURCE_NOT_FOUND"
    assert error(_access(ins.client, ins.pond_a, asset), 404) == "RESOURCE_NOT_FOUND"
    assert error(ins.farm.get(f"{INS}/media/{asset}/download"), 404) == "RESOURCE_NOT_FOUND"


def test_report_needs_every_unit_granted(ins, tmp_path):  # noqa: F811
    mine, mine_asset, raw = _report(ins, tmp_path, "本塘报告", [ins.pond_a], "2026-11-20")
    both, both_asset, _ = _report(ins, tmp_path, "两塘报告", [ins.pond_a, ins.pond_b], "2026-11-21")
    grant(ins, [ins.pond_a], BASIC + ["DOCUMENTS"])
    grant(ins, [ins.pond_b], BASIC)

    body = data(ins.client.get(f"{INS}/units/{ins.pond_a}/documents"))
    assert [r["report_id"] for r in body["reports"]] == [mine]
    assert set(body["reports"][0]) == {
        "report_id", "title", "report_type", "date_from", "date_to", "updated_at", "asset_id"}
    assert body["reports"][0]["asset_id"] == mine_asset
    got = _download(ins.client, data(_access(ins.client, ins.pond_a, mine_asset)))
    assert got.status_code == 200 and got.content == raw
    assert got.headers["content-type"] == "application/pdf"
    assert error(_access(ins.client, ins.pond_a, both_asset), 404) == "RESOURCE_NOT_FOUND"

    grant(ins, [ins.pond_b], BASIC + ["DOCUMENTS"])  # 另一塘也开了之后才出现，证明上面不是因为插入有误
    body = data(ins.client.get(f"{INS}/units/{ins.pond_a}/documents"))
    assert sorted(r["report_id"] for r in body["reports"]) == sorted([mine, both])


def test_documents_only_unit_level_for_insurer(ins):  # noqa: F811
    """用户 2026-11-29 定：保险公司只看直接挂在授权塘上的资料；公司级、基地级（含“基地级自动含新塘”）一律不给，
    资质证照 / 检测报告 / 其他三类只要是塘级照常给。"""
    company, company_asset, _ = _plain(ins, "营业执照", "QUALIFICATION", "COMPANY", "red")
    station, station_asset, _ = _plain(ins, "基地证照", "QUALIFICATION", "STATION", "yellow",
                                       stations=[ins.station])
    mine, mine_asset, raw = _plain(ins, "本塘证照", "QUALIFICATION", "UNIT", "green", units=[ins.pond_a])
    other, other_asset, _ = _plain(ins, "别塘资料", "OTHER", "UNIT", "blue", units=[ins.pond_b])
    # 基地授权（STATIONS）让两口塘都在 S 里：基地级资料按塘当前基地本来“能挂上”，仍不给
    grant(ins, [ins.station], BASIC + ["DOCUMENTS"], mode="STATIONS")

    body = data(ins.client.get(f"{INS}/units/{ins.pond_a}/documents"))
    assert [d["document_id"] for d in body["lab_documents"]] == [mine]
    assert body["lab_documents"][0]["category"] == "QUALIFICATION"
    got = _download(ins.client, data(_access(ins.client, ins.pond_a, mine_asset)))
    assert got.status_code == 200 and got.content == raw
    for asset in (company_asset, station_asset, other_asset):
        assert error(_access(ins.client, ins.pond_a, asset), 404) == "RESOURCE_NOT_FOUND"
        assert error(ins.client.get(f"{INS}/media/{asset}/download"), 404) == "RESOURCE_NOT_FOUND"
    # 别塘级资料只在别塘自己下列出；公司级、基地级在哪口塘下都不出现
    body_b = data(ins.client.get(f"{INS}/units/{ins.pond_b}/documents"))
    assert [d["document_id"] for d in body_b["lab_documents"]] == [other]
    assert error(_access(ins.client, ins.pond_b, company_asset), 404) == "RESOURCE_NOT_FOUND"
    assert error(_access(ins.client, ins.pond_b, station_asset), 404) == "RESOURCE_NOT_FOUND"
    # 公司负责人自己仍能在公司资料列表看到四份（证明公司级 / 基地级确实建成且可见）
    listed = data(ins.farm.get(ins.s.path("/lab-documents")))
    ids = {row["document_id"] for row in listed["items"]}
    assert {company, station, mine, other} <= ids
