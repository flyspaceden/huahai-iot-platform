"""设备的原始事实一次取齐：每台盒子、每只探头现在装在哪、设置到哪一版、最近什么时候有动静。

只给事实，不算状态、不拼文字；设备页、盒子页、基地页都从 load() 取，查询次数与设备台数无关。
时段、归属的判断沿用 collection_timeline 和 collection_service，不另立口径。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from . import collection_service as collection
from . import collection_timeline as timeline
from . import pond_map_service as identity
from .effective_permissions import is_company_wide
from .repository import fail

COMPANY_VIEW = "collection.read"
POND_VIEW = "iot.telemetry.read"  # 能看这口塘数据的人，就能看塘里的设备
DEFAULT_INTERVAL = 30  # 与 sensor_configuration 的默认采集间隔一致


def company_wide(tx) -> bool:
    """给不给内部资料（技术资料、人名、维修方的记录）。True = 设备负责人；False = 按塘范围的成员；
    两者都不是 → 403。保险查看替身不能走养殖公司的设备接口 → 404。

    设备负责人：有 collection.read，并且授权范围是全公司，或至少有一个有效的整基地。只有塘或分组范围的人，
    个人调整多给了设备动作也会连带得到 collection.read，不算。
    看成员的授权范围，不看网页登录带来的基地清单：全公司的人那份清单是全部基地，不是空。
    看得到哪些设备、有没有按钮不看这个，见 sees_range。"""
    if tx.membership().get("role_code") == "INSURER_VIEWER":
        fail()
    if not sees_range(tx):
        tx.require(POND_VIEW)
        return False
    return is_company_wide(tx) or bool(tx.one(
        "SELECT 1 AS found FROM farm.member_scopes s WHERE s.organization_id=%s AND s.membership_id=%s"
        " AND s.station_id IS NOT NULL AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())"
        " LIMIT 1", (tx.org, tx.membership()["membership_id"]),
    ))


def sees_range(tx) -> bool:
    """True = 看得到授权范围内的全部设备，包括范围内基地里没装的；False = 只看得到装在自己塘里的。"""
    return COMPANY_VIEW in tx.permissions()


@dataclass
class Session:
    """最近一次接入会话。step：取消、过期的给取消前做到的那步，查不到为 None；其他就是当前阶段。"""

    session_id: UUID
    phase: str
    step: str | None
    mine: bool
    actor_name: str | None  # 只给设备负责人
    created_at: datetime
    expires_at: datetime
    error_code: str | None


@dataclass
class Box:
    gateway_id: UUID
    name: str
    version: int
    serial_no: str | None  # 只给设备负责人
    auth_status: str
    source_type: str | None
    home_station_id: str  # 技术登记所在的基地，不在塘里时用
    # 现在装在哪：实际部署时段，或只登记了目标塘的初始归属；没装为 None
    deployment: dict | None
    unit: dict | None  # unit_id, station_id, code, name, status, unit_type
    station: dict | None  # station_id, code, name, status：装着时是塘所在的基地，否则是 home_station_id
    retirement: dict | None  # disposition, label, occurred_at, change_id；装着或从没拆过为 None
    # 设置：config 是盒子已确认的那一版，从没确认过时是目标版（版本号见 config_revision）
    config: dict | None
    config_revision: int | None
    desired_revision: int  # 0 = 还没有设置
    desired_created_at: datetime | None  # 目标版本什么时候存的
    reported_revision: int | None
    reported_hash: str | None
    sync_status: str
    # 联系时间三项，各自原样；取最新用 last_contact_at
    last_observed_at: datetime | None
    last_seen_at: datetime | None
    last_hello_at: datetime | None
    session: Session | None
    ever_ready: bool  # 有没有任何一次接入装成过
    # 这两项按盒子上现在的全部安装算：待核对的探头按塘成员看不到，不会出现在 Facts.probes 里
    has_probe: bool
    needs_review: bool
    expected: list[dict] | None  # 换塘时原样带回；只给有 collection.read 的
    # 接入凭据：OK、EXPIRING（剩不到 30 天）、EXPIRED、REVOKED（人撤销的）、NONE
    credential_state: str = "NONE"
    credential_expires_at: datetime | None = None  # 只给设备负责人；已撤销、没有凭据的也没有

    @property
    def last_contact_at(self) -> datetime | None:
        times = (self.last_observed_at, self.last_seen_at, self.last_hello_at)
        return max((at for at in times if at is not None), default=None)


@dataclass
class Probe:
    device_id: UUID  # 实物编号
    asset_id: str | None  # 设置里的技术编号；没装为 None
    name: str | None  # 登记的原始名称，可能就是技术编号，给人看要先过 sensor_display_name
    gateway_id: UUID  # 现在接的盒子；没装时是当初登记它的盒子
    installation: dict | None  # 现在的安装时段，或登记计划；resolution_state=UNPROVEN 表示待核对
    deployment: dict | None  # 所在盒子的位置；待核对时为 None
    unit: dict | None
    needs_review: bool
    # 盒子设置（Box.config）里这只探头的原文：template、channels、enabled、interval_seconds…；没有它为 None
    device: dict | None
    # 这只探头在现在这个位置上、每个通道最近一条读数（不看质量、不看通道现在停没停用）
    readings: list[dict] = field(default_factory=list)
    # 小程序旧字段 data_status 用的口径：只算 installed_at 以后的；新状态用 last_reading_at
    last_data_at: datetime | None = None
    expected: list[dict] | None = None  # 只给有 collection.read 的
    registered_at: datetime | None = None  # 第一次登记的时间；现在接的不是当初那台盒子时为 None

    @property
    def installed(self) -> bool:
        return bool(self.installation and self.deployment)

    @property
    def installed_at(self) -> datetime | None:
        return when((self.installation or {}).get("valid_from"))

    @property
    def attached_at(self) -> datetime | None:
        """什么时候接到这台盒子上的。按塘登记的探头每存一版设置就重记一次登记时间，
        installed_at 会跟着变，所以看第一次登记的；补登记的老探头反过来，计划的时间更早。取较早的。"""
        if self.registered_at and (self.installation or {}).get("assignment_basis") == "REGISTERED_PLAN":
            return min(at for at in (self.registered_at, self.installed_at) if at is not None)
        return self.installed_at

    @property
    def last_reading_at(self) -> datetime | None:
        return max((row["observed_at"] for row in self.readings), default=None)

    @property
    def deployed_at(self) -> datetime | None:
        return when((self.deployment or {}).get("valid_from"))

    @property
    def interval_seconds(self) -> int | None:
        return None if self.device is None else self.device.get("interval_seconds", DEFAULT_INTERVAL)

    @property
    def disabled(self) -> bool:
        """探头级关了，或通道全关，都算已停用。"""
        if self.device is None:
            return False
        channels = self.device.get("channels") or []
        return self.device.get("enabled") is False or (
            bool(channels) and not any(channel.get("enabled", True) for channel in channels)
        )


@dataclass
class Facts:
    company_wide: bool
    boxes: dict[UUID, Box]
    probes: dict[UUID, Probe]

    def cancelled(self, gateway_id) -> bool:
        box = self.boxes.get(UUID(str(gateway_id)))
        return box is not None and never_arrived(
            box.session.phase if box.session else None,
            box.last_hello_at, box.last_seen_at, box.last_observed_at,
        )


def never_arrived(phase, *contacts) -> bool:
    """最近一次接入已取消，并且平台从没收到过它的联系和读数：等于没装过。"""
    return phase == "CANCELLED" and not any(contacts)


def when(value) -> datetime | None:
    """时间归一为 UTC 的 datetime；空值或解析不了为 None。"""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    return value.astimezone(UTC)


def _same_id(value) -> str:
    """实物编号归一：按 UUID 比较（大小写、花括号、连字符写法都算同一个）；不是 UUID 的按小写原文。"""
    text = str(value).strip()
    try:
        return str(UUID(text))
    except ValueError:
        return text.lower()


def _positions(tx, kind, pairs) -> list[dict | None]:
    """[(设备编号, 时刻)] → 各自当时的位置，与 collection_repository.current 同一口径：
    先看登记的时段，没有再看初始归属。最多两条查询。"""
    table, key = (
        ("gateway_deployment_periods", "gateway_id")
        if kind == "GATEWAY"
        else ("sensor_installation_periods", "physical_asset_id")
    )
    if not pairs:
        return []
    periods = {}
    for row in tx.all(
        f"SELECT p.* FROM farm.{table} p JOIN farm.collection_resources r"
        f" ON r.organization_id=p.organization_id AND r.kind=%s AND r.id=p.{key}"
        " AND r.timeline_version=p.version"
        f" WHERE p.organization_id=%s AND p.{key}=ANY(%s::uuid[]) ORDER BY p.valid_from",
        (kind, tx.org, sorted({str(identifier) for identifier, _ in pairs})),
    ):
        periods.setdefault(str(row[key]), []).append(row)
    found = [timeline.at(periods.get(str(identifier), []), at) for identifier, at in pairs]
    missing = [index for index, row in enumerate(found) if row is None]
    if missing:
        rows = tx.all(
            "SELECT x.position,farm.collection_initial_binding(%s,x.id,x.at) AS value"
            " FROM unnest(%s::int[],%s::uuid[],%s::timestamptz[]) AS x(position,id,at)",
            (kind, missing, [str(pairs[i][0]) for i in missing], [pairs[i][1] for i in missing]),
        )
        for row in rows:
            if row["value"]:
                found[row["position"]] = timeline.at([row["value"]], pairs[row["position"]][1])
    return found


def sensor_gateways(tx, sensor_ids) -> dict[str, str | None]:
    """{实物探头编号: 现在接在哪台盒子上 | None}。不按操作人的范围过滤。"""
    now = datetime.now(UTC)
    ids = [str(value) for value in sensor_ids]
    found = _positions(tx, "SENSOR", [(value, now) for value in ids])
    return {key: str(row["gateway_id"]) if row else None for key, row in zip(ids, found, strict=True)}


def never_taken_off(tx, kind, pairs) -> set[str]:
    """[(设备编号, 时刻)] → 当时就装着，之后也没取下、拆回、报废过的。换塘、换盒不算取下。"""
    if not pairs:
        return set()
    ids, times = [str(identifier) for identifier, _ in pairs], [at for _, at in pairs]
    change, key = ("RETIRE", "gateway_id") if kind == "GATEWAY" else ("REMOVE", "physical_asset_id")
    taken = {
        row["id"] for row in tx.all(
            "SELECT DISTINCT x.id::text AS id FROM unnest(%s::uuid[],%s::timestamptz[]) AS x(id,at)"
            " JOIN farm.collection_changes c ON c.organization_id=%s AND c.change_kind=%s"
            f" AND c.payload->>'{key}'=x.id::text AND c.occurred_at>=x.at AND c.operation<>'VOID'"
            " AND NOT EXISTS(SELECT 1 FROM farm.collection_changes n WHERE n.supersedes_change_id=c.change_id)",
            (ids, times, tx.org, change),
        )
    }
    placed = _positions(tx, kind, pairs)
    return {key for key, row in zip(ids, placed, strict=True) if row and key not in taken}


def deployments(tx, gateway_ids) -> dict[str, dict | None]:
    """{盒子编号: 现在的位置 | None}。只看归属，不按操作人的范围过滤；盒子须属于本公司。"""
    now = datetime.now(UTC)
    ids = [str(value) for value in gateway_ids]
    return dict(zip(ids, _positions(tx, "GATEWAY", [(value, now) for value in ids]), strict=True))


def _places(tx):
    """(可见的塘, 本公司的基地)，按编号取。基地都读出来，visible 表示在不在本人范围内。"""
    scope, params = tx.scope_sql("unit", "r")
    units = tx.all(
        "SELECT r.unit_id,r.station_id,r.code,r.name,r.status,r.unit_type FROM farm.production_units r"
        f" WHERE r.organization_id=%s AND ({scope})",
        (tx.org, *params),
    )
    scope, params = tx.scope_sql("station", "r")
    stations = tx.all(
        f"SELECT r.station_id,r.station_code AS code,r.name,r.status,({scope}) AS visible FROM iot.stations r"
        " WHERE r.organization_id=%s",
        (*params, tx.org),
    )
    return {str(row["unit_id"]): row for row in units}, {str(row["station_id"]): row for row in stations}


def _readings(tx, gateway_ids):
    """{(盒子, 技术编号): [读数行]}"""
    result = {}
    if gateway_ids:
        for row in tx.all("SELECT * FROM farm.device_probe_readings(%s::uuid[])", (sorted(gateway_ids),)):
            result.setdefault((str(row["gateway_id"]), str(row["technical_asset_id"])), []).append(row)
    return result


def _own_readings(probe, readings):
    """这只探头自己的读数：必须来自它现在接的盒子 + 现在的技术编号；读数里带了实物编号时还要是这只探头；
    并且不早于这次安装与盒子这次部署（换塘）的开始时间——换探头、拆下再装回、盒子换塘之前的都不算。
    没有就是没有，不拿盒子的心跳或别的探头的数据顶替。"""
    if not probe.installation or not probe.asset_id:
        return []
    since = max((at for at in (probe.attached_at, probe.deployed_at) if at is not None), default=None)
    latest = {}
    for row in readings.get((str(probe.gateway_id), probe.asset_id), []):
        owner, at = row["physical_asset_id"], when(row["observed_at"])
        if at is None or (since is not None and at < since):
            continue
        if owner and _same_id(owner) != str(probe.device_id):
            continue
        kept = latest.get(row["channel_id"])
        if kept is None or at > kept["observed_at"]:
            latest[row["channel_id"]] = {
                **{key: row[key] for key in (
                    "channel_id", "metric_code", "unit", "value_text", "quality", "calibration_state",
                    "source_type", "config_revision",
                )},
                "observed_at": at,
            }
    return [latest[channel] for channel in sorted(latest)]


def load(tx, gateway_ids: list[UUID] | None = None) -> Facts:
    """本人看得到的盒子和探头。给了 gateway_ids 就只取这些盒子，以及现在接在它们上面
    （没装的：当初登记在它们上面）的探头。已取下的探头不返回。

    有 collection.read 的看授权范围内的全部设备；其他人只看装在自己可见塘里的。都没有权限 → 403。"""
    wide, whole_range = company_wide(tx), sees_range(tx)
    identity.member(tx)
    now = datetime.now(UTC)
    wanted = None if gateway_ids is None else {str(UUID(str(value))) for value in gateway_ids}
    # 只要几台时不走 collection_gateway_catalog()：它会把全公司每台盒子的设置都读出来
    catalog = _catalog(tx, wanted)
    units, stations = _places(tx)
    placed = deployments(tx, catalog)

    def in_scope(gateway_id, deployment):
        if deployment:
            return str(deployment["unit_id"]) in units
        station = stations.get(str(catalog[gateway_id]["station_id"]))
        return bool(station and station["visible"])

    visible = [
        key for key in catalog if in_scope(key, placed[key]) and (whole_range or placed[key])
    ]

    sensors = tx.all(
        "SELECT a.*,EXISTS(SELECT 1 FROM farm.collection_changes c WHERE c.organization_id=a.organization_id"
        " AND c.change_kind='REMOVE' AND c.resources @> jsonb_build_array(jsonb_build_object("
        "'kind','SENSOR','id',a.physical_asset_id::text))) AS removed"
        " FROM farm.physical_sensor_assets a WHERE a.organization_id=%s"
        " AND (%s::uuid[] IS NULL OR a.origin_gateway_id=ANY(%s::uuid[])"
        "  OR EXISTS(SELECT 1 FROM farm.sensor_installation_periods p WHERE p.organization_id=a.organization_id"
        "   AND p.physical_asset_id=a.physical_asset_id AND p.gateway_id=ANY(%s::uuid[])))"
        " ORDER BY a.physical_asset_id",
        (tx.org, *(None if wanted is None else sorted(wanted),) * 3),
    )
    installed = _positions(tx, "SENSOR", [(row["physical_asset_id"], now) for row in sensors])
    with_probe, unproven_on = set(), set()
    attached, unproven = [], {}
    for sensor, installation in zip(sensors, installed, strict=True):
        if sensor["removed"] and not installation:
            continue  # 已取下的不再列出；装回去后照常
        gateway = str((installation or {}).get("gateway_id") or sensor["origin_gateway_id"])
        review = (installation or {}).get("resolution_state") == "UNPROVEN"
        if installation:
            with_probe.add(gateway)
        if review:
            unproven_on.add(gateway)
        if gateway in visible and (whole_range or not review):
            attached.append((sensor, installation, gateway, review))
            if review:
                unproven[str(sensor["physical_asset_id"])] = [
                    str(value) for value in installation["related_change_ids"]
                ]
    hidden = _out_of_scope(tx, unproven, catalog, in_scope)
    attached = [item for item in attached if str(item[0]["physical_asset_id"]) not in hidden]

    versions = {
        (row["kind"], str(row["id"])): row["version"]
        for row in tx.all(
            "SELECT kind,id,version FROM farm.collection_resources WHERE organization_id=%s", (tx.org,)
        )
    }

    def expected(*resources):
        if not whole_range:  # 有设备动作的人都要它，不然有按钮也提交不了
            return None
        return [
            {"kind": kind, "id": identifier, "version": versions.get((kind, identifier), 0)}
            for kind, identifier in sorted(resources)
        ]

    retirements = _retirements(tx, [key for key in visible if not placed[key]])
    last = {
        str(row["gateway_id"]): row
        for row in (tx.all("SELECT * FROM farm.device_last_data(%s::uuid[])", (visible,)) if visible else [])
    }
    extra = {
        str(row["gateway_id"]): row
        for row in (tx.all("SELECT * FROM farm.device_box_facts(%s::uuid[])", (visible,)) if visible else [])
    }
    credentials = {
        str(row["gateway_id"]): row
        for row in (tx.all("SELECT * FROM farm.gateway_credential_expiry() WHERE gateway_id=ANY(%s::uuid[])",
                           (visible,)) if visible else [])
    }
    boxes = {}
    for key in visible:
        proof, deployment, more = catalog[key], placed[key], extra[key]
        unit = units[str(deployment["unit_id"])] if deployment else None
        boxes[UUID(key)] = Box(
            gateway_id=UUID(key),
            name=proof["name"],
            version=more["gateway_version"],
            serial_no=more["serial_no"] if wide else None,
            auth_status=proof["auth_status"],
            source_type=proof["source_type"],
            home_station_id=str(proof["station_id"]),
            deployment=deployment,
            unit=unit,
            station=_station(stations, unit["station_id"] if unit else proof["station_id"]),
            retirement=retirements.get(key),
            config=proof["config"],
            config_revision=proof["config_revision"],
            desired_revision=proof["desired_revision"],
            desired_created_at=more["desired_created_at"],
            reported_revision=proof["reported_revision"],
            reported_hash=proof["reported_hash"],
            sync_status=proof["sync_status"],
            last_observed_at=last[key]["last_observed_at"],
            last_seen_at=last[key]["last_seen_at"],
            last_hello_at=more["last_hello_at"],
            session=Session(
                session_id=more["session_id"],
                phase=more["session_phase"],
                step=more["session_step"],
                mine=more["session_mine"],
                actor_name=more["session_actor_name"] if wide else None,
                created_at=more["session_created_at"],
                expires_at=more["session_expires_at"],
                error_code=more["session_error"],
            ) if more["session_id"] else None,
            ever_ready=more["ever_ready"],
            has_probe=key in with_probe,
            needs_review=key in unproven_on,
            expected=expected(("GATEWAY", key)),
            credential_state=credentials.get(key, {}).get("credential_state", "NONE"),
            credential_expires_at=credentials.get(key, {}).get("credential_expires_at") if wide else None,
        )

    readings = _readings(tx, {gateway for _, installation, gateway, _ in attached if installation})
    devices = {
        key: {device["asset_id"]: device for device in (catalog[key]["config"] or {}).get("devices", [])}
        for key in visible
    }
    probes = {}
    for sensor, installation, gateway, review in attached:
        deployment = None if review else placed[gateway]
        technical = (installation or {}).get("technical_asset_id")
        probe = Probe(
            device_id=sensor["physical_asset_id"],
            asset_id=technical,
            name=sensor["name"],
            gateway_id=UUID(gateway),
            installation=installation,
            deployment=deployment,
            unit=units[str(deployment["unit_id"])] if deployment else None,
            needs_review=review,
            device=devices[gateway].get(technical),
            registered_at=when(sensor["registered_at"]) if gateway == str(sensor["origin_gateway_id"]) else None,
            expected=expected(("SENSOR", str(sensor["physical_asset_id"])), ("GATEWAY", gateway)),
        )
        probe.readings = _own_readings(probe, readings)
        probe.last_data_at = max((
            row["observed_at"] for row in probe.readings
            if probe.installed_at is None or row["observed_at"] >= probe.installed_at
        ), default=None)
        probes[probe.device_id] = probe
    return Facts(wide, boxes, probes)


def _catalog(tx, wanted=None) -> dict[str, dict]:
    """{盒子编号: 归档资料}，只有本公司的；wanted 为 None 时是全部。"""
    rows = tx.all(
        "SELECT e.value FROM farm.collection_gateway_catalog() e(value) ORDER BY e.value->>'gateway_id'"
    ) if wanted is None else tx.all(
        "SELECT e.value FROM unnest(%s::uuid[]) x(id)"
        " CROSS JOIN LATERAL farm.collection_gateway_evidence(x.id) e(value) WHERE e.value IS NOT NULL",
        (sorted(wanted),),
    )
    return {row["value"]["gateway_id"]: row["value"] for row in rows}


def _station(stations, station_id):
    row = stations.get(str(station_id))
    return {key: row[key] for key in ("station_id", "code", "name", "status")} if row else None


def _out_of_scope(tx, unproven, catalog, in_scope) -> set[str]:
    """归属待核对的探头，相关登记涉及的每台盒子当时的位置都要在本人范围内（同 repo.sensor_scope）；
    返回不满足的探头。"""
    if not unproven:
        return set()
    changes = {
        str(row["change_id"]): row
        for row in tx.all(
            "SELECT change_id,resources,occurred_at FROM farm.collection_changes"
            " WHERE organization_id=%s AND change_id=ANY(%s::uuid[])",
            (tx.org, sorted({change for related in unproven.values() for change in related})),
        )
    }
    involved = {
        str(value["id"]) for change in changes.values() for value in change["resources"] if value["kind"] == "GATEWAY"
    }
    if involved - catalog.keys():  # 只取了几台时，登记里牵涉的别的盒子还没读
        catalog.update(_catalog(tx, involved - catalog.keys()))
    pairs, hidden = [], set()
    for sensor, related in unproven.items():
        for change in related:
            resources = changes[change]["resources"] if change in changes else []
            gateways = [str(value["id"]) for value in resources if value["kind"] == "GATEWAY"]
            if change not in changes or any(gateway not in catalog for gateway in gateways):
                hidden.add(sensor)
                continue
            pairs += [(sensor, gateway, changes[change]["occurred_at"]) for gateway in gateways]
    found = _positions(tx, "GATEWAY", [(gateway, at) for _, gateway, at in pairs])
    return hidden | {
        sensor for (sensor, gateway, _), deployment in zip(pairs, found, strict=True)
        if not in_scope(gateway, deployment)
    }


def _retirements(tx, gateway_ids) -> dict[str, dict | None]:
    """没装在塘里的盒子：是不是拆回 / 报废的。"""
    if not gateway_ids:
        return {}
    rows = tx.all(
        "SELECT c.change_id,c.record_id,c.revision,c.operation,c.change_kind,c.payload,c.occurred_at"
        " FROM farm.collection_changes c WHERE c.organization_id=%s"
        " AND c.change_kind IN('DEPLOY','RETIRE') AND c.payload->>'gateway_id'=ANY(%s::text[])"
        " AND NOT EXISTS(SELECT 1 FROM farm.collection_changes n WHERE n.supersedes_change_id=c.change_id)",
        (tx.org, gateway_ids),
    )
    by_gateway = {}
    for row in rows:
        by_gateway.setdefault(str(row["payload"]["gateway_id"]), []).append(row)
    return {key: collection.latest_retirement(values, key) for key, values in by_gateway.items()}
