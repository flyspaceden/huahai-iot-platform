"""换盒、取下、改地址以后存盒子设置；内容由服务端按库里的差额拼，数据库再逐字核对一遍。"""

from __future__ import annotations

import hashlib
from uuid import UUID, uuid4

from huahai_iot.sensor_configuration import (
    Bus,
    CapabilityProfile,
    ConfigurationError,
    GatewayConfiguration,
    canonical_spec,
    compile_configuration,
    encoded,
    plan_configuration,
)

from .metadata_repository import MetadataRepositoryError
from .sensor_config_repository import SensorConfigurationRepository, profile_for_buses
from .sensor_initial_repository import SensorInitializationRepository


def _digest(*parts):
    return hashlib.sha256(encoded([str(part) for part in parts])).hexdigest()


class BoxChangeRepository:
    def __init__(self, repository, *, profile=None):
        self.repository = repository
        self.profile = profile or CapabilityProfile(max_buses=1)
        self.archive = SensorConfigurationRepository(repository, self.profile)
        # 上线时核实过的容量，和“加探头”同一套算法
        self.verified = SensorInitializationRepository(repository, profile=self.profile)

    def _call(self, action, name, signature, values, organization_id=None, *, write=False):
        return self.repository._protected_rpc(
            action,
            f"SELECT admin_rpc.{name}({signature})",
            values,
            organization_id=None if organization_id is None else str(organization_id),
            write=write,
        )

    @staticmethod
    def _configuration(node_id, buses, devices):
        # 没动过的探头可能引用已停用的指标，按归档内容读，不因此拦住别的探头
        return GatewayConfiguration.model_validate(
            {
                "node_id": node_id,
                "buses": [bus.model_dump(mode="json") for bus in buses],
                "devices": devices,
            },
            context={"catalog_archive": True},
        )

    @staticmethod
    def _buses(names, base):
        """base：按第几路给通信参数，少给的用出厂常见值，多给的不用。"""
        given = [dict(item) for item in base or ()]
        return tuple(
            Bus(**(given[index] if index < len(given) else {}), bus_id=name)
            for index, name in enumerate(names)
        )

    @staticmethod
    def _kept(previous, gap):
        gone = {item["asset_id"] for item in gap["remove"]}
        devices = canonical_spec(previous.spec)["devices"] if previous else []
        return [device for device in devices if device["asset_id"] not in gone]

    def _compiled(self, bundle, previous, buses, devices, adding, *, again=False):
        """拼成下一版并核对容量、占用率、地址；试存和真正保存都走这里。again：内容不变也另存一版。"""
        desired = self._configuration(bundle["node_id"], buses, devices)
        # 只去掉探头、或存没有探头的设置，不会超出盒子的能力，不要求它上线过
        profile = self.verified._profile(bundle) if adding else self.profile
        profile = profile_for_buses(profile, bundle["snapshot"], buses)
        revision = bundle["snapshot"]["desired_revision"]
        try:
            if again:
                return compile_configuration(desired, revision + 1, profile)
            return plan_configuration(previous, desired, revision, profile).configuration
        except ConfigurationError as error:
            if error.reason_code == "MODBUS_ADDRESS_CONFLICT":
                used = [(d.bus_id, d.modbus_address) for d in desired.devices if d.enabled]
                error.address = next(place[1] for place in used if used.count(place) > 1)
            raise

    def save(self, organization_id, gateway_id, change_ids, base=None, trace_id=None, *, again=False):
        """旧设置 - 已经不在这台上的 + change_ids 指定换过来的；没有可存的返回当前版本。
        again：没有可存的、而盒子没有接受最新一版时，原样另存一版。"""
        gateway_id = str(UUID(str(gateway_id)))
        wanted = {str(UUID(str(value))) for value in change_ids}
        bundle = self._call("probe.move", "box_change_context", "%s::uuid", (gateway_id,), organization_id)
        snapshot, gap = bundle["snapshot"], bundle["gap"]
        previous = self.archive._previous(snapshot)
        added = [item for item in gap["add"] if wanted & set(item["change_ids"])]
        if wanted - {change for item in added for change in item["change_ids"]}:
            raise MetadataRepositoryError(409, "BOX_CHANGE_STALE", "换盒记录已经变了。")
        kept = self._kept(previous, gap)
        if previous and (kept or base is None):
            buses = previous.spec.buses
        else:
            buses = self._buses(snapshot["bus_ids"], base)
        revision = snapshot["desired_revision"]
        same = (
            not added
            and not gap["remove"]
            and (base is None if previous is None else buses == previous.spec.buses)
        )
        if same and not (again and previous and gap["sync_status"] == "FAILED"):
            return {"revision": revision}
        devices = kept + [item["target_device"] for item in added]
        config = self._compiled(bundle, previous, buses, devices, bool(added), again=same)
        # 键由盒子、旧版本和内容定：断线后再发一次拿回同一版
        key, request = (
            _digest(gateway_id, revision, config.sha256),
            _digest("box-change-v1", revision, config.sha256),
        )
        return self._call(
            "probe.move",
            "box_change_save",
            "%s::uuid,%s::uuid[],%s,%s,%s,%s,%s,%s::uuid",
            (
                gateway_id,
                [item["change_id"] for item in added],
                revision,
                config.payload.decode(),
                config.sha256,
                key,
                request,
                str(UUID(str(trace_id))) if trace_id else str(uuid4()),
            ),
            organization_id,
            write=True,
        )

    def preview(self, organization_id, gateway_id, devices):
        """登记换盒之前试存：现在的设置、换过来还没存的，再加上这些探头。和 save 同一段检查，什么都不留下；
        不行就抛；指标不能用时返回是哪只探头的哪个指标，moving 表示是不是要换过来的这几只。"""
        bundle = self._call(
            "probe.move", "box_change_context", "%s::uuid", (str(gateway_id),), organization_id
        )
        snapshot, gap = bundle["snapshot"], bundle["gap"]
        previous = self.archive._previous(snapshot)
        if previous is None:
            raise MetadataRepositoryError(409, "BOX_CHANGE_STALE", "盒子还没有设置。")
        waiting = [item["target_device"] for item in gap["add"]]
        kept = self._kept(previous, gap)
        together = [*kept, *waiting, *devices]
        config = self._compiled(bundle, previous, previous.spec.buses, together, True)
        return self._tried(
            "box_change_preview",
            "%s::uuid",
            (str(gateway_id),),
            organization_id,
            previous.revision,
            config,
            together,
            devices,
        )

    def rehearse(self, organization_id, gateway_id, unit_id, base, devices):
        """换一台新盒子，动手之前试存：这台装在那口塘、每一路按 base、只接这些探头。盒子还没装、
        还留着以前的设置都行。返回同 preview，什么都不留下。"""
        place = (str(gateway_id), str(unit_id))
        bundle = self._call(
            "probe.move", "box_change_trial_context", "%s::uuid,%s::uuid", place, organization_id
        )
        previous = self.archive._previous(bundle["snapshot"])
        buses = self._buses(bundle["snapshot"]["bus_ids"], base)
        config = self._compiled(bundle, previous, buses, devices, True)
        return self._tried(
            "box_change_trial_preview",
            "%s::uuid,%s::uuid",
            place,
            organization_id,
            bundle["snapshot"]["desired_revision"],
            config,
            devices,
            devices,
        )

    def _tried(self, name, signature, place, organization_id, revision, config, together, devices):
        found = self._call(
            "probe.move",
            name,
            signature + ",%s,%s,%s,%s::uuid",
            (*place, revision, config.payload.decode(), config.sha256, str(uuid4())),
            organization_id,
            write=True,
        )
        if not found:
            return None
        address = next(d["modbus_address"] for d in together if d["asset_id"] == found["asset_id"])
        moving = any(device["asset_id"] == found["asset_id"] for device in devices)
        return {**found, "address": address, "moving": moving}

    def apply_address(self, gateway_id, unit_id, request_id, physical_asset_id, confirmed, trace_id=None):
        """改地址已经写进探头：只把这一只的地址换成新的。重复调用返回同一版。"""
        where = (str(gateway_id), str(unit_id), str(request_id), str(physical_asset_id), confirmed)
        bundle = self._call(
            "sensor.create", "sensor_address_apply_context", "%s::uuid,%s::uuid,%s::uuid,%s::uuid,%s", where
        )
        target, snapshot = bundle["apply"], bundle["snapshot"]
        if target["revision"] is not None:
            return {"revision": target["revision"]}
        previous = self.archive._previous(snapshot)
        if previous is None:
            raise MetadataRepositoryError(409, "ADDRESS_DEVICE_CHANGED", "盒子还没有设置。")
        devices = canonical_spec(previous.spec)["devices"]
        for device in devices:
            if device["asset_id"] == target["asset_id"]:
                device["modbus_address"] = target["new_address"]
                for channel in device["channels"]:
                    channel["binding_revision"] += 1
        desired = self._configuration(bundle["node_id"], previous.spec.buses, devices)
        plan = plan_configuration(
            previous,
            desired,
            previous.revision,
            profile_for_buses(self.profile, snapshot, previous.spec.buses),
        )
        config = plan.configuration
        return self._call(
            "sensor.create",
            "sensor_address_apply",
            "%s::uuid,%s::uuid,%s::uuid,%s::uuid,%s,%s,%s,%s,%s,%s,%s::uuid",
            (
                *where,
                previous.revision,
                config.payload.decode(),
                config.sha256,
                _digest("address-apply", gateway_id, request_id, previous.revision),
                _digest("address-apply-v1", physical_asset_id, config.sha256),
                str(UUID(str(trace_id))) if trace_id else str(uuid4()),
            ),
            bundle["organization_id"],
            write=True,
        )
