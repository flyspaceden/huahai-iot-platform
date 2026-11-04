"""公司检测资料图片识别配置；受控出口未完成前禁止新增变更。"""

from pydantic import Field, StrictBool

from . import models
from .repository import fail

PERMISSION = "lab.external_configure"


class SettingsSave(models.Command):
    expected_version: int = Field(strict=True, ge=0)
    enabled: StrictBool


def require(tx):
    if not tx.is_company_permission_owner():
        tx.require(PERMISSION)
    if not tx.one("SELECT organization_id FROM iot.organizations WHERE organization_id=%s", (tx.org,)):
        fail()


def _available():
    # 未显式接入独立出口的旧进程继续禁用，不能凭一条已存设置放行。
    return False


def _ready(tx):
    if not getattr(tx, "lab_dispatch_receipts", False):
        return _available()
    status = getattr(tx, "lab_dispatch_status", None)
    try:
        return callable(status) and status() is True
    except Exception:
        return False


def _view(tx, row):
    ready = _ready(tx)
    value = {"enabled": row["enabled"] if row else False, "version": row["version"] if row else 0,
             "can_configure": True, "availability": "AVAILABLE" if ready else "UNAVAILABLE"}
    if getattr(tx, "lab_dispatch_receipts", False):
        value.update(can_enable=ready, can_disable=True)
    return value


def read(tx):
    require(tx)
    row = tx.one("SELECT enabled,version FROM farm.lab_external_settings WHERE organization_id=%s", (tx.org,))
    return _view(tx, row)


def read_receipt(tx, command_id):
    require(tx)
    row = tx.one(
        "SELECT response FROM farm.command_receipts WHERE organization_id=%s AND actor_id=%s "
        "AND client_command_id=%s AND scope_kind='COMPANY' AND route_key='lab-external-settings'",
        (tx.org, tx.actor, command_id),
    )
    if not row:
        fail()
    return {**row["response"], "replayed": True}


def save(tx, body):
    require(tx)

    def apply():
        if not _ready(tx) and (body.enabled or not getattr(tx, "lab_dispatch_receipts", False)):
            fail("DEPENDENCY_NOT_READY", "图片识别服务尚未准备好，设置暂不能修改", 503)
        tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"lab-external:{tx.org}",))
        before = tx.one(
            "SELECT enabled,version FROM farm.lab_external_settings WHERE organization_id=%s FOR UPDATE",
            (tx.org,),
        )
        if (before["version"] if before else 0) != body.expected_version:
            fail("VERSION_CONFLICT", "图片识别设置已有更新，请重新读取后再操作", 409)
        version = body.expected_version + 1
        row = tx.one(
            "INSERT INTO farm.lab_external_settings(organization_id,enabled,version,updated_by) "
            "VALUES(%s,%s,%s,%s) "
            "ON CONFLICT(organization_id) DO UPDATE SET enabled=excluded.enabled,version=excluded.version,"
            "updated_by=excluded.updated_by,updated_at=clock_timestamp() RETURNING enabled,version",
            (tx.org, body.enabled, version, tx.actor),
        )
        tx.insert("lab_external_setting_versions", {
            "organization_id": tx.org, "version": version, "enabled": body.enabled, "changed_by": tx.actor,
        })
        return _view(tx, row)

    return tx.command("lab-external-settings", body, apply)
