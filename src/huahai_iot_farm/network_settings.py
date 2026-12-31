"""盒子联网方式：后台保存、再试一次、给盒子页的数据和记录文字（迁移 157，接口约定见
docs/plans/BOX_NETWORK_SWITCH_PLAN_20261231.md）。

WiFi 密码由浏览器用公钥加密，这里只转存密文，解不开也不去解。回执里只记版本号，不记密文。"""

from __future__ import annotations

import base64
import binascii
import logging
import os
from pathlib import Path
from typing import Literal

import psycopg
from pydantic import ConfigDict, Field, field_validator, model_validator

from . import box_changes, device_facts
from . import collection_repository as repo
from . import collection_service as collection
from .models import Command
from .network_secret import SEALED_BYTES, SealError, public_spki_b64
from .repository import fail

LOG = logging.getLogger(__name__)
KEY_FILE = "HUAI_FARM_NETWORK_SETTINGS_PUBLIC_KEY_FILE"
LINKS = {"LTE": "4G", "WIFI": "WiFi"}
REASONS = {
    "WIFI_NOT_FOUND": "没搜到这个 WiFi",
    "WIFI_AUTH_FAILED": "密码不对",
    "WIFI_FAILED": "WiFi 信号太弱，或路由器没回应",
    "WIFI_PASSWORD_MISSING": "盒子里没有这个 WiFi 的密码",
    "LTE_NO_SIM": "没读到 SIM 卡",
    "LTE_NO_SIGNAL": "4G 没有信号",
    "LTE_CONNECT_FAILED": "4G 拨号没成功",
    "PLATFORM_UNREACHABLE": "连上了网，但连不上平台",
    "SETTINGS_INVALID": "盒子看不懂这份设置",
    "POWER_LOST": "试到一半断电了",
    "LAN_SUBNET_CLASH": "和相机网口的网段冲突",
    "PASSWORD_UNREADABLE": "密码读不出来，请重新填写",
}
# 库函数 HUAI_REASON:<码> → (提示, 状态码)
DB_ERRORS = {
    "RESOURCE_NOT_FOUND": ("资源不存在或当前不可访问", 404),
    "VALIDATION_FAILED": ("联网方式填得不对，请核对后再保存", 422),
    "WIFI_PASSWORD_REQUIRED": ("请填这个 WiFi 的密码", 409),
    "NETWORK_RETRY_UNAVAILABLE": ("现在不能再试，请重新填写后保存", 409),
}


class NetworkSettings(Command):
    # WiFi 名称头尾的空格也是名称的一部分，不能像别的输入那样去掉
    model_config = ConfigDict(str_strip_whitespace=False)

    primary: Literal["LTE", "WIFI"]
    backup: bool
    lte_apn: str = Field(default="", pattern=r"^[A-Za-z0-9._-]{0,100}$")
    wifi_ssid: str | None = None
    wifi_password_sealed: str | None = Field(default=None, max_length=SEALED_BYTES * 2)
    keep_wifi_password: bool = False
    via: Literal["REMOTE", "USB"]

    @field_validator("wifi_ssid")
    @classmethod
    def ssid_bytes(cls, value):
        if value is not None and not 1 <= len(value.encode("utf-8")) <= 32:
            raise ValueError("WiFi 名称要 1–32 个字节（一个汉字算 3 个）")
        return value

    @field_validator("wifi_password_sealed")
    @classmethod
    def sealed_bytes(cls, value):
        if value is not None and len(_unbase64(value)) != SEALED_BYTES:
            raise ValueError("加密后的 WiFi 密码格式不对")
        return value

    @model_validator(mode="after")
    def together(self):
        wifi = self.primary == "WIFI" or self.backup
        if wifi != (self.wifi_ssid is not None):
            raise ValueError("用到 WiFi 时要填名称，用不到时不填")
        if self.wifi_password_sealed and (self.via == "USB" or self.keep_wifi_password or not wifi):
            raise ValueError("只有远程改、要换 WiFi 密码时才带新密码")
        return self


def _unbase64(value: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return b""


def seal_key() -> str | None:
    """给浏览器加密用的公钥。没配置或读不出来都算没有：盒子页照常打开，只是不能远程改密码。"""
    path = os.environ.get(KEY_FILE)
    if not path:
        return None
    try:
        return public_spki_b64(Path(path).read_bytes())
    except (OSError, ImportError, SealError) as error:
        LOG.warning("联网设置的公钥用不了：%s", type(error).__name__)
        return None


def _ready(tx) -> bool:
    # 先问函数在不在：等调用报错再接住，整个事务就作废了
    return tx.one("SELECT to_regprocedure('farm.gateway_network_view(uuid)') IS NOT NULL AS ready")["ready"]


def _call(tx, function, params) -> dict:
    marks = ",".join(["%s"] * len(params))
    try:
        return tx.one(f"SELECT farm.{function}({marks}) AS value", params)["value"]
    except psycopg.errors.RaiseException as error:
        code = (error.diag.message_primary or "").removeprefix("HUAI_REASON:")
        if code not in DB_ERRORS:
            raise
        fail(code, *DB_ERRORS[code])


def read(tx, gateway_id) -> tuple[dict | None, list[dict]]:
    """(盒子页的 network, 联网记录)。迁移 157 还没执行时是 (None, [])。看不看得到这台盒子由调用方先核。"""
    if not _ready(tx):
        return None, []
    found = _call(tx, "gateway_network_view", (gateway_id,))
    network = {key: found[key] for key in ("support", "desired", "reported")}
    # 按塘的成员不给人名，同盒子页别处。先问 sees_range：没有看塘权限的人直接问 company_wide 会报 403
    if network["desired"] and not (device_facts.sees_range(tx) and device_facts.company_wide(tx)):
        network["desired"]["updated_by_name"] = None
    return {**network, "seal_key": seal_key()}, found["events"]


def view(tx, gateway_id) -> dict | None:
    return read(tx, gateway_id)[0]


def _authorize(tx, gateway_id):
    """和换新盒子同一条规矩：“装盒子”和“加盒子”两样权限都要，盒子还要在他能改的范围里。"""
    repo.authorize(tx, "deploy", write=True)
    if not tx.one("SELECT farm.device_replacement_allowed() AS allowed")["allowed"]:
        fail("SCOPE_FORBIDDEN", "没有加盒子的权限，不能改联网方式", 403)
    repo.gateway_scope(tx, gateway_id, write=True)
    if not _ready(tx):
        _not_ready()


def _not_ready():
    fail("DEPENDENCY_NOT_READY", "平台还没准备好，现在不能远程改", 503)


def _not_scrapped(tx, gateway_id):
    if (collection.retirement(tx, gateway_id) or {}).get("disposition") == "SCRAPPED":
        code = "GATEWAY_REVOKED_IMMUTABLE"  # 和给报废盒子发设置同一句
        fail(code, box_changes.REASONS[code], 409)


def _supported(tx, gateway_id):
    """远程改要盒子自己来取：程序不支持就取不到，存了密文只会白放着。"""
    if _call(tx, "gateway_network_view", (gateway_id,))["support"] != "READY":
        fail("NETWORK_SWITCH_UNSUPPORTED", "这台盒子的程序还不支持，请先升级或用 USB 改", 409)


def _version(found) -> dict:
    return {"version": found["desired"]["version"]}


def save(tx, gateway_id, body: NetworkSettings) -> dict:
    _authorize(tx, gateway_id)

    def apply():
        _not_scrapped(tx, gateway_id)
        if body.via == "REMOTE":
            _supported(tx, gateway_id)
        sealed = body.wifi_password_sealed
        if sealed and seal_key() is None:
            _not_ready()
        return _version(_call(tx, "gateway_network_save", (
            gateway_id, body.primary, body.backup, body.lte_apn,
            None if body.wifi_ssid is None else body.wifi_ssid.encode("utf-8").hex(),
            _unbase64(sealed) if sealed else None, body.keep_wifi_password, body.via,
        )))

    tx.command(f"network-settings:{gateway_id}", body, apply)
    return view(tx, gateway_id)  # 重发同一条命令时也给现在的状态，不给当时的


def retry(tx, gateway_id, body: Command) -> dict:
    _authorize(tx, gateway_id)

    def apply():
        _not_scrapped(tx, gateway_id)
        _supported(tx, gateway_id)
        return _version(_call(tx, "gateway_network_retry", (gateway_id,)))

    tx.command(f"network-settings-retry:{gateway_id}", body, apply)
    return view(tx, gateway_id)


# ── 盒子页“记录” ───────────────────────────────────────────────────────────────


def _plan_text(detail) -> str:
    primary = detail["primary"]
    if not detail["backup"]:
        return f"只用 {LINKS[primary]}"
    return f"主用 {LINKS[primary]}、备用 {LINKS['WIFI' if primary == 'LTE' else 'LTE']}"


def _switch_text(detail) -> str | None:
    reason, old, new = (detail.get(key) for key in ("reason", "from", "to"))
    source, target = LINKS.get(old, "网络"), LINKS.get(new, "网络")
    if reason == "SETTINGS_APPLIED":
        return None  # 同一件事已有“已换成”那条
    return {
        "PRIMARY_DOWN": f"主用 {source} 断了，换到备用 {target}",
        "PRIMARY_BACK": f"换回主用 {target}",
        "BOTH_DOWN": f"主用和备用都连不上，换成 {target} 再试",
        "LAST_RESORT": f"一直连不上平台，换成 {target} 再试",
        "DEVICE_CONFIG_CHANGED": f"现场改过盒子的网络，改用 {target}",
    }.get(reason, "换过一次网")


def _saved_text(detail, before) -> str:
    """before：再往前一次存的内容；没有，或早得没取到，为 None。"""
    if before is None or any(detail[key] != before[key] for key in ("primary", "backup")):
        return f"联网方式改为{_plan_text(detail)}"
    ssid = detail["wifi_ssid_hex"]
    if ssid != before["wifi_ssid_hex"]:
        return f"WiFi 改为“{bytes.fromhex(ssid).decode('utf-8', 'replace')}”"
    # 事件里没有接入点，也不记密码换没换，分不清改的是哪样就不说死
    if ssid is None:
        return "4G 设置改了"
    return "4G 或 WiFi 设置改了" if detail["backup"] else "WiFi 设置改了"


def event_texts(events) -> list[tuple[dict, str]]:
    """[(联网记录, 怎么说)]，新的在前；不用写进“记录”的不在里面。"""
    found, before = [], None
    for event in reversed(events):
        if text := _event_text(event, before):
            found.append((event, text))
        if event["kind"] == "SAVED":
            before = event["detail"]
    return found[::-1]


def _event_text(event, before) -> str | None:
    kind, detail = event["kind"], event["detail"]
    if kind == "SAVED":
        if detail["retry"]:
            return f"让盒子再试一次：{_plan_text(detail)}"
        return _saved_text(detail, before) + ("（现场插 USB 写入）" if detail["via"] == "USB" else "")
    if kind == "APPLIED":
        return f"盒子已换成{_plan_text(detail)}"
    if kind == "FAILED":
        return "没换成：" + REASONS.get(detail["reason_code"], "原因不明")
    if kind == "EXPIRED":
        return "7 天没换成，存的 WiFi 密码已删除"
    return _switch_text(detail) if kind == "SWITCHED" else None
