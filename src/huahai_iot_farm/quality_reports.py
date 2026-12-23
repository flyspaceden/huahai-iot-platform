"""报告汇总、资料与版本；原始记录和原件仍沿各来源ACL。"""

from copy import deepcopy
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg.types.json import Jsonb

from .koi_board import _natural_key
from .permission_items import SCREEN_VIEWER
from .repository import FarmError, digest, fail, items, like, narrow, serializable

READ, GENERATE, DOWNLOAD = "reports.read", "reports.generate", "reports.download"
LAB_READ, LAB_EDIT = "lab.read", "lab.edit"
STANDARD_READ, STANDARD_EDIT = "report_standards.read", "report_standards.configure"
LAB_CATEGORIES = {"QUALIFICATION", "LAB_REPORT", "OTHER"}
LAB_SCOPES = {"COMPANY", "STATION", "UNIT"}
ALL = {READ, GENERATE, DOWNLOAD, LAB_READ, LAB_EDIT, STANDARD_READ, STANDARD_EDIT}


def read_scope_sql(tx, alias="u"):
    """基地共享只读：基地本身或其中任一塘的当前授权，不扩大写范围。
    “只看大屏”（含办公室大屏幕账号）农事侧只有基础结构读取，不派生报告 / 化验资料的共享阅读；
    例外是大屏读取事务（screen_surface）：大屏只用它读本基地塘口挂的化验单（列表与原件，只读），
    检测报告列表 / 详情不走大屏事务，仍然关着。"""
    member = tx.membership()
    if member.get("role_code") == "INSURER_VIEWER":
        # 保险查看替身不享受“整个基地共享”（第 2 期做报告和检测资料时再按设计稿放开）
        return "FALSE", []
    if (member.get("role_code") == SCREEN_VIEWER and not tx.is_company_permission_owner()
            and not getattr(tx, "screen_surface", False)):
        return "FALSE", []
    station, sp = tx.scope_sql("station", "shared_s")
    unit, up = tx.scope_sql("unit", "shared_u")
    return (
        f"EXISTS(SELECT 1 FROM iot.stations shared_s WHERE shared_s.organization_id=%s "
        f"AND shared_s.station_id={alias}.station_id AND (({station}) OR EXISTS(SELECT 1 "
        f"FROM farm.production_units shared_u WHERE shared_u.organization_id=shared_s.organization_id "
        f"AND shared_u.station_id=shared_s.station_id AND ({unit}))))",
        [tx.org, *sp, *up],
    )


def lab_visibility_sql(tx, alias="d"):
    """资料三层可见：公司级——本公司任一基地 / 塘有共享读；基地级——其中任一基地有共享读；
    塘级——与原来一样，任一关联塘有共享读。只看大屏的例外沿用 read_scope_sql（返回 FALSE）。"""
    company, cp = read_scope_sql(tx, "vis_c")
    station, sp = read_scope_sql(tx, "vis_s")
    unit, up = read_scope_sql(tx, "vis_u")
    return (
        f"""(CASE {alias}.scope_level
        WHEN 'COMPANY' THEN EXISTS(SELECT 1 FROM iot.stations vis_c
            WHERE vis_c.organization_id={alias}.organization_id AND ({company}))
        WHEN 'STATION' THEN EXISTS(SELECT 1 FROM iot.stations vis_s
            WHERE vis_s.organization_id={alias}.organization_id AND vis_s.station_id=ANY({alias}.station_ids)
            AND ({station}))
        ELSE EXISTS(SELECT 1 FROM unnest({alias}.unit_ids) vis_x(unit_id)
            JOIN farm.production_units vis_u ON vis_u.unit_id=vis_x.unit_id
            AND vis_u.organization_id={alias}.organization_id WHERE ({unit})) END)""",
        [*cp, *sp, *up],
    )


def pond_documents_sql(alias="d", *, payload_check=True):
    """某口塘下应列出的资料，带一个位置参数（塘 uuid）：公司级全部；塘当前所属基地的基地级
    （以后新建 / 换基地的塘按当前基地实时算）；塘级按 unit_ids，payload_check 时再按当前版本
    payload 的 v1/v2 塘快照核对（大屏原有判定）。不含可见性，须与 lab_visibility_sql 同用。"""
    snapshot = (
        f""" AND EXISTS(SELECT 1 FROM farm.lab_document_versions pd_v
            WHERE pd_v.organization_id={alias}.organization_id AND pd_v.document_id={alias}.document_id
            AND pd_v.version={alias}.current_version
            AND ((pd_v.payload->'unit_ids') @> jsonb_build_array(pd_u.unit_id::text) OR (
                coalesce(pd_v.payload->>'schema_version','1')='1'
                AND (pd_v.payload->'unit_ids' IS NULL OR pd_v.payload->'unit_ids' IN ('null'::jsonb,'[]'::jsonb))
                AND pd_v.payload->>'unit_id'=pd_u.unit_id::text)))"""
        if payload_check
        else ""
    )
    return (
        f"""EXISTS(SELECT 1 FROM farm.production_units pd_u
        WHERE pd_u.organization_id={alias}.organization_id AND pd_u.unit_id=%s::uuid AND (CASE {alias}.scope_level
        WHEN 'COMPANY' THEN TRUE
        WHEN 'STATION' THEN pd_u.station_id=ANY({alias}.station_ids)
        ELSE pd_u.unit_id=ANY({alias}.unit_ids){snapshot} END))"""
    )


def lab_document_visible(tx, document_id):
    scope, args = lab_visibility_sql(tx, "d")
    return bool(
        tx.one(
            f"""SELECT d.document_id FROM farm.lab_documents d
            WHERE d.organization_id=%s AND d.document_id=%s AND ({scope})""",
            (tx.org, document_id, *args),
        )
    )


def has_base_read(tx):
    scope, args = read_scope_sql(tx, "candidate")
    return bool(
        tx.one(
            f"SELECT 1 FROM iot.stations candidate WHERE candidate.organization_id=%s AND ({scope}) LIMIT 1",
            (tx.org, *args),
        )
    )


def require_any(tx, codes):
    tx.membership()
    if set(codes) & {READ, LAB_READ} and has_base_read(tx):
        return
    if not tx.permissions() & set(codes):
        fail("SCOPE_FORBIDDEN", "没有此功能的操作权限", 403)


def permissions(tx, unit_ids=None):
    allowed = tx.permissions()
    readable = has_base_read(tx) if unit_ids is None else _can_scope(tx, unit_ids, read=True)
    writable = True if unit_ids is None else _can_scope(tx, unit_ids)
    return {
        "can_read": readable,
        "can_generate": GENERATE in allowed and writable,
        "can_download": DOWNLOAD in allowed and readable,
        "can_read_lab": readable,
        "can_edit_lab": LAB_EDIT in allowed and writable,
        "can_edit_company_lab": LAB_EDIT in allowed and tx.is_company_permission_owner(),
        "can_read_standards": bool(allowed & {STANDARD_READ, STANDARD_EDIT}),
        "can_configure_standards": STANDARD_EDIT in allowed,
    }


def unit_scope(tx, unit_ids, *, read=False):
    if not unit_ids:
        fail("DEPENDENCY_NOT_READY", "对象尚无明确的塘口范围", 409)
    for identity in set(map(str, unit_ids)):
        if not read:
            tx.resource("unit", identity)
            continue
        scope, args = read_scope_sql(tx)
        if not tx.one(
            f"""SELECT u.unit_id FROM farm.production_units u
            WHERE u.organization_id=%s AND u.unit_id=%s AND ({scope})""",
            (tx.org, identity, *args),
        ):
            fail()


def batch_units(tx, batch_id, *, read=False, trusted=False):
    batch = tx.one(
        "SELECT p.*,b.batch_code,b.start_date,b.end_date,b.status FROM farm.batch_profiles p "
        "JOIN iot.production_batches b USING(batch_id) WHERE p.organization_id=%s AND p.batch_id=%s",
        (tx.org, batch_id),
    )
    if not batch:
        fail()
    rows = tx.all(
        """SELECT DISTINCT c.unit_id FROM farm.cycle_batch_links l JOIN farm.unit_cycles c USING(cycle_id)
        JOIN farm.business_records b ON
        b.current_revision_id=l.introduced_by_revision_id
        WHERE l.organization_id=%s AND l.batch_id=%s AND l.valid_until IS NULL AND
        c.state<>'VOIDED' ORDER BY c.unit_id""",
        (tx.org, batch_id),
    )
    ids = [row["unit_id"] for row in rows]
    if not trusted:
        unit_scope(tx, ids, read=read)
    return batch, ids


def options(tx):
    require_any(tx, ALL)
    scope, parameters = read_scope_sql(tx, "u")
    units = tx.all(
        f"""SELECT u.unit_id,u.station_id,u.unit_type,u.code,u.name,s.name AS base_name,
        z.business_timezone,z.version AS timezone_version FROM farm.production_units u
        JOIN iot.stations s USING(station_id) LEFT JOIN farm.site_settings z
        ON z.organization_id=u.organization_id AND z.station_id=u.station_id
        WHERE u.organization_id=%s AND u.unit_type IN ('POND','FIELD') AND ({scope})
        ORDER BY s.name,u.code,u.unit_id LIMIT 5001""",
        (tx.org, *parameters),
    )
    if len(units) > 5000:
        fail("DEPENDENCY_NOT_READY", "授权塘口和地块目录过多，请先缩小资源范围", 409)
    # 下拉里一个基地挨着一个基地，塘在前、地块在后，2 号塘在 10 号塘前面
    units.sort(key=lambda row: (
        _natural_key(row["base_name"]), row["unit_type"] != "POND", _natural_key(row["name"]), str(row["unit_id"])
    ))
    for row in units:
        # 地块只能挂检测资料，养殖报告只适用于塘口
        row.update(
            can_generate=row["unit_type"] == "POND" and GENERATE in tx.permissions()
            and _can_scope(tx, [row["unit_id"]]),
            can_edit_lab=LAB_EDIT in tx.permissions() and _can_scope(tx, [row["unit_id"]]),
        )
    stations = tx.all(
        f"""SELECT u.station_id,u.name AS base_name FROM iot.stations u
        WHERE u.organization_id=%s AND ({scope}) ORDER BY u.name,u.station_id LIMIT 2001""",
        (tx.org, *parameters),
    )
    if len(stations) > 2000:
        fail("DEPENDENCY_NOT_READY", "授权基地目录过多，请先缩小资源范围", 409)
    lab_edit = LAB_EDIT in tx.permissions()
    for row in stations:
        row["can_edit_lab"] = lab_edit and _can_station(tx, row["station_id"])
    batches = []
    candidates = tx.all(
        """SELECT p.batch_id,b.batch_code,b.status,b.start_date,b.end_date,s.name AS species_name
        FROM farm.batch_profiles p JOIN iot.production_batches b USING(batch_id)
        LEFT JOIN farm.species s ON s.species_id=p.species_id
        WHERE p.organization_id=%s ORDER BY b.start_date DESC,p.batch_id LIMIT 2001""",
        (tx.org,),
    )
    if len(candidates) > 2000:
        fail("DEPENDENCY_NOT_READY", "批次目录过多，不能使用截断结果", 409)
    for row in candidates:
        try:
            batch, ids = batch_units(tx, row["batch_id"], read=True)
        except FarmError as error:
            if error.status in {403, 404} or error.code == "DEPENDENCY_NOT_READY":
                continue
            raise
        row["unit_ids"] = ids
        row.update(
            can_generate=GENERATE in tx.permissions() and _can_scope(tx, ids),
            can_edit_lab=LAB_EDIT in tx.permissions() and _can_scope(tx, ids),
        )
        zone = tx.one(
            """SELECT business_timezone,version FROM farm.site_settings WHERE organization_id=%s AND
station_id=%s""",
            (tx.org, batch["station_id"]),
        )
        row.update(
            business_timezone=zone["business_timezone"] if zone else None,
            timezone_version=zone["version"] if zone else None,
        )
        batches.append(row)
    if len(batches) > 2000:
        fail("DEPENDENCY_NOT_READY", "授权批次目录过多，不能使用截断结果", 409)
    from . import koi_manual
    from .species_alerts import metric_options

    metrics = koi_manual.company_metric_options(tx, metric_options())
    return {
        "unit_options": units,
        "station_options": stations,
        "batch_options": batches,
        "metric_options": metrics,
        "permissions": permissions(tx),
    }


def _comparison_scope(body, scope, now):
    choice = getattr(body, "comparison", None)
    if choice is None:
        return scope
    zone = ZoneInfo(scope["time_zone"])
    try:
        if choice.mode == "PREVIOUS_EQUAL_DAYS":
            days = (body.date_to - body.date_from).days + 1
            first = body.date_from - timedelta(days=days)
            last = body.date_from - timedelta(days=1)
        else:
            first, last = choice.date_from, choice.date_to
        if last > now.astimezone(zone).date():
            fail("VALIDATION_FAILED", "对比期只能选择已发生的日期", 422)
        start = datetime.combine(first, time.min, zone).astimezone(UTC)
        end = min(datetime.combine(last + timedelta(days=1), time.min, zone).astimezone(UTC), now)
        primary_end = datetime.combine(body.date_to + timedelta(days=1), time.min, zone).astimezone(UTC)
        if choice.mode == "PREVIOUS_EQUAL_DAYS" and scope["time_to"] < primary_end:
            local = scope["time_to"].astimezone(zone)
            wall_time = datetime.combine(last, local.time()).replace(tzinfo=None, fold=0)
            candidate = wall_time.replace(tzinfo=zone)
            if (candidate.utcoffset() != candidate.replace(fold=1).utcoffset()
                    or candidate.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != wall_time):
                fail("VALIDATION_FAILED", "对比期的当地截止时刻不唯一或不存在，请手动选择日期", 422)
            end = candidate.astimezone(UTC)
        if start >= end:
            fail("VALIDATION_FAILED", "对比期尚未发生或日期范围无效", 422)
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        if min(start, scope["time_from"]) < epoch:
            fail("VALIDATION_FAILED", "两期对比日期早于系统支持的采样起点，请重新选择", 422)
    except (OverflowError, ValueError):
        fail("VALIDATION_FAILED", "日期范围无法生成对比期，请手动选择可用日期", 422)
    selector = choice.model_dump(mode="json", exclude_none=True)
    return scope | {
        "comparison_key": digest({"version": 1, "selector": selector}),
        "comparison_spec": {
            "version": 1, "selector": selector, "date_from": first.isoformat(),
            "date_to": last.isoformat(), "time_from": start.isoformat(),
            "time_to": end.isoformat(), "time_zone": scope["time_zone"],
        },
    }


def resolve_scope(tx, body, now=None, *, trusted=False, read=False):
    now = now or datetime.now(UTC)
    if body.report_type == "POND_PERIOD":
        if read:
            unit_scope(tx, [body.unit_id], read=True)
            unit = tx.one(
                "SELECT * FROM farm.production_units WHERE organization_id=%s AND unit_id=%s",
                (tx.org, body.unit_id),
            )
        else:
            unit = tx.resource("unit", body.unit_id)
        if not unit or unit["unit_type"] != "POND":
            fail("VALIDATION_FAILED", "养殖报告只适用于塘口", 422)
        setting = tx.one(
            """SELECT business_timezone,version FROM farm.site_settings WHERE organization_id=%s AND
station_id=%s""",
            (tx.org, unit["station_id"]),
        )
        if not setting:
            fail("DEPENDENCY_NOT_READY", "基地时区未配置，不能猜测报告日期范围", 409)
        if (
            body.expected_timezone_version is not None
            and body.expected_timezone_version != setting["version"]
        ):
            fail("VERSION_CONFLICT", "基地时区已有新版本，请重新读取", 409)
        try:
            zone = ZoneInfo(setting["business_timezone"])
        except (ValueError, ZoneInfoNotFoundError):
            fail("DEPENDENCY_NOT_READY", "基地时区无法核对", 409)
        if body.date_to > now.astimezone(zone).date():
            fail("VALIDATION_FAILED", "报告只能选择已发生的日期", 422)
        try:
            starts = datetime.combine(body.date_from, time.min, zone).astimezone(UTC)
            ends = min(
                datetime.combine(body.date_to + timedelta(days=1), time.min, zone).astimezone(UTC), now
            )
        except (OverflowError, ValueError):
            fail("VALIDATION_FAILED", "报告日期范围无法转换，请选择可用日期", 422)
        if starts >= ends:
            fail("VALIDATION_FAILED", "所选报告区间尚未发生", 422)
        return _comparison_scope(body, {
            "report_type": "POND_PERIOD",
            "unit_id": unit["unit_id"],
            "batch_id": None,
            "unit_ids": [unit["unit_id"]],
            "title": unit["name"] + "养殖报告",
            "date_from": body.date_from,
            "date_to": body.date_to,
            "time_from": starts,
            "time_to": ends,
            "time_zone": setting["business_timezone"],
        }, now)
    batch, ids = batch_units(tx, body.batch_id, read=read, trusted=trusted)
    old = tx.one(
        "SELECT report_id FROM farm.quality_reports WHERE organization_id=%s AND batch_id=%s",
        (tx.org, body.batch_id),
    )
    if batch["status"] != "COMPLETED" and not old:
        fail("DEPENDENCY_NOT_READY", "该批次尚未结束，结束后自动生成首次批次报告", 409)
    from .quality_report_facts import batch_arrivals, current_sources

    source_rows = current_sources(tx)
    if batch["status"] == "ACTIVE":
        frozen = tx.one(
            """SELECT v.unit_ids,v.payload FROM farm.quality_report_versions v
            JOIN farm.quality_reports r USING(organization_id,report_id)
            WHERE r.organization_id=%s AND r.report_id=%s AND v.version=r.latest_version""",
            (tx.org, old["report_id"]),
        )
        if not frozen:
            fail("DEPENDENCY_NOT_READY", "批次仍在养殖，结批后生成完整报告；期间可生成塘口时段报告", 409)
        from .quality_report_analysis import instant

        fixed = frozen["payload"]
        end = instant(fixed["time_to"])
        arrivals, _ = batch_arrivals(
            [row for row in source_rows if instant(row["occurred_at"]) < end], body.batch_id
        )
        original_units = {str(identity): identity for identity in frozen["unit_ids"]}
        original_units.update({identity: UUID(identity) for identity in arrivals})
        ids = sorted(original_units.values(), key=str)
        if not trusted:
            unit_scope(tx, ids, read=read)
        return {
            "report_type": "BATCH",
            "unit_id": None,
            "batch_id": body.batch_id,
            "unit_ids": ids,
            "title": batch["batch_code"] + "批次报告",
            **{key: fixed[key] for key in ("date_from", "date_to", "time_zone")},
            "time_from": instant(fixed["time_from"]),
            "time_to": end,
        }
    if batch["status"] != "COMPLETED":
        fail("DEPENDENCY_NOT_READY", "批次尚未结束或原关联已作废，不能生成完整批次报告", 409)
    arrivals, _ = batch_arrivals(source_rows, body.batch_id)
    if not arrivals:
        fail("DEPENDENCY_NOT_READY", "批次实际放养来源不足，不能猜测开始日期", 409)
    setting = tx.one(
        "SELECT business_timezone FROM farm.site_settings WHERE organization_id=%s AND station_id=%s",
        (tx.org, batch["station_id"]),
    )
    if not setting:
        fail("DEPENDENCY_NOT_READY", "批次基地时区未配置", 409)
    closed = tx.one(
        """SELECT max(c.closed_at) AS closed_at FROM farm.cycle_batch_links l JOIN farm.unit_cycles c
USING(cycle_id)
        WHERE l.organization_id=%s AND l.batch_id=%s AND l.valid_until IS NULL AND
        c.state<>'VOIDED'""",
        (tx.org, body.batch_id),
    )["closed_at"]
    start, end = min(arrivals.values()), closed
    if not end or start >= end:
        fail("DEPENDENCY_NOT_READY", "批次结束时间不足或矛盾", 409)
    try:
        zone = ZoneInfo(setting["business_timezone"])
    except (ValueError, ZoneInfoNotFoundError):
        fail("DEPENDENCY_NOT_READY", "批次基地时区无法核对", 409)
    return {
        "report_type": "BATCH",
        "unit_id": None,
        "batch_id": body.batch_id,
        "unit_ids": ids,
        "title": batch["batch_code"] + "批次报告",
        "date_from": start.astimezone(zone).date(),
        "date_to": end.astimezone(zone).date(),
        "time_from": start,
        "time_to": end + timedelta(microseconds=1),
        "time_zone": setting["business_timezone"],
    }


def create(tx, body, actor=None):
    tx.require(GENERATE)
    if body.unit_id:
        tx.resource("unit", body.unit_id)
    elif body.batch_id:
        batch_units(tx, body.batch_id)

    def apply():
        scope = resolve_scope(tx, body)
        lock_scope = {
            key: scope[key]
            for key in ("report_type", "unit_id", "batch_id", "date_from", "date_to", "time_zone")
        }
        if scope.get("comparison_key") is not None:
            lock_scope["comparison_key"] = scope["comparison_key"]
        tx.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            ("quality-report:" + digest(serializable(lock_scope)),),
        )
        if body.report_type == "BATCH":
            report = tx.one(
                "SELECT * FROM farm.quality_reports WHERE organization_id=%s AND batch_id=%s FOR UPDATE",
                (tx.org, body.batch_id),
            )
        else:
            report = tx.one(
                """SELECT * FROM farm.quality_reports WHERE organization_id=%s AND unit_id=%s
            AND date_from=%s AND date_to=%s AND time_zone=%s
            AND comparison_key IS NOT DISTINCT FROM %s FOR UPDATE""",
                (tx.org, body.unit_id, body.date_from, body.date_to, scope["time_zone"],
                 scope.get("comparison_key")),
            )
        if not report:
            values = dict(scope)
            if values.get("comparison_spec") is not None:
                values["comparison_spec"] = Jsonb(values["comparison_spec"])
            report = tx.insert(
                "quality_reports",
                {"organization_id": tx.org, "report_id": uuid4(), "created_by": tx.actor, **values},
            )
        else:
            tx.execute(
                """UPDATE farm.quality_reports SET time_from=%s,time_to=%s,unit_ids=%s,comparison_spec=%s
                WHERE organization_id=%s AND
report_id=%s""",
                (scope["time_from"], scope["time_to"], scope["unit_ids"],
                 Jsonb(scope["comparison_spec"]) if scope.get("comparison_spec") is not None else None,
                 tx.org, report["report_id"]),
            )
        job_id = tx.one(
            "SELECT farm.queue_quality_report(%s,%s) AS job_id", (report["report_id"], "用户明确生成报告")
        )["job_id"]
        tx.execute(
            """UPDATE farm.quality_report_jobs SET created_by=%s,automatic=false,admin_user_id=%s WHERE
organization_id=%s AND job_id=%s AND status='PENDING'""",
            (tx.actor, (actor or {}).get("admin_user_id"), tx.org, job_id),
        )
        return {"report_id": report["report_id"], "job_id": job_id, "status": "PENDING"}

    return tx.command("quality-reports", body, apply)


def report_row(tx, report_id):
    row = tx.one(
        "SELECT * FROM farm.quality_reports WHERE organization_id=%s AND report_id=%s", (tx.org, report_id)
    )
    if not row:
        fail()
    unit_scope(tx, row["unit_ids"], read=True)
    return row


def public_report(tx, row):
    result = {
        key: row.get(key)
        for key in (
            "report_id",
            "report_type",
            "title",
            "unit_id",
            "batch_id",
            "unit_ids",
            "date_from",
            "date_to",
            "time_zone",
            "latest_version",
            "pending_update",
            "created_at",
            "updated_at",
        )
    }
    job = tx.one(
        """SELECT job_id,status,error,lease_until,target_generation,attempts
FROM farm.quality_report_jobs WHERE organization_id=%s AND
report_id=%s ORDER BY created_at DESC,job_id DESC LIMIT 1""",
        (tx.org, row["report_id"]),
    )
    job_status = public_job_status(job, row) if job else None
    result.update(
        current_job_id=job["job_id"] if job else None,
        last_job_id=job["job_id"] if job else None,
        update_state=job_status
        if row["pending_update"] and job and job["status"] in {"PENDING", "RUNNING", "FAILED"}
        else "PENDING"
        if row["pending_update"]
        else "CURRENT",
        update_error=public_job_error(job, row)
        if job and (job["status"] == "FAILED" or job_status == "FAILED") else "",
    )
    if row["report_type"] == "BATCH":
        batch = tx.one("SELECT status FROM iot.production_batches WHERE batch_id=%s", (row["batch_id"],))
        result["batch_status"] = batch["status"] if batch else None
        result["awaiting_batch_completion"] = bool(batch and batch["status"] == "ACTIVE")
    if row.get("comparison_spec") is not None:
        result["comparison"] = deepcopy(row["comparison_spec"])
    return result


def validate_filters(params):
    try:
        if params.get("report_type") and params["report_type"] not in {"POND_PERIOD", "BATCH"}:
            raise ValueError()
        if params.get("category") and params["category"] not in LAB_CATEGORIES:
            raise ValueError()
        if params.get("scope_level") and params["scope_level"] not in LAB_SCOPES:
            raise ValueError()
        for key in ("unit_id", "batch_id", "station_id"):
            if params.get(key):
                UUID(str(params[key]))
        for key in ("date_from", "date_to"):
            if params.get(key):
                date.fromisoformat(str(params[key]))
        if params.get("date_from") and params.get("date_to") and params["date_from"] > params["date_to"]:
            raise ValueError()
    except (ValueError, TypeError):
        fail("VALIDATION_FAILED", "筛选类型、对象编号或日期范围无效", 422)


def list_reports(tx, params):
    validate_filters(params)
    require_any(tx, {READ})
    scope, args = read_scope_sql(tx, "u")
    conditions, values = (
        [
            "r.organization_id=%s",
            f"""NOT EXISTS(SELECT 1 FROM unnest(r.unit_ids) x(unit_id)
            LEFT JOIN farm.production_units u ON u.unit_id=x.unit_id
            WHERE NOT coalesce(({scope}),false))""",
        ],
        [tx.org, *args],
    )
    for key in ("report_type", "batch_id", "unit_id"):
        if params.get(key):
            conditions.append(f"r.{key}=%s")
            values.append(params[key])
    if params.get("date_from"):
        conditions.append("r.date_to>=%s")
        values.append(params["date_from"])
    if params.get("date_to"):
        conditions.append("r.date_from<=%s")
        values.append(params["date_to"])
    extra, chosen = narrow(("r.title ILIKE %s", *like(params.get("q"))))
    rows = tx.listing(
        "SELECT r.* FROM farm.quality_reports r WHERE "
        + " AND ".join(conditions)
        + extra
        + " ORDER BY r.created_at DESC,r.report_id",
        (*values, *chosen),
        id_key="report_id",
        default="-created_at",
        sorts={"created_at": "created_at", "date_to": "date_to", "title": "title"},
    )
    response = items(rows)
    response["items"] = [public_report(tx, row) for row in rows]
    return response


def public_version(tx, row):
    unit_scope(tx, row["unit_ids"], read=True)
    value = deepcopy(row["payload"])
    for evidence in value.get("evidence", []):
        kind, identity = evidence["kind"], evidence["source_id"]
        path = {
            "PRODUCTION": "/records/",
            "INVENTORY": "/records/",
            "PHOTO": "/photos/",
            "LAB": "/lab-documents/",
        }.get(kind)
        allowed = {
            "PRODUCTION": "production.read",
            "INVENTORY": "inventory.read",
            "PHOTO": "photos.read",
            "LAB": LAB_READ,
        }.get(kind)
        can_open = bool(path and (kind == "LAB" or allowed in tx.permissions()))
        if can_open:
            try:
                if kind in {"PRODUCTION", "INVENTORY"}:
                    tx.record_revision(identity, UUID(str(evidence.get("revision_id"))))
                elif kind == "PHOTO":
                    tx.photo(identity)
                else:
                    lab_detail(tx, identity, evidence.get("source_version"))
            except (FarmError, ValueError):
                can_open = False
        suffix = path + str(identity) if can_open else None
        if suffix and kind in {"PRODUCTION", "INVENTORY"}:
            suffix += "?revision_id=" + str(evidence["revision_id"])
        if suffix and kind == "LAB" and evidence.get("source_version"):
            suffix += "/versions/" + str(evidence["source_version"])
        evidence.update(can_open=can_open, path=suffix)
    return value


def detail(tx, report_id, version=None):
    require_any(tx, {READ})
    report = report_row(tx, report_id)
    selected = version or report["latest_version"]
    row = (
        tx.one(
            """SELECT * FROM farm.quality_report_versions WHERE organization_id=%s AND report_id=%s AND
version=%s""",
            (tx.org, report_id, selected),
        )
        if selected
        else None
    )
    if selected and not row:
        fail()
    return {
        "report": public_report(tx, report),
        "version": public_version(tx, row) if row else None,
        "permissions": permissions(tx, report["unit_ids"]),
    }


def versions(tx, report_id):
    require_any(tx, {READ})
    report_row(tx, report_id)
    rows = tx.page(
        """SELECT * FROM farm.quality_report_versions WHERE organization_id=%s AND report_id=%s ORDER BY
version DESC""",
        (tx.org, report_id),
        id_key="version",
    )
    result = items(rows)
    result["items"] = [
        {
            key: value
            for key, value in public_version(tx, row).items()
            if key not in {"summary", "narrative", "evidence"}
        }
        for row in rows
    ]
    return result


def public_job_status(row, report):
    from .quality_report_worker import MAX_ATTEMPTS

    if row["status"] in {"PENDING", "RUNNING", "FAILED"} and (
        row["target_generation"] != report["expected_generation"]
    ):
        return "FAILED"
    # 只有claim仍会领取的当前代际失败才处于退避，旧租约不能证明仍会重试。
    return "PENDING" if (
        row["status"] == "FAILED" and row.get("lease_until") is not None
        and row["attempts"] < MAX_ATTEMPTS
    ) else row["status"]


def public_job_error(row, report):
    if row["status"] in {"PENDING", "RUNNING", "FAILED"} and (
        row["target_generation"] != report["expected_generation"]
    ):
        return "已有较新资料，本任务已被新任务接替，请查看最新报告"
    return row["error"]


def job(tx, job_id):
    require_any(tx, {READ, GENERATE})
    row = tx.one(
        "SELECT * FROM farm.quality_report_jobs WHERE organization_id=%s AND job_id=%s", (tx.org, job_id)
    )
    if not row:
        fail()
    report = report_row(tx, row["report_id"])
    return {
        "job_id": row["job_id"],
        "report_id": row["report_id"],
        "status": public_job_status(row, report),
        "version": row["result_version"],
        "error": public_job_error(row, report),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def lab_document(tx, document_id):
    from .lab_documents import authorize_document_read

    return authorize_document_read(tx, document_id)


def lab_version(tx, row):
    result = deepcopy(row["payload"])
    asset = tx.one(
        """SELECT asset_id,content_type,byte_size,sha256 FROM farm.media_assets WHERE organization_id=%s
AND asset_id=%s""",
        (tx.org, row["asset_id"]),
    )
    result.update(
        document_id=row["document_id"],
        version=row["version"],
        created_at=row["created_at"],
        created_by=row["created_by"],
        institution_verified=False,
        asset={**asset, "filename": result.get("filename")},
    )
    return result


def save_lab(tx, body, document_id=None):
    tx.require(LAB_EDIT)
    before = lab_document(tx, document_id) if document_id else None
    if before:
        unit_scope(tx, before["unit_ids"])
    same_subject = (
        before
        and str(before.get("unit_id") or "") == str(body.unit_id or "")
        and str(before.get("batch_id") or "") == str(body.batch_id or "")
    )
    ids = (
        before["unit_ids"]
        if same_subject
        else [body.unit_id]
        if body.unit_id
        else batch_units(tx, body.batch_id)[1]
    )
    unit_scope(tx, ids)
    asset = tx.one(
        """SELECT * FROM farm.media_assets WHERE organization_id=%s AND asset_id=%s AND
upload_state='VERIFIED' AND upload_purpose='LAB_REPORT'""",
        (tx.org, body.asset_id),
    )
    if not asset:
        fail("DEPENDENCY_NOT_READY", "检测原件尚未完成上传校验", 409)
    authorize_asset(tx, asset)

    def apply():
        current = lab_document(tx, document_id) if document_id else None
        if current and current.get("model_version", 1) == 2:
            fail("VERSION_CONFLICT", "资料已采用多样本管理，请读取最新资料后更正", 409)
        if (current["current_version"] if current else 0) != body.expected_version:
            fail("VERSION_CONFLICT", "机构资料已有新版本，请保留输入后核对", 409)
        if body.status == "ACTIVE" and body.unit_id:
            # 旧单样本入口同样可能关联地块：规则与多样本资料一致
            from .lab_documents import guard_field_sample_dates

            guard_field_sample_dates(tx, [{
                "unit_id": str(body.unit_id),
                "sample": body.sample.model_dump(mode="json"),
                "results": [row.model_dump(mode="json") for row in body.results],
            }])
        identity = document_id or uuid4()
        version = body.expected_version + 1
        payload = body.model_dump(mode="json", exclude={"client_command_id", "expected_version"}) | {
            "unit_ids": list(map(str, ids))
        }
        if before:
            changed = tx.one(
                """UPDATE farm.lab_documents SET
unit_id=%s,batch_id=%s,unit_ids=%s,title=%s,current_version=%s,status=%s,updated_at=clock_timestamp()
WHERE organization_id=%s AND document_id=%s AND current_version=%s RETURNING document_id""",
                (
                    body.unit_id,
                    body.batch_id,
                    ids,
                    body.title,
                    version,
                    body.status,
                    tx.org,
                    identity,
                    body.expected_version,
                ),
            )
            if not changed:
                fail("VERSION_CONFLICT", "机构资料版本已有变化", 409)
        else:
            tx.insert(
                "lab_documents",
                {
                    "organization_id": tx.org,
                    "document_id": identity,
                    "unit_id": body.unit_id,
                    "batch_id": body.batch_id,
                    "unit_ids": ids,
                    "title": body.title,
                    "current_version": version,
                    "status": body.status,
                    "created_by": tx.actor,
                },
            )
        tx.insert(
            "lab_document_versions",
            {
                "organization_id": tx.org,
                "document_id": identity,
                "version": version,
                "asset_id": body.asset_id,
                "payload": Jsonb(payload),
                "created_by": tx.actor,
            },
        )
        return {
            "document_id": identity,
            "version": version,
            "current_version": version,
            "review_status": "NONE",
        }

    return tx.command(
        "lab-documents" if not document_id else "lab-document-version:" + str(document_id), body, apply
    )


def _can_scope(tx, ids, *, read=False):
    try:
        unit_scope(tx, ids, read=read)
        return True
    except FarmError:
        return False


def _can_station(tx, station_id):
    try:
        tx.resource("station", station_id)
        return True
    except FarmError as error:
        if error.status in {403, 404}:
            return False
        raise


# 有效期只有资质证照填；按北京时间的今天算
_TODAY = "(now() AT TIME ZONE 'Asia/Shanghai')::date"
LAB_EXPIRY = {
    "expired": f"d.valid_until<{_TODAY}",
    "soon": f"d.valid_until>={_TODAY} AND d.valid_until<={_TODAY}+30",
}


def list_lab(tx, params):
    validate_filters(params)
    require_any(tx, {LAB_READ, LAB_EDIT})
    scope, args = lab_visibility_sql(tx, "d")
    where = ["d.organization_id=%s", scope]
    values = [tx.org, *args]
    for key in ("category", "scope_level"):
        if params.get(key):
            where.append(f"d.{key}=%s")
            values.append(params[key])
    if params.get("station_id"):
        # 该基地的基地级 + 公司级 + 基地内塘的塘级（按塘当前所属基地）。
        where.append("""(d.scope_level='COMPANY' OR (d.scope_level='STATION' AND %s::uuid=ANY(d.station_ids))
            OR (d.scope_level='UNIT' AND EXISTS(SELECT 1 FROM farm.production_units fs_u
            WHERE fs_u.organization_id=d.organization_id AND fs_u.station_id=%s::uuid
            AND fs_u.unit_id=ANY(d.unit_ids))))""")
        values.extend([params["station_id"], params["station_id"]])
    if params.get("unit_id"):
        # 公司级 + 塘当前基地的基地级 + 本塘级；塘级仍按当前聚合范围（含批次样本保存时的塘覆盖）。
        where.append(pond_documents_sql("d", payload_check=False))
        values.append(params["unit_id"])
    if params.get("batch_id"):
        where.append("""((d.model_version=1 AND d.batch_id=%s) OR
            EXISTS(SELECT 1 FROM farm.lab_document_samples s WHERE
            s.organization_id=d.organization_id AND s.document_id=d.document_id
            AND s.active AND s.batch_id=%s))""")
        values.extend([params["batch_id"], params["batch_id"]])
    expiry = params.get("expiry")
    if expiry and expiry not in LAB_EXPIRY:
        fail("VALIDATION_FAILED", "有效期筛选无效", 422)
    extra, chosen = narrow(("d.title ILIKE %s", *like(params.get("q"))))
    rows = tx.listing(
        "SELECT d.* FROM farm.lab_documents d WHERE "
        + " AND ".join(where)
        + extra
        + (f" AND {LAB_EXPIRY[expiry]}" if expiry else "")
        + " ORDER BY d.created_at DESC,d.document_id",
        (*values, *chosen),
        id_key="document_id",
        default="-created_at",
        sorts={"created_at": "created_at", "valid_until": "valid_until", "title": "title"},
    )
    return {**items(rows), "permissions": permissions(tx)}


def lab_detail(tx, document_id, version=None):
    row = lab_document(tx, document_id)
    chosen = tx.one(
        "SELECT * FROM farm.lab_document_versions WHERE organization_id=%s AND document_id=%s AND version=%s",
        (tx.org, document_id, version or row["current_version"]),
    )
    if not chosen:
        fail()
    if chosen["payload"].get("schema_version") == 2:
        from .lab_documents import read_extraction_job, read_version

        result = read_version(tx, document_id, version)
        task = tx.one(
            "SELECT job_id FROM farm.lab_extraction_jobs WHERE organization_id=%s AND document_id=%s "
            "AND source_generation=%s AND extractor_profile=%s ORDER BY created_at DESC LIMIT 1",
            (tx.org, document_id, result["version"]["source"]["generation"],
             result["version"]["source"]["extractor_profile"]),
        )
        result["extraction_job"] = read_extraction_job(tx, task["job_id"]) if task else None
        return result
    row = dict(row)
    batch_id = chosen["payload"].get("batch_id")
    batch = (
        tx.one("SELECT status FROM iot.production_batches WHERE batch_id=%s", (batch_id,))
        if batch_id
        else None
    )
    row["association_state"] = "CANCELLED_BATCH" if batch and batch["status"] == "CANCELLED" else "DECLARED"
    row["association_note"] = (
        "原关联批次已作废，关联待核对；未自动改挂"
        if row["association_state"] == "CANCELLED_BATCH"
        else "资料由上传者关联，未自动证明样本覆盖范围"
    )
    flags = permissions(tx, row["unit_ids"])
    flags.update(can_read=True, can_read_lab=True)
    historical = chosen["version"] != row["current_version"]
    if historical:
        flags["can_edit_lab"] = False
    from .lab_documents import legacy_sample_id

    return {
        "document": row,
        "version": lab_version(tx, chosen),
        "permissions": flags,
        "is_historical": historical,
        "can_open_original": True,
        "legacy_sample_id": str(legacy_sample_id(document_id)),
    }


def save_standard(tx, body, standard_id=None, *, source_attachment=None):
    tx.require(STANDARD_EDIT)

    def apply():
        from .quality_standard_source import asset_for_binding, attachment_matches

        identity = standard_id or uuid4()
        old = tx.one(
            "SELECT * FROM farm.report_standards WHERE organization_id=%s AND standard_id=%s FOR UPDATE",
            (tx.org, identity),
        )
        if (old["version"] if old else 0) != body.expected_version or (standard_id and not old):
            fail("VERSION_CONFLICT", "标准依据已有新版本，请保留输入后核对", 409)
        old_asset = (old["payload"].get("source_attachment") or {}).get("asset_id") if old else None
        if old and str(old_asset or "") != str(body.asset_id or "") and (
            body.status == "VERIFIED" or any(clause.verified for clause in body.clauses)
        ):
            fail("STANDARD_SOURCE_REVERIFY", "原件已更换，请先保存待核对版本，再逐条核实原文", 422)
        if body.asset_id is not None:
            asset = asset_for_binding(tx, body.asset_id)
            if not attachment_matches(source_attachment, asset):
                fail("STANDARD_SOURCE_NOT_READY", "标准原件未完成页码核验，请重试", 409)
            for index, clause in enumerate(body.clauses, 1):
                if clause.page is not None and clause.page > source_attachment["page_count"]:
                    fail("VALIDATION_FAILED", f"第 {index} 条的原文页码超出 PDF 实际页数", 422)
        payload = body.model_dump(mode="json", exclude={"client_command_id", "expected_version"}) | {
            "standard_id": str(identity),
            "version": body.expected_version + 1,
            "official_verified_automatically": False,
        }
        if body.asset_id is not None:
            payload["source_attachment"] = source_attachment
        row = {
            "organization_id": tx.org,
            "standard_id": identity,
            "version": payload["version"],
            "category": body.category,
            "payload": Jsonb(payload),
        }
        if old:
            tx.execute(
                """UPDATE farm.report_standards
                SET version=%s,category=%s,payload=%s,updated_at=clock_timestamp()
WHERE organization_id=%s AND standard_id=%s""",
                (row["version"], body.category, row["payload"], tx.org, identity),
            )
        else:
            tx.insert("report_standards", row)
        tx.insert(
            "report_standard_versions",
            {
                "organization_id": tx.org,
                "standard_id": identity,
                "version": row["version"],
                "payload": row["payload"],
                "created_by": tx.actor,
                **({"source_asset_id": body.asset_id} if body.asset_id is not None else {}),
            },
        )
        return {"standard_id": identity, "version": row["version"], "review_status": "NONE"}

    return tx.command("report-standard:" + str(standard_id or "create"), body, apply)


def list_standards(tx, params):
    require_any(tx, {STANDARD_READ, STANDARD_EDIT})
    category = params.get("category")
    if category and category not in {"WATER", "PRODUCT", "COMPANY"}:
        fail("VALIDATION_FAILED", "标准分类无效", 422)
    extra, chosen = narrow(
        ("category=%s", category or None),
        ("(payload->>'title' ILIKE %s OR payload->>'number' ILIKE %s)", *like(params.get("q"), 2)),
    )
    rows = tx.listing(
        "SELECT s.*,s.payload->>'number' AS number,s.payload->>'title' AS title FROM farm.report_standards s"
        f" WHERE organization_id=%s{extra} ORDER BY standard_id",
        (tx.org, *chosen),
        id_key="standard_id",
        default="number",
        sorts={"number": "number", "title": "title", "updated_at": "updated_at"},
    )
    result = items(rows)
    result["items"] = [row["payload"] | {"updated_at": row["updated_at"]} for row in rows]
    return {**result, "permissions": permissions(tx)}


def standard_detail(tx, identity):
    require_any(tx, {STANDARD_READ, STANDARD_EDIT})
    row = tx.one(
        "SELECT * FROM farm.report_standards WHERE organization_id=%s AND standard_id=%s", (tx.org, identity)
    )
    if not row:
        fail()
    versions = tx.all(
        """SELECT payload FROM farm.report_standard_versions WHERE organization_id=%s AND standard_id=%s
ORDER BY version DESC""",
        (tx.org, identity),
    )
    return {
        "standard": row["payload"] | {"updated_at": row["updated_at"]},
        "versions": [item["payload"] for item in versions],
        "permissions": permissions(tx),
    }


def authorize_asset(tx, asset, *, purpose="VIEW"):
    if purpose not in {"VIEW", "DOWNLOAD"}:
        fail("VALIDATION_FAILED", "文件访问用途无效", 422)
    if asset["upload_purpose"] == "REPORT_STANDARD_SOURCE":
        from .quality_standard_source import attachment_matches

        require_any(tx, {STANDARD_READ, STANDARD_EDIT})
        version = tx.one(
            """SELECT payload->'source_attachment' AS attachment FROM farm.report_standard_versions
WHERE organization_id=%s AND source_asset_id=%s ORDER BY created_at LIMIT 1""",
            (tx.org, asset["asset_id"]),
        )
        if version and attachment_matches(version["attachment"], asset):
            return asset
        fail()
    if asset["upload_purpose"] == "QUALITY_REPORT":
        if purpose == "DOWNLOAD":
            tx.require(DOWNLOAD)
        for row in tx.all(
            "SELECT unit_ids FROM farm.quality_report_versions WHERE organization_id=%s AND asset_id=%s",
            (tx.org, asset["asset_id"]),
        ):
            if _can_scope(tx, row["unit_ids"], read=True):
                return asset
        fail()
    tx.membership()
    rows = tx.all(
        """SELECT d.document_id,d.unit_ids,d.scope_level FROM farm.lab_document_versions v
JOIN farm.lab_documents d USING(organization_id,document_id) WHERE v.organization_id=%s AND v.asset_id=%s""",
        (tx.org, asset["asset_id"]),
    )
    # 更正归属后按当前正确基地访问；旧误归属不留下永久权限。公司 / 基地级按资料三层可见性。
    for row in rows:
        if (row.get("scope_level") or "UNIT") == "UNIT":
            if any(_can_scope(tx, [unit], read=True) for unit in row["unit_ids"]):
                return asset
        elif lab_document_visible(tx, row["document_id"]):
            return asset
    if not rows and str(asset["uploaded_by"]) == str(tx.actor) and LAB_EDIT in tx.permissions():
        return asset
    fail()


def authorize_receipt(tx, route, response):
    if route == "quality-reports":
        tx.require(GENERATE)
        row = report_row(tx, response["report_id"])
        unit_scope(tx, row["unit_ids"])
    elif route.startswith("lab-document"):
        if response.get("schema_version") == 2:
            from .lab_documents import authorize_receipt as authorize_lab_receipt

            return authorize_lab_receipt(tx, response)
        tx.require(LAB_EDIT)
        result = lab_detail(tx, response["document_id"], response["version"])
        unit_scope(tx, result["document"]["unit_ids"])
    elif route.startswith("report-standard:"):
        tx.require(STANDARD_EDIT)
        if not tx.one(
            "SELECT standard_id FROM farm.report_standards WHERE organization_id=%s AND standard_id=%s",
            (tx.org, response["standard_id"]),
        ):
            fail()
