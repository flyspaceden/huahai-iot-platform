"""运维脚本 scripts/koi_monthly_report_reset.py：当前应出的月份能重置回排队、原文件作废；
别的月份退出码 3，什么都不改。

“当前应出的月份”按钟点算，用例把脚本里的 due_month 换成固定的 1997-11，报告行也用 1997 年，
不和同库其它用例撞；只删本用例插的行和文件登记。"""

import importlib.util
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from koi_fixtures import owner
from test_farm_postgres import I, database  # noqa: F401

from huahai_iot_farm.local_fixture import LOCAL_PROFILES

ROOT = Path(__file__).resolve().parents[2]
MONTH = date(1997, 11, 1)


def _script():
    spec = importlib.util.spec_from_file_location("koi_monthly_report_reset",
                                                  ROOT / "scripts/koi_monthly_report_reset.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def ready(database):  # noqa: F811
    org = I["organization_id"]
    with owner() as c:
        c.execute("DELETE FROM farm.koi_monthly_reports WHERE organization_id=%s AND month=%s", (org, MONTH))
        asset = c.execute(
            "INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,sha256,content_type,"
            "byte_size,upload_state,upload_purpose) VALUES(%s,%s,%s,%s,'application/pdf',10,'VERIFIED',"
            "'KOI_MONTHLY_REPORT') RETURNING asset_id",
            (org, LOCAL_PROFILES["admin"], uuid4(), "0" * 64),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO farm.koi_monthly_reports(organization_id,month,state,asset_id,pdf_sha256,payload,"
            "closing_keeping,generated_at,attempts) VALUES(%s,%s,'READY',%s,%s,'{}',3,clock_timestamp(),2)",
            (org, MONTH, asset, "0" * 64),
        )
    try:
        yield {"org": org, "asset": asset}
    finally:
        with owner() as c:
            c.execute("DELETE FROM farm.koi_monthly_reports WHERE organization_id=%s AND month=%s",
                      (org, MONTH))
            c.execute("DELETE FROM farm.media_assets WHERE asset_id=%s", (asset,))


def _state(org, asset):
    with owner() as c:
        report = c.execute(
            "SELECT state, attempts, asset_id, payload IS NULL FROM farm.koi_monthly_reports "
            "WHERE organization_id=%s AND month=%s", (org, MONTH)).fetchone()
        upload = c.execute(
            "SELECT upload_state FROM farm.media_assets WHERE asset_id=%s", (asset,)).fetchone()[0]
    return report, upload


def test_reset_due_month_and_reject_other_month(ready, monkeypatch, capsys):
    script = _script()
    monkeypatch.setattr(script, "due_month", lambda now: MONTH)
    dsn_file = str(ROOT / ".local/farm-dev/owner-dsn")
    args = ["--dsn-file", dsn_file, "--organization", str(ready["org"])]

    # 月份不是当前应出的：退出码 3，什么都不改
    assert script.main([*args, "--month", "1997-10"]) == 3
    assert _state(ready["org"], ready["asset"]) == (("READY", 2, ready["asset"], False), "VERIFIED")

    assert script.main([*args, "--month", "1997-11"]) == 0
    assert _state(ready["org"], ready["asset"]) == (("QUEUED", 0, None, True), "FAILED")
    assert "postgres" not in capsys.readouterr().out.lower()  # 不打印 DSN
