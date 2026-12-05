"""AI 拍照识别 Task 8：真实库导出两组训练数据（原图 + labels.jsonl）。

前提：本地专用测试库（.local/farm-dev/owner-dsn），090、092 已由对应迁移测试或建库执行（夹具里再执行一次，
可重复执行）。用例在一个事务里用 owner 建数据，
导出时 `SET LOCAL ROLE huahai_farm_runtime` 调导出函数，结束回滚。"""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_kb_recognition_090_postgres import _create
from test_member_adjustments_postgres import DSN_FILE, ORG, add_member
from test_member_adjustments_postgres import database as tx_database

from huahai_iot_farm import kb_recognition_export
from huahai_iot_farm.repository import Tx

ROOT = Path(__file__).resolve().parents[2]
UP_090 = ROOT / "sql/baseline/next/090_kb_recognition.sql"
UP_092 = ROOT / "sql/baseline/next/092_kb_recognition_queue.sql"
RESULT = {"outcome": "CANDIDATES", "image_kind": "PHONE_PHOTO", "image_clear": True,
          "candidates": [{"species_key": "fish", "entry_id": "ich", "name": "小瓜虫", "latin": "x",
                          "likelihood": "HIGH", "reason": "白点", "thumb": "ich-1-thumb.webp"}],
          "no_match_reason": None}


@pytest.fixture(scope="module", autouse=True)
def migrated():
    if not DSN_FILE.exists():
        pytest.skip("未起本机专用测试库")
    with psycopg.connect(DSN_FILE.read_text().strip(), autocommit=True) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        c.execute(UP_090.read_text())
        c.execute(UP_092.read_text())


@pytest.fixture
def c():
    with tx_database() as connection:
        yield connection


class _Repository:
    """用测试事务连接以运行角色执行导出读取（数据在未提交事务里，别的连接看不到）。"""

    def __init__(self, c):
        self.c = c

    def run(self, actor, organization_id, operation, **options):
        assert actor is None and organization_id is None and options == {"read_only": True}
        self.c.execute("RESET ROLE")
        self.c.execute("SET LOCAL ROLE huahai_farm_runtime")
        try:
            return operation(Tx(self.c, None, None))
        finally:
            self.c.execute("RESET ROLE")


def _asset(c, user, storage, content, content_type):
    sha = hashlib.sha256(content).hexdigest()
    c.execute("RESET ROLE")
    asset = c.execute(
        "INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,object_key,sha256,"
        "content_type,byte_size,upload_state,upload_purpose) "
        "VALUES(%s,%s,gen_random_uuid(),'kb/test',%s,%s,%s,'VERIFIED','KB_RECOGNITION') RETURNING asset_id",
        (ORG, user, sha, content_type, len(content)),
    ).fetchone()["asset_id"]
    (storage / str(asset)).write_bytes(content)
    return asset, sha


def _job(c, user, assets, *, reviewed):
    job = _create(c, user, assets)["job_id"]
    c.execute("RESET ROLE")
    c.execute(
        "UPDATE farm.kb_recognition_jobs SET state='SUCCEEDED',result=%s,image_kind='PHONE_PHOTO',"
        "note='备注不导出',finished_at=now() WHERE job_id=%s",
        (Jsonb(RESULT), job),
    )
    if reviewed:
        c.execute(
            "INSERT INTO farm.kb_recognition_reviews(organization_id,job_id,reviewer_id,reviewer_origin,"
            "client_command_id,request_hash,verdict,answer) "
            "VALUES(%s,%s,%s,'COMPANY',gen_random_uuid(),'v1','WRONG',%s)",
            (ORG, job, user, Jsonb({"type": "NOT_IN_LIBRARY", "name": "烂鳃"})),
        )
    return job


def test_export_writes_images_and_jsonl(c, tmp_path):
    storage = tmp_path / "private"
    storage.mkdir()
    user, _ = add_member(c, "FARMER")
    c.execute("UPDATE farm.business_users SET display_name='导出测试张三' WHERE user_id=%s", (user,))
    a1, s1 = _asset(c, user, storage, b"jpeg-one-" + uuid4().bytes, "image/jpeg")
    a2, s2 = _asset(c, user, storage, b"png-two-" + uuid4().bytes, "image/png")
    a3, s3 = _asset(c, user, storage, b"jpeg-three-" + uuid4().bytes, "image/jpeg")
    a4, _ = _asset(c, user, storage, b"jpeg-four-" + uuid4().bytes, "image/jpeg")
    _job(c, user, [a1, a2], reviewed=True)
    _job(c, user, [a3], reviewed=True)
    _job(c, user, [a4], reviewed=False)  # 未判断的不导出
    service = SimpleNamespace(repository=_Repository(c), private_storage_root=storage)
    today = datetime.now(timezone(timedelta(hours=8))).date()
    out = tmp_path / "out"

    count = kb_recognition_export.export(service, ORG, today - timedelta(days=1), today, out)

    assert count == 2
    assert (out.stat().st_mode & 0o777) == 0o700
    names = sorted(path.name for path in (out / "images").iterdir())
    assert names == sorted([f"{s1}.jpg", f"{s2}.png", f"{s3}.jpg"])
    for path in (out / "images").iterdir():
        assert hashlib.sha256(path.read_bytes()).hexdigest() == path.name.split(".")[0]
    text = (out / "labels.jsonl").read_text(encoding="utf-8")
    lines = [json.loads(line) for line in text.splitlines()]
    assert len(lines) == 2
    assert {line["photo_group"] for line in lines} == {"".join(sorted([s1, s2])), s3}
    assert all(line["label"]["reviewer_origin"] == "COMPANY" for line in lines)
    for forbidden in ("导出测试张三", "备注不导出", "user_id", "phone", str(user), str(a1), "白点"):
        assert forbidden not in text

    # 输出目录非空：拒绝再导出，返回码 1
    assert kb_recognition_export.main(
        ["--company", ORG, "--since", str(today), "--until", str(today), "--out", str(out)],
        service_factory=lambda **_: service,
    ) == 1
    assert len((out / "labels.jsonl").read_text(encoding="utf-8").splitlines()) == 2

