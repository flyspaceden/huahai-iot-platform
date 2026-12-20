"""果园摄像头第 1 期 Task 4：收图服务（假仓库，不连库）。只测主要约定。"""

import asyncio
import hashlib
import io
import json
import shutil
import stat
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from huahai_iot.config_control_service import FileControlKeyVault
from huahai_iot_farm import camera_images, camera_intake_app
from huahai_iot_farm.camera_intake_app import create_camera_intake_app
from huahai_iot_farm.camera_intake_repository import IntakeError
from huahai_iot_farm.camera_signing import sign

NODE = "test-node-01"
KEY = bytes(range(32))
NOW = 1_800_000_000
PREFIX = "/api/iot/control/v1/devices/"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


class FakeRepository:
    """只放行一张上传单；通行证核销一次。"""

    def __init__(self, photo):
        self.photo = photo
        self.upload, self.asset, self.thumb = uuid4(), uuid4(), uuid4()
        self.calls = []
        self.grant_hash = None

    def names(self):
        return [call[0] for call in self.calls]

    def begin(self, node, nonce, items, failures, grant_hashes):
        self.calls.append(("begin", node, nonce, items, failures, grant_hashes))
        self.grant_hash = grant_hashes[0]
        item = {"state": "UPLOAD", "upload_id": str(self.upload), "expires_at": "2027-01-15T08:10:00+00:00"}
        return {"items": [item], "failures_recorded": len(failures)}

    def target(self, node, upload_id, grant_hash):
        if upload_id != self.upload or grant_hash != self.grant_hash:
            raise IntakeError(401, "GRANT_INVALID")
        self.grant_hash = None
        return {
            "asset_id": str(self.asset),
            "thumb_asset_id": str(self.thumb),
            "byte_size": len(self.photo),
            "sha256": _sha(self.photo),
        }

    def complete(self, node, upload_id, width, height, thumb_sha256, thumb_bytes):
        self.calls.append(("complete", node, upload_id, width, height, thumb_sha256, thumb_bytes))
        return {"photo_id": str(uuid4())}

    def reject(self, node, upload_id, grant_hash, reason):
        self.calls.append(("reject", node, upload_id, grant_hash, reason))

    def preview_begin(self, node, nonce, request_id, captured_at, byte_size, sha256, grant_hash):
        self.calls.append(
            ("preview_begin", node, nonce, request_id, captured_at, byte_size, sha256, grant_hash)
        )
        self.grant_hash = grant_hash
        return {"state": "UPLOAD", "upload_id": str(self.upload)}

    def preview_target(self, node, upload_id, grant_hash):
        if upload_id != self.upload or grant_hash != self.grant_hash:
            raise IntakeError(401, "GRANT_INVALID")
        self.grant_hash = None
        return {"asset_id": str(self.asset), "byte_size": len(self.photo), "sha256": _sha(self.photo)}

    def preview_complete(self, node, upload_id, width, height):
        self.calls.append(("preview_complete", node, upload_id, width, height))
        return {"preview_id": str(upload_id)}

    def preview_reject(self, node, upload_id, grant_hash, reason):
        self.calls.append(("preview_reject", node, upload_id, grant_hash, reason))

    def preview_purge(self, limit):
        return []


@pytest.fixture
def jpeg_bytes():
    out = io.BytesIO()
    Image.new("RGB", (1280, 720), (40, 120, 60)).save(out, format="JPEG")
    return out.getvalue()


@pytest.fixture
def app(tmp_path, jpeg_bytes, monkeypatch):
    # 固定剩余空间，结果不受本机磁盘影响
    enough = SimpleNamespace(free=camera_intake_app.MIN_FREE_BYTES)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: enough)
    keys, photos = tmp_path / "keys", tmp_path / "photos"
    keys.mkdir()
    keys.chmod(0o700)
    photos.mkdir()
    photos.chmod(0o750)
    key_file = keys / f"{NODE}.key"
    key_file.write_text(KEY.hex())
    key_file.chmod(0o600)
    repository = FakeRepository(jpeg_bytes)
    application = create_camera_intake_app(
        repository, key_vault=FileControlKeyVault(keys), storage_root=photos, clock=lambda: NOW
    )
    with TestClient(application) as client:
        yield SimpleNamespace(client=client, repository=repository, photos=photos)


@pytest.fixture
def signer(app, jpeg_bytes):
    item = {
        "camera_no": 1,
        "preset": None,
        "kind": "DAY_ROUND",
        "round_at": "2027-01-15T15:00:00+08:00",
        "captured_at": "2027-01-15T15:00:41+08:00",
        "byte_size": len(jpeg_bytes),
        "sha256": _sha(jpeg_bytes),
    }

    def begin(node=NODE, signed_at_ms=NOW * 1000, key=KEY, **headers):
        path = f"{PREFIX}{node}/camera-uploads"
        body = json.dumps({"items": [item], "failures": []}).encode()
        nonce = uuid4().hex
        signed = {
            "X-HH-Signed-At": str(signed_at_ms),
            "X-HH-Nonce": nonce,
            "X-HH-Signature": sign(key, "POST", path, node, signed_at_ms, nonce, body),
            **headers,
        }
        return app.client.post(path, content=body, headers=signed)

    return begin


def _put(app, grant, content):
    return app.client.put(
        f"{PREFIX}{NODE}/camera-uploads/{app.repository.upload}/content",
        content=content,
        headers={"Authorization": f"Bearer {grant}", "Content-Type": "image/jpeg"},
    )


def _refusal(response):
    return response.status_code, response.json()["error"]["reason_code"]


def test_signed_begin_then_put_stores_photo_and_thumb(app, signer, jpeg_bytes):
    response = signer()
    assert response.status_code == 200
    (item,) = response.json()["items"]
    repository = app.repository
    assert item["state"] == "UPLOAD"
    assert repository.calls[0][-1] == [_sha(item["grant"].encode())]

    assert _put(app, item["grant"], jpeg_bytes).status_code == 204
    photo, thumb = app.photos / str(repository.asset), app.photos / str(repository.thumb)
    assert photo.read_bytes() == jpeg_bytes
    assert {path.name for path in app.photos.iterdir()} == {photo.name, thumb.name}
    assert {stat.S_IMODE(path.stat().st_mode) for path in (photo, thumb)} == {0o640}
    with Image.open(thumb) as image:
        assert image.size == (640, 360)
    small = thumb.read_bytes()
    assert repository.calls[-1] == ("complete", NODE, repository.upload, 1280, 720, _sha(small), len(small))


def test_clock_skew_and_replay_rejected(app, signer):
    assert _refusal(signer(signed_at_ms=(NOW - 360) * 1000)) == (401, "SIGNATURE_EXPIRED")
    assert _refusal(signer(key=bytes(32))) == (401, "BAD_SIGNATURE")
    assert _refusal(signer(**{"X-HH-Signed-At": "abc"})) == (401, "BAD_SIGNATURE")
    assert _refusal(signer(node="test-node-02")) == (403, "GATEWAY_NOT_IN_SERVICE")
    assert app.repository.calls == []

    def replayed(*args):
        raise IntakeError(401, "NONCE_REPLAYED")

    app.repository.begin = replayed
    assert _refusal(signer()) == (401, "NONCE_REPLAYED")


def test_bad_content_leaves_no_file(app, signer, jpeg_bytes):
    def grant():
        return signer().json()["items"][0]["grant"]

    changed = jpeg_bytes[:-1] + bytes([jpeg_bytes[-1] ^ 1])
    first = grant()
    assert _refusal(_put(app, first, changed)) == (422, "SHA256_MISMATCH")
    # 带着自己的通行证去作废，不会碰到盒子重新领到的那张
    voided = ("reject", NODE, app.repository.upload, _sha(first.encode()), "SHA256_MISMATCH")
    assert app.repository.calls[-1] == voided
    assert _refusal(_put(app, grant(), b"\xff" * 4_000_000)) == (413, "TOO_LARGE")
    assert app.repository.calls[-1][0] == "reject"
    assert list(app.photos.iterdir()) == []

    grant()
    rejected = app.repository.names().count("reject")
    assert _refusal(_put(app, "x" * 43, jpeg_bytes)) == (401, "GRANT_INVALID")
    # 拿错通行证的人不能把别人的上传单作废
    assert app.repository.names().count("reject") == rejected
    assert list(app.photos.iterdir()) == []


def test_failed_registration_can_be_retried(app, signer, jpeg_bytes):
    """登记失败不作废、不删正式文件；重新领单再传就登记上。"""
    repository = app.repository
    complete = repository.complete

    def unavailable(*args):
        raise IntakeError(503, "UNAVAILABLE")

    repository.complete = unavailable
    assert _refusal(_put(app, signer().json()["items"][0]["grant"], jpeg_bytes)) == (503, "UNAVAILABLE")
    assert "reject" not in repository.names()
    repository.complete = complete
    assert _put(app, signer().json()["items"][0]["grant"], jpeg_bytes).status_code == 204
    assert {path.name for path in app.photos.iterdir()} == {str(repository.asset), str(repository.thumb)}


def test_slow_upload_times_out(app, signer, jpeg_bytes, monkeypatch):
    """传一点就不动了：到时限作废自己的上传单、删临时文件；回 503，盒子不会当成照片坏了。"""
    monkeypatch.setattr(camera_images, "RECEIVE_SECONDS", 0.2)
    grant = signer().json()["items"][0]["grant"]
    path = f"{PREFIX}{NODE}/camera-uploads/{app.repository.upload}/content"
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "PUT",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(b"authorization", f"Bearer {grant}".encode())],
    }
    chunks, sent, during = [jpeg_bytes[:100]], [], []

    async def receive():
        if chunks:
            return {"type": "http.request", "body": chunks.pop(), "more_body": True}
        during.extend(path.suffix for path in app.photos.iterdir())
        await asyncio.Event().wait()

    async def send(message):
        sent.append(message)

    async def put():
        await asyncio.wait_for(app.client.app(scope, receive, send), 5)

    asyncio.run(put())
    assert sent[0]["status"] == 503 and b"UNAVAILABLE" in sent[1]["body"]
    assert during == [".tmp"] and list(app.photos.iterdir()) == []
    voided = ("reject", NODE, app.repository.upload, _sha(grant.encode()), "UNAVAILABLE")
    assert app.repository.calls[-1] == voided


def test_low_disk_refuses_begin_only(app, signer, monkeypatch):
    """照片和数据库在同一块盘：剩余空间不够就不领单，取清单照常。"""
    short = SimpleNamespace(free=camera_intake_app.MIN_FREE_BYTES - 1)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: short)
    assert _refusal(signer()) == (503, "UNAVAILABLE")
    assert app.repository.calls == []

    app.repository.plan = lambda node, nonce: {"cameras": []}
    path, nonce = f"{PREFIX}{NODE}/camera-plan", uuid4().hex
    headers = {
        "X-HH-Signed-At": str(NOW * 1000),
        "X-HH-Nonce": nonce,
        "X-HH-Signature": sign(KEY, "GET", path, NODE, NOW * 1000, nonce, b""),
    }
    assert app.client.get(path, headers=headers).status_code == 200


# ── 调球机预览图（约定 C）和 7 天清理 ─────────────────────────────────────────────


def _preview_begin(app, jpeg_bytes, key=KEY, **extra):
    path = f"{PREFIX}{NODE}/camera-previews"
    payload = {
        "request_id": str(uuid4()),
        "captured_at": "2027-01-15T15:00:41+08:00",
        "byte_size": len(jpeg_bytes),
        "sha256": _sha(jpeg_bytes),
        **extra,
    }
    body = json.dumps(payload).encode()
    nonce = uuid4().hex
    headers = {
        "X-HH-Signed-At": str(NOW * 1000),
        "X-HH-Nonce": nonce,
        "X-HH-Signature": sign(key, "POST", path, NODE, NOW * 1000, nonce, body),
    }
    return app.client.post(path, content=body, headers=headers)


def _preview_put(app, grant, content):
    return app.client.put(
        f"{PREFIX}{NODE}/camera-previews/{app.repository.upload}/content",
        content=content,
        headers={"Authorization": f"Bearer {grant}", "Content-Type": "image/jpeg"},
    )


def test_preview_begin_returns_grant_and_put_stores_file(app, jpeg_bytes):
    response = _preview_begin(app, jpeg_bytes)
    assert response.status_code == 200
    body = response.json()
    repository = app.repository
    assert body["state"] == "UPLOAD" and body["upload_id"] == str(repository.upload)
    assert repository.calls[-1][-1] == _sha(body["grant"].encode())

    assert _preview_put(app, body["grant"], jpeg_bytes).status_code == 204
    preview = app.photos / str(repository.asset)
    assert preview.read_bytes() == jpeg_bytes
    assert [path.name for path in app.photos.iterdir()] == [preview.name]  # 不做缩略图
    assert stat.S_IMODE(preview.stat().st_mode) == 0o640
    completes = [call for call in repository.calls if call[0] == "preview_complete"]
    assert completes == [("preview_complete", NODE, repository.upload, 1280, 720)]


def test_preview_begin_rejects_unsigned_or_extra_field(app, jpeg_bytes):
    path = f"{PREFIX}{NODE}/camera-previews"
    unsigned = app.client.post(path, content=b"{}")
    assert _refusal(unsigned) == (401, "BAD_SIGNATURE")
    assert _refusal(_preview_begin(app, jpeg_bytes, key=bytes(32))) == (401, "BAD_SIGNATURE")
    assert _refusal(_preview_begin(app, jpeg_bytes, camera_no=1)) == (422, "VALIDATION_FAILED")
    assert app.repository.calls == []


def test_preview_sha_mismatch_voids(app, jpeg_bytes):
    grant = _preview_begin(app, jpeg_bytes).json()["grant"]
    changed = jpeg_bytes[:-1] + bytes([jpeg_bytes[-1] ^ 1])
    assert _refusal(_preview_put(app, grant, changed)) == (422, "SHA256_MISMATCH")
    voided = ("preview_reject", NODE, app.repository.upload, _sha(grant.encode()), "SHA256_MISMATCH")
    assert app.repository.calls[-1] == voided
    assert list(app.photos.iterdir()) == []


def test_purge_deletes_files_returned_by_db(tmp_path):
    root = tmp_path / "photos"
    root.mkdir()
    kept, first, second, missing = uuid4(), uuid4(), uuid4(), uuid4()
    for asset in (kept, first, second):
        (root / str(asset)).write_bytes(b"x")
    batches = [[first, second], [missing], []]
    limits = []

    class Purging:
        def preview_purge(self, limit):
            limits.append(limit)
            return batches.pop(0)

    assert camera_intake_app.purge_previews_once(Purging(), root) == 2
    assert [path.name for path in root.iterdir()] == [str(kept)]
    assert limits == [200, 200, 200]  # 删到数据库返回空为止
