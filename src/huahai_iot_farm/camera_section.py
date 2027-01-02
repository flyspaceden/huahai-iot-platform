"""果园摄像头读取：一块地的摄像头分区、一个视角的历史照片；轮次状态和掉线在读取时算，不写库。

照片只按照片行自己的 unit_id 给：视角改对着别的地块后，旧地块的照片不跟过去。"""

import logging
import os
import stat
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from . import camera_registry
from . import pond_map_service as maps
from .repository import fail

log = logging.getLogger(__name__)
BEIJING = timezone(timedelta(hours=8))
DUE = timedelta(hours=3)


def current_time() -> datetime:
    return datetime.now(UTC)


def round_state(expected: int, received: int, scheduled_at: datetime, now: datetime, unexplained: int) -> str:
    """unexplained：缺的视角里盒子没报失败原因的个数。缺的都报了原因就不再等 3 小时，马上定结果。"""
    if received >= expected:
        return "COMPLETE"
    if unexplained and now - scheduled_at < DUE:
        return "WAITING"
    return "PARTIAL" if received else "NOT_RECEIVED"


def camera_offline(rounds: list[dict], camera_id: UUID, now: datetime, adjusted_at: datetime | None = None) -> bool:
    """应到里有这台相机、且已过 3 小时的轮次里，最近 2 个都没有它的照片；不足 2 个不算掉线（刚登记的相机）。
    比这 2 个更新的轮次（不管过没过 3 小时）里有它的照片，也不算掉线：拍到了就马上撤掉线。
    adjusted_at：最近一次在后台调成功的时刻，比这 2 个轮次新也说明连得上。
    rounds 每项：scheduled_at、expected_cameras、photo_cameras（相机编号的集合）。"""
    camera = str(camera_id)
    due = [r for r in rounds if camera in r["expected_cameras"] and now - r["scheduled_at"] >= DUE]
    due = sorted(due, key=lambda r: r["scheduled_at"])[-2:]
    if len(due) < 2 or any(camera in r["photo_cameras"] for r in due):
        return False
    last = due[-1]["scheduled_at"]
    if adjusted_at and adjusted_at > last:
        return False
    return not any(camera in r["photo_cameras"] and r["scheduled_at"] > last for r in rounds)


def _field(tx, unit_id):
    maps.member(tx)
    tx.require("structure.unit.read")
    unit = tx.resource("unit", unit_id)
    if unit["unit_type"] != "FIELD":
        fail("VALIDATION_FAILED", "只有地块才有摄像头", 422)
    return unit


def _rounds(tx, gateways, now, active):
    """每台盒子最近的轮次，按时间升序；active 是没删除的相机，删掉的不算应到。一天最多 48 轮，加上“马上拍一次”，100 行既够今天全部，也够判断掉线。"""
    rounds = tx.all(
        """SELECT r.* FROM unnest(%s::uuid[]) g(gateway_id) CROSS JOIN LATERAL (
            SELECT round_id,gateway_id,scheduled_at,ai_round,expected_views FROM farm.camera_rounds
            WHERE organization_id=%s AND gateway_id=g.gateway_id AND scheduled_at<=%s
            ORDER BY scheduled_at DESC LIMIT 100) r ORDER BY r.scheduled_at""",
        (gateways, tx.org, now),
    )
    ids = [r["round_id"] for r in rounds]
    # 按相机和预置位对，不按视角版本对：轮次记的是到点那一刻的版本，照片记的是拍摄那一刻的版本
    photos = tx.all(
        """SELECT DISTINCT p.round_id,p.camera_id,v.preset_no FROM farm.camera_photos p
        JOIN farm.camera_views v ON v.view_id=p.view_id WHERE p.organization_id=%s AND p.round_id=ANY(%s)""",
        (tx.org, ids),
    )
    failures = tx.all(
        """SELECT round_id,camera_id,preset_no,reason FROM farm.camera_round_failures
        WHERE organization_id=%s AND round_id=ANY(%s) ORDER BY reported_at,failure_id""",
        (tx.org, ids),
    )
    got = {(p["round_id"], str(p["camera_id"]), p["preset_no"]) for p in photos}
    # 盒子可以只报“整台相机”或“整台盒子”没拍到；同一视角报过几次取最后一次
    reasons = {
        (f["round_id"], str(f["camera_id"]) if f["camera_id"] else None, f["preset_no"]): f["reason"]
        for f in failures
    }
    for r in rounds:
        rid = r["round_id"]
        views = [(v["camera_id"], v["preset_no"]) for v in r["expected_views"] if str(v["camera_id"]) in active]
        r["expected"] = len(views)
        r["missing"] = [
            (camera, preset, reasons.get((rid, camera, preset)) or reasons.get((rid, camera, None))
             or reasons.get((rid, None, None)))
            for camera, preset in views if (rid, camera, preset) not in got
        ]
        r["expected_cameras"] = {camera for camera, _ in views}
        r["photo_cameras"] = {camera for round_id, camera, _ in got if round_id == rid}
    return rounds


def _round_today(r, numbers, now):
    received = r["expected"] - len(r["missing"])
    return {
        "scheduled_at": r["scheduled_at"].astimezone(BEIJING),
        "ai_round": r["ai_round"],
        "expected": r["expected"],
        "received": received,
        "state": round_state(r["expected"], received, r["scheduled_at"], now,
                             sum(reason is None for _, _, reason in r["missing"])),
        "missing": [
            {"camera_no": numbers.get(camera), "preset_no": preset, "reason": reason}
            for camera, preset, reason in r["missing"]
        ],
    }


def _ptz_adjust(tx, cameras, gateways):
    """{相机编号: (能不能调, 占用人)}，只含在用的球机。盒子不在线或不支持优先于“被别人占用”。"""
    from . import camera_ptz

    ptz = [c for c in cameras if c["kind"] == "PTZ" and c["status"] == "ACTIVE"]
    # 只问这个基地名下的盒子：盒子挪走后 camera_ptz_box_state 会报错，算不在线
    boxes = {str(c["gateway_id"]) for c in ptz} & {str(g) for g in gateways}
    states = {box: tx.one("SELECT farm.camera_ptz_box_state(%s) AS state", (box,))["state"] for box in boxes}
    taken = camera_ptz.occupiers(tx, [c["camera_id"] for c in ptz])
    result = {}
    for c in ptz:
        state, by = states.get(str(c["gateway_id"]), "OFFLINE"), taken.get(str(c["camera_id"]))
        result[str(c["camera_id"])] = ("OCCUPIED", by) if state == "READY" and by else (state, None)
    return result


def _views(tx, unit_id, cameras, numbers, adjust):
    """现行版本对着这块地的视角，各带这块地的最新一张照片。"""
    rows = tx.all(
        """SELECT v.view_id,v.camera_id,v.preset_no,v.purpose,v.sample_tree_id,v.name,v.active,
            p.photo_id,p.captured_at,p.asset_id,p.thumb_asset_id,
            -- 这台相机这个预置位最近一次存预置位的版本（之后改名、改用途加的版本不带方向列）
            (SELECT c.created_at FROM farm.camera_views a JOIN farm.camera_ptz_commands c
                ON c.organization_id=a.organization_id AND c.request_id=a.ptz_command_id
                WHERE a.organization_id=v.organization_id AND a.camera_id=v.camera_id
                AND a.preset_no IS NOT DISTINCT FROM v.preset_no
                ORDER BY a.created_at DESC,a.view_id DESC LIMIT 1) AS adjusted_at
        FROM (SELECT DISTINCT ON (camera_id,preset_no) * FROM farm.camera_views
            WHERE organization_id=%s AND camera_id=ANY(%s)
            ORDER BY camera_id,preset_no,created_at DESC,view_id DESC) v
        LEFT JOIN LATERAL (
            SELECT p.photo_id,p.captured_at,p.asset_id,p.thumb_asset_id FROM farm.camera_photos p
            JOIN farm.camera_views w ON w.view_id=p.view_id
            WHERE p.organization_id=v.organization_id AND p.camera_id=v.camera_id AND p.unit_id=v.unit_id
            AND w.preset_no IS NOT DISTINCT FROM v.preset_no
            ORDER BY p.captured_at DESC,p.photo_id DESC LIMIT 1) p ON true
        WHERE v.unit_id=%s""",
        (tx.org, [c["camera_id"] for c in cameras], unit_id),
    )
    latest = ("photo_id", "captured_at", "asset_id", "thumb_asset_id")
    rows.sort(key=lambda v: (numbers[str(v["camera_id"])], v["preset_no"] or 0, str(v["camera_id"])))
    return [
        {
            "view_id": v["view_id"],
            "camera_id": v["camera_id"],
            "camera_no": numbers[str(v["camera_id"])],
            **{key: v[key] for key in ("preset_no", "purpose", "sample_tree_id", "name", "active")},
            "latest": {key: v[key] for key in latest} if v["photo_id"] else None,
            # 停用的视角、枪机：null
            "ptz_adjust": adjust.get(str(v["camera_id"]), (None, None))[0] if v["active"] else None,
            "ptz_occupied_by": adjust.get(str(v["camera_id"]), (None, None))[1] if v["active"] else None,
            "adjusted_at": v["adjusted_at"],
        }
        for v in rows
    ]


def section(tx, unit_id: UUID, *, now: datetime) -> dict:
    unit = _field(tx, unit_id)
    station = unit["station_id"]
    can_edit = "structure.unit.update" in tx.permissions() and maps.can_write(tx, station)
    boxes = tx.all(
        "SELECT gateway_id,coalesce(nullif(display_name,''),gateway_code) AS name,auth_status "
        "FROM farm.camera_station_gateways(%s)",
        (station,),
    )
    gateways = [box["gateway_id"] for box in boxes]
    schedules = {
        row.pop("gateway_id"): row
        for row in tx.all(
            """SELECT gateway_id,capture_minutes,ai_minutes,capture_hours,ai_hours,to_char(night_start,'HH24:MI') AS night_start,
            to_char(night_end,'HH24:MI') AS night_end,version,at_sunrise,at_sunset FROM farm.camera_schedules
            WHERE organization_id=%s AND gateway_id=ANY(%s)""",
            (tx.org, gateways),
        )
    }
    cameras = tx.all(
        """SELECT c.gateway_id,c.camera_id,c.slot_no,c.kind,c.model,host(c.lan_address) AS lan_address,
            c.status,c.version,(SELECT max(p.captured_at) FROM farm.camera_photos p
            WHERE p.organization_id=c.organization_id AND p.camera_id=c.camera_id) AS last_photo_at,
            (SELECT max(p.completed_at) FROM farm.camera_ptz_commands p WHERE p.organization_id=c.organization_id
            AND p.camera_id=c.camera_id AND p.status='OK' AND p.action<>'END') AS adjusted_at
        FROM farm.cameras c WHERE c.organization_id=%s AND c.station_id=%s
        ORDER BY c.slot_no,c.created_at,c.camera_id""",
        (tx.org, station),
    )
    numbers = {str(c["camera_id"]): c["slot_no"] for c in cameras}
    # 删掉的相机：照片墙、轮次里都不再出现；照片和存证还在库里
    live = [c for c in cameras if c["status"] == "ACTIVE"]
    rounds = _rounds(tx, gateways, now, {str(c["camera_id"]) for c in live})
    today = now.astimezone(BEIJING).date()
    for box in boxes:
        own = [r for r in rounds if r["gateway_id"] == box["gateway_id"]]
        box["schedule"] = schedules.get(box["gateway_id"])
        box["cameras"] = [
            {key: value for key, value in c.items() if key not in ("gateway_id", "adjusted_at")}
            | {"offline": c["status"] == "ACTIVE" and camera_offline(own, c["camera_id"], now, c["adjusted_at"])}
            for c in cameras if c["gateway_id"] == box["gateway_id"]
        ]
        # 能不能填非整点时间、能不能马上拍；只读成员用不到，给 null
        box["times"] = camera_registry.box_times(tx, box["gateway_id"]) if can_edit else None
        # 今天的日出日落，和今天一共拍哪些时刻（手动的加日出日落）；没设过计划时 day_minutes 为 null
        box["sun"] = camera_registry.sun_times(tx, box["gateway_id"], today)
        box["day_minutes"] = tx.one(
            "SELECT farm.camera_day_minutes(%s,%s) AS minutes", (box["gateway_id"], today))["minutes"]
        box["rounds_today"] = [
            _round_today(r, numbers, now) for r in own
            if r["expected"] and r["scheduled_at"].astimezone(BEIJING).date() == today
        ]
    return {
        "unit": {"unit_id": unit["unit_id"], "name": unit["name"], "station_id": station},
        "can_edit": can_edit,
        # 摘要是全公司的，只给公司负责人；页面据此显示“存证”页签
        "can_view_evidence": tx.is_company_permission_owner(),
        "boxes": boxes,
        # 只有能调的人才算（要查盒子状态）；只读成员的 ptz_adjust 一律 null
        "views": _views(
            tx, unit_id, live, numbers, _ptz_adjust(tx, cameras, gateways) if can_edit else {}
        ),
        "sample_trees": tx.all(
            "SELECT tree_id,code,name,note,location_asset_id,status,version FROM farm.sample_trees "
            "WHERE organization_id=%s AND unit_id=%s ORDER BY code",
            (tx.org, unit_id),
        ),
    }


def _cursor(value):
    """游标 = 上一页最后一张的“拍摄时间|照片编号”；只有时间的话，同一时刻的几张会漏。"""
    try:
        captured_at, photo_id = value.split("|")
        captured_at = datetime.fromisoformat(captured_at)
        if captured_at.tzinfo is None:
            raise ValueError
        return captured_at, UUID(photo_id)
    except ValueError:
        fail("VALIDATION_FAILED", "翻页位置无效，请重新读取", 422)


def photos(
    tx, unit_id: UUID, camera_id: UUID, preset_no: int | None, *, before: str | None, limit: int
) -> dict:
    """一个视角在这块地的历史照片，新的在前；before 原样传回上一页的 next_before。
    adjustments：这块地、这个视角存过预置位的版本（新的在前）。
    view_ids 是这次调整管到的版本：存预置位加的版本，加上之后改名、改用途加的版本
    （直到下一次存预置位）；照片墙按它插“方向调整”分隔线。
    ai：这张照片的 AI 结论（见 camera_ai_reads.photo_ai）。
    两样都只加在这里，不加在 photo_page：大屏、保险只读投影不给调整记录和 AI 结论。"""
    from . import camera_ai_reads

    _field(tx, unit_id)
    page = photo_page(tx, unit_id, camera_id, preset_no, before=before, limit=limit)
    found = camera_ai_reads.photo_ai(tx, [item["photo_id"] for item in page["items"]], now=current_time())
    for item in page["items"]:
        item["ai"] = found[str(item["photo_id"])]
    rows = tx.all(
        """SELECT v.view_id,v.unit_id,c.created_at AS adjusted_at,u.display_name AS adjusted_by,
            v.ptz_pan_deg,v.ptz_tilt_deg,v.ptz_zoom,v.ptz_before
        FROM farm.camera_views v
        LEFT JOIN farm.camera_ptz_commands c
            ON c.organization_id=v.organization_id AND c.request_id=v.ptz_command_id
        LEFT JOIN farm.business_users u ON u.user_id=v.created_by
        WHERE v.organization_id=%s AND v.camera_id=%s
        AND v.preset_no IS NOT DISTINCT FROM %s::smallint
        ORDER BY v.created_at,v.view_id""",
        (tx.org, camera_id, preset_no),
    )
    adjustments, current = [], None
    for r in rows:
        if r["adjusted_at"] is None:
            if current is not None:
                current["view_ids"].append(r["view_id"])
            continue
        current = {
            "view_id": r["view_id"],
            "view_ids": [r["view_id"]],
            "adjusted_at": r["adjusted_at"],
            "adjusted_by": r["adjusted_by"],
            "position": _numbers(r["ptz_pan_deg"], r["ptz_tilt_deg"], r["ptz_zoom"]),
            "before": _numbers(*(r["ptz_before"].get(k) for k in POSITION)) if r["ptz_before"] else None,
        }
        if str(r["unit_id"]) == str(unit_id):
            adjustments.append(current)
    page["adjustments"] = adjustments[::-1]
    return page


POSITION = ("pan_deg", "tilt_deg", "zoom")


def _numbers(*values):
    return {key: None if value is None else float(value) for key, value in zip(POSITION, values, strict=True)}


def photo_page(
    tx, unit_id: UUID, camera_id: UUID, preset_no: int | None, *, before: str | None, limit: int
) -> dict:
    """photos 的查询本身，不查权限：大屏、保险只读投影（camera_reads）由调用方先管好范围再调。"""
    captured_at, photo_id = _cursor(before) if before else (None, None)
    rows = tx.all(
        """SELECT p.photo_id,p.view_id,p.captured_at,p.received_at,p.kind,p.asset_id,p.thumb_asset_id,
            p.width,p.height
        FROM farm.camera_photos p JOIN farm.camera_views v ON v.view_id=p.view_id
        WHERE p.organization_id=%s AND p.unit_id=%s AND p.camera_id=%s
        AND v.preset_no IS NOT DISTINCT FROM %s::smallint
        AND (%s::timestamptz IS NULL OR (p.captured_at,p.photo_id)<(%s::timestamptz,%s::uuid))
        ORDER BY p.captured_at DESC,p.photo_id DESC LIMIT %s""",
        (tx.org, unit_id, camera_id, preset_no, captured_at, captured_at, photo_id, limit + 1),
    )
    items, last = rows[:limit], rows[limit - 1] if len(rows) > limit else None
    return {
        "items": items,
        "next_before": f"{last['captured_at'].isoformat()}|{last['photo_id']}" if last else None,
    }


def authorize_asset(tx, asset):
    """media._asset_access 的摄像头分支：照片和缩略图按照片行的地块；样本树照片按样本树的地块，
    还没挂到树上的只有上传者能看；调球机预览图按指令的地块（下单时视角对着的地块）。看不到一律 404。"""
    if asset["upload_purpose"] == "SAMPLE_TREE_PHOTO":
        rows = tx.all(
            "SELECT DISTINCT unit_id FROM farm.sample_trees "
            "WHERE organization_id=%s AND location_asset_id=%s",
            (tx.org, asset["asset_id"]),
        )
        if not rows and str(asset["uploaded_by"]) == str(tx.actor):
            tx.membership()
            return asset
    elif asset["upload_purpose"] == "CAMERA_PREVIEW":
        rows = tx.all(
            "SELECT c.unit_id FROM farm.camera_ptz_previews p JOIN farm.camera_ptz_commands c "
            "ON c.organization_id=p.organization_id AND c.request_id=p.request_id "
            "WHERE p.organization_id=%s AND p.asset_id=%s AND p.state='DONE'",
            (tx.org, asset["asset_id"]),
        )
    else:
        rows = tx.all(
            "SELECT unit_id FROM farm.camera_photos WHERE organization_id=%s "
            "AND (asset_id=%s OR thumb_asset_id=%s)",
            (tx.org, asset["asset_id"], asset["asset_id"]),
        )
    scope, params = tx.scope_sql("unit", "u")
    if not tx.one(
        f"SELECT 1 AS found FROM farm.production_units u WHERE u.organization_id=%s "
        f"AND u.unit_id=ANY(%s) AND ({scope}) LIMIT 1",
        (tx.org, [row["unit_id"] for row in rows], *params),
    ):
        fail()
    return asset


def photo_path(root: Path | None, asset_id: UUID) -> Path:
    """照片文件的位置。每次都核对目录（真实目录、路径里没有链接、其他人没有权限、本进程可读），
    不合格回 503；目录恢复后不用重启。"""
    if root is None:
        fail("CAMERA_STORAGE_UNAVAILABLE", "摄像头照片目录尚未配置，请联系管理员", 503)
    try:
        mode = root.lstat().st_mode
        valid = (stat.S_ISDIR(mode) and not stat.S_IMODE(mode) & 0o007
                 and root.resolve() == root and os.access(root, os.R_OK | os.X_OK))
    except (OSError, RuntimeError):
        valid = False
    if not valid:
        log.warning("摄像头照片目录不可用：%s（须为可读的真实目录，且其他人没有权限）", root)
        fail("CAMERA_STORAGE_UNAVAILABLE", "摄像头照片暂时无法读取，请联系管理员", 503)
    return root / str(asset_id)
