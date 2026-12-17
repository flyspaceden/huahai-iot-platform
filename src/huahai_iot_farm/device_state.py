"""一台设备一个状态：盒子十种、探头三种，加一句话和该做什么。设备列表、盒子页、基地页共用。

只看 device_facts 给的事实，不查数据库。next_action 只说该做什么，不表示这个人有权限。"""

from __future__ import annotations

from datetime import timedelta, timezone

DELAYED_AFTER = timedelta(minutes=30)
OFFLINE_AFTER = timedelta(hours=6)
CHINA = timezone(timedelta(hours=8))
SETTINGS_WAIT = timedelta(minutes=10)  # 盒子在线时会自己来取设置，超过这么久还没确认才提示

# {state: (state_label, next_action)}
BOX_STATES = {
    "SCRAPPED": ("已报废", None),
    "INSTALLING": ("安装中", "RESUME_INSTALL"),
    "ACCESS_STOPPED": ("接入已停", "TROUBLESHOOT"),
    "NOT_INSTALLED": ("没装", "INSTALL"),
    "OFFLINE": ("离线", "DIAGNOSE"),
    "DELAYED": ("数据晚了", "DIAGNOSE"),
    "NO_PROBE": ("待加探头", "ADD_PROBE"),
    "NEEDS_REVIEW": ("记录待核对", "REVIEW"),
    "PROBE_NO_DATA": ("探头没数据", "READ_NOW"),
    "NORMAL": ("正常", None),
}
PROBE_STATES = {"NORMAL": "正常", "NO_DATA": "没数据", "DISABLED": "已停用"}
QUIET = {"SCRAPPED", "NOT_INSTALLED", "NORMAL"}  # 其余都归在“要处理”
# 这些状态下盒子收不到设置，或还轮不到说设置
NO_SETTINGS_NOTICE = {"SCRAPPED", "INSTALLING", "ACCESS_STOPPED", "NOT_INSTALLED", "OFFLINE"}

INSTALL_STEPS = {
    "DRAFT": "连接盒子", "DETECTED": "连接盒子", "PROVISIONING": "连接盒子", "INSTALL_READY": "连接盒子",
    "INSTALLING": "写入程序", "WAITING_DEVICE": "连上网络",
}
CREDENTIAL_EXPIRED = "接入凭据已到期，平台不收数据"
CLOSED_PHASES = {"CANCEL_PENDING", "CANCELLED", "EXPIRED"}
# 探头里的氮磷钾是换算的暂存值，名称与 huahai_iot_admin/screen_fields.REFERENCE_LABELS 一致
REFERENCE_LABELS = {41307: "氮（参考值）", 41308: "磷（参考值）", 41309: "钾（参考值）"}


def _ago(delta) -> str:
    minutes = max(int(delta.total_seconds() // 60), 1)
    if minutes < 60:
        return f"{minutes} 分钟"
    hours = minutes // 60
    return f"{hours} 小时" if hours < 24 else f"{hours // 24} 天"


def _no_data(probe, now) -> bool:
    """只看时间，不看质量：质量差但还在上报的探头，问题不在接线。"""
    limit = max(DELAYED_AFTER, timedelta(seconds=3 * (probe.interval_seconds or 0)))
    # 刚装上、刚换塘的还没到第一次读数，从那时算起
    times = (probe.last_reading_at, probe.attached_at, probe.deployed_at)
    since = max((at for at in times if at is not None), default=None)
    return since is None or now - since > limit


def _silent(probes, now) -> list:
    return [p for p in probes if p.installed and not p.disabled and _no_data(p, now)]


def _waiting(probes) -> list:
    """在用、但一条读数都还没有的。"""
    return [p for p in probes if p.installed and not p.disabled and p.last_reading_at is None]


def _which(probes, names) -> str:
    name = (names or {}).get(probes[0].device_id) or probes[0].name or "探头"
    return name if len(probes) == 1 else f"{name}等 {len(probes)} 只"


def _in_progress(session, now) -> bool:
    # 到点后后台先进 CANCEL_PENDING 再写 EXPIRED，所以按到期时间判断，不等阶段变
    return session.phase not in CLOSED_PHASES and session.expires_at > now


def _box_code(box, probes, now) -> str:
    """从上往下判断，先满足哪条算哪条。"""
    if (box.retirement or {}).get("disposition") == "SCRAPPED":
        return "SCRAPPED"
    # 只给从没装成过的盒子：装成过、有过探头或读数的，后来取消或过期的接入不算“安装中”
    unfinished = box.session and box.session.phase != "READY" and not box.ever_ready
    if unfinished and not box.has_probe and box.last_observed_at is None:
        # 没装完就拆回、接入也结束了的，往下算“没装”；只能在原来那口塘重新开始，装回去才接得上
        if box.deployment or _in_progress(box.session, now):
            return "INSTALLING"
    if box.auth_status in {"QUARANTINED", "REVOKED"}:
        return "ACCESS_STOPPED"
    if not box.deployment:
        return "NOT_INSTALLED"
    if box.credential_state in {"EXPIRED", "REVOKED"}:  # 盒子没坏，不叫人去看电源
        return "ACCESS_STOPPED"
    contact = box.last_contact_at
    if contact is None or now - contact > OFFLINE_AFTER:
        return "OFFLINE"
    if now - contact > DELAYED_AFTER:
        return "DELAYED"
    if not box.has_probe:
        return "NO_PROBE"
    if box.needs_review:
        return "NEEDS_REVIEW"
    return "PROBE_NO_DATA" if _silent(probes, now) else "NORMAL"


def _install_text(session, now):
    if _in_progress(session, now) and not session.mine:
        return f"{session.actor_name or '有人'}正在装"
    step = INSTALL_STEPS.get(session.step)
    return f"上次做到“{step}”" if step else None


def box_state(box, probes, now, *, names=None, shown_notices=None) -> dict:
    """probes：现在接在这台盒子上、本人看得到的探头。
    names：{探头编号: 给人看的名称}，不给就用登记的名称。
    shown_notices 不给就只算设置那几条；调用方另有提示时把全部提示传进来，attention 才对得上。"""
    code = _box_code(box, probes, now)
    if shown_notices is None:
        shown_notices = notices(box, probes, now)
    text = target = None
    if code == "INSTALLING":
        text = _install_text(box.session, now)
    elif code == "ACCESS_STOPPED":
        text = "平台停了这台盒子的接入，数据进不来"
        if box.auth_status not in {"QUARANTINED", "REVOKED"} and box.credential_state == "EXPIRED":
            text = CREDENTIAL_EXPIRED if box.credential_expires_at else "平台现在收不到这台盒子的数据"
    elif code == "OFFLINE":
        contact = box.last_contact_at
        text = ("从来没有联系过" if contact is None else f"{_ago(now - contact)}没有联系") + "，先看电源和网络"
    elif code == "DELAYED":
        text = f"{_ago(now - box.last_contact_at)}没有联系"
    elif code == "NO_PROBE":
        text = "盒子已上线，还没有探头"
    elif code == "NEEDS_REVIEW":
        text = "安装记录对不上"
        target = next((p for p in probes if p.needs_review), None)
    elif code == "PROBE_NO_DATA":
        silent = _silent(probes, now)
        target = silent[0]
        text = f"{_which(silent, names)}没有读数"
    elif code == "NORMAL" and (waiting := _waiting(probes)):
        text = f"{_which(waiting, names)}还没有读数"  # 刚装上，还没到门槛
    label, action = BOX_STATES[code]
    return {
        "state": code, "state_label": label, "state_text": text, "next_action": action,
        "next_device_id": str(target.device_id) if target else None,
        "attention": code not in QUIET or bool(shown_notices),
    }


def probe_state(probe, now, box=None) -> dict:
    """box：它接在哪台盒子上。盒子没装着，探头就跟盒子说“没装”“已报废”，不说正常。"""
    if box and probe.installation and not (probe.deployment or probe.needs_review or probe.disabled):
        code = "SCRAPPED" if (box.retirement or {}).get("disposition") == "SCRAPPED" else "NOT_INSTALLED"
        return {
            "state": code, "state_label": BOX_STATES[code][0], "state_text": None, "next_action": None,
            "next_device_id": None, "attention": False,
        }
    code = "DISABLED" if probe.disabled else "NO_DATA" if _no_data(probe, now) else "NORMAL"
    text = action = None
    if probe.needs_review:
        text, action = "安装记录对不上", "REVIEW"
    elif probe.installed and code != "DISABLED":
        last = probe.last_reading_at
        if code == "NO_DATA":
            action = "READ_NOW"
        if last is None:
            text = "还没有读数"
        elif code == "NO_DATA":
            text = f"{_ago(now - last)}没有读数"
    return {
        "state": code, "state_label": PROBE_STATES[code], "state_text": text, "next_action": action,
        "next_device_id": str(probe.device_id) if action else None, "attention": action is not None,
    }


def notices(box, probes, now, *, unsaved=False) -> list[dict]:
    """盒子页顶上的提示。unsaved：换过探头，这台盒子的设置还没跟着改。"""
    if _box_code(box, probes, now) in NO_SETTINGS_NOTICE:
        return []
    found = []
    if unsaved:
        found.append({"code": "SETTINGS_UNSAVED", "text": "换过探头，新设置还没发到盒子", "action": "RESEND"})
    if box.desired_revision and box.reported_revision != box.desired_revision:
        if box.sync_status == "FAILED":
            found.append({"code": "SETTINGS_REJECTED", "text": "盒子没有接受最新设置", "action": "RESEND"})
        elif box.desired_created_at and now - box.desired_created_at > SETTINGS_WAIT:
            found.append({"code": "SETTINGS_PENDING", "text": "有设置还没发到盒子", "action": None})
    return found


def credential_notice(box, probes, now) -> dict | None:
    """盒子页的到期提醒，设备列表不给：在线的会自动续，没装的也不用急着处理。
    按塘成员没有到期时间，不提醒。"""
    if not box.credential_expires_at or _box_code(box, probes, now) in {"SCRAPPED", "INSTALLING", "ACCESS_STOPPED"}:
        return None
    if box.credential_state == "EXPIRED":
        text = CREDENTIAL_EXPIRED
    elif box.credential_state == "EXPIRING":
        day = box.credential_expires_at.astimezone(CHINA)
        text = f"接入凭据 {day.month} 月 {day.day} 日到期"
    else:
        return None
    return {"code": "CREDENTIAL_EXPIRY", "text": text, "action": "TROUBLESHOOT"}


def onboarding(box, now) -> dict | None:
    """装到一半的那次接入，只在“安装中”时给。restartable 只按这里有的事实判断，能不能重开以接口为准。"""
    if _box_code(box, [], now) != "INSTALLING":
        return None
    session = box.session
    return {
        "session_id": str(session.session_id), "step": session.step, "mine": session.mine,
        "actor_name": session.actor_name, "expires_at": session.expires_at,
        "restartable": session.phase in {"CANCELLED", "EXPIRED"}
        and bool(box.deployment) and box.auth_status in {"PENDING", "ACTIVE"},
    }


def probe_readings(probe) -> list[dict]:
    """在用的每个通道最近一条。质量不合格的 value 为 None（时间照给）；停用的、设置里没有的通道不列。"""
    # insurer_monitor 引用 device_board，device_board 又引用本文件，放在这里避开循环引用
    from .alert_settings import _metric_lookup
    from .insurer_monitor import qualified_reading

    if not probe.installed or probe.disabled or not probe.device:
        return []
    metrics = _metric_lookup()
    own = {row["channel_id"]: row for row in probe.readings}
    outputs = {o["channel_key"]: o for o in (probe.device.get("template") or {}).get("outputs") or []}
    found = []
    for channel in probe.device.get("channels") or []:
        output = outputs.get(channel.get("channel_key"))
        if not output or not channel.get("enabled", True):
            continue
        code = int(output["metric_code"])
        row = own.get(channel["channel_id"])
        if row and row["metric_code"] != code:
            row = None  # 通道换过要测的东西，旧的那条不是它的读数
        qualified = qualified_reading(row) if row else None
        value = float(qualified[0]) if qualified else None
        if value == 0 and code in REFERENCE_LABELS:
            value = None  # 电导率太低时探头给 0，等于没有读数（与大屏一致）
        meta = metrics.get(code, {})
        found.append({
            "channel_id": channel["channel_id"],
            "metric_code": code,
            "label": REFERENCE_LABELS.get(code) or meta.get("name") or str(code),
            "reference": code in REFERENCE_LABELS,
            "value": value,
            "unit": (row or {}).get("unit") or output.get("unit") or meta.get("unit"),
            "observed_at": row["observed_at"] if row else None,
        })
    return found


def headline_readings(probes, now) -> list[dict]:
    """列表里盒子那一行的读数：正常出数的探头里取前两个，参考值排后面。顺序固定，刷新时不跳。"""
    shown = [
        reading for probe in probes if not _no_data(probe, now)
        for reading in probe_readings(probe) if reading["value"] is not None
    ]
    return sorted(shown, key=lambda reading: reading["reference"])[:2]
