"""设备归属专用接口；复用农事认证、公司事务和错误包装。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request

from . import (
    collection_configuration,
    collection_pending,
    device_operations,
    device_replacements,
    network_settings,
)
from . import collection_models as m
from . import collection_service as collection
from .collection_configuration import ConfigurationImport
from .device_replacements import ReplacementCreate
from .models import Command
from .network_settings import NetworkSettings
from .repository import fail

ORG = "/organizations/{organization_id}/collection"
REPLACEMENTS = "/organizations/{organization_id}/device-replacements"
Action = Literal[
    "REGISTER",
    "DEPLOY",
    "TRANSFER",
    "CORRECT",
    "VOID",
    "REVIEW",
    "CONTROL_PAUSE",
    "CONTROL_RECONFIRM",
]


def install(router: APIRouter, run, service=None, result=None):
    outer = run

    def run(request, organization_id, callback, *args, **kwargs):
        # 盒子可能直接装在基地上（见 Tx.with_base_units）
        return outer(request, organization_id, lambda tx: tx.with_base_units(callback), *args, **kwargs)

    def adapter(request):
        factory = getattr(service, "collection_configuration_factory", None)
        if not callable(factory):
            fail("COLLECTION_CONFIGURATION_UNAVAILABLE", "当前后台尚未接入设备配置导入", 503)
        return factory(request)

    def operator(request, organization_id, write=True):
        # 存设置在另一个连接上，不能包在农事事务里，所以不走 run；登录账号核对照做
        if getattr(service, "box_changes", None) is None:
            fail("COLLECTION_CONFIGURATION_UNAVAILABLE", "当前后台尚未接入设备配置", 503)
        actor = service.context(request, organization_id, write)
        expected_actor = request.headers.get("x-farm-expected-actor")
        if expected_actor is not None and expected_actor != str(actor["user_id"]):
            fail("SCOPE_FORBIDDEN", "当前登录账号已变化，请切回原账号核对操作", 403)
        return actor

    # 换一台新盒子：一次请求里分好几个事务，同“换盒”一样不走 run
    @router.post(REPLACEMENTS, status_code=201)
    def replacement_create(request: Request, organization_id: UUID, body: ReplacementCreate):
        actor = operator(request, organization_id)
        return result(request, device_replacements.start(service, actor, organization_id, body), 201)

    @router.get(REPLACEMENTS + "/{replacement_id}")
    def replacement_read(request: Request, organization_id: UUID, replacement_id: UUID):
        actor = operator(request, organization_id, False)
        return result(request, device_replacements.read(service, actor, organization_id, replacement_id), 200)

    @router.post(REPLACEMENTS + "/{replacement_id}/continue")
    def replacement_continue(request: Request, organization_id: UUID, replacement_id: UUID, body: Command):
        actor = operator(request, organization_id)
        done = device_replacements.resume(service, actor, organization_id, replacement_id)
        return result(request, done, 200)

    @router.post(REPLACEMENTS + "/{replacement_id}/cancel")
    def replacement_cancel(request: Request, organization_id: UUID, replacement_id: UUID, body: Command):
        actor = operator(request, organization_id)
        done = device_replacements.cancel(service, actor, organization_id, replacement_id)
        return result(request, done, 200)

    @router.get(ORG + "/equipment")
    def equipment(request: Request, organization_id: UUID, kind: Literal["GATEWAY", "SENSOR"] = "GATEWAY"):
        return run(request, organization_id, lambda tx: collection.equipment(tx, kind))

    @router.get(ORG + "/equipment/gateways/{gateway_id}")
    def gateway(request: Request, organization_id: UUID, gateway_id: UUID):
        return run(request, organization_id, lambda tx: collection.gateway_detail(tx, gateway_id))

    @router.get(ORG + "/equipment/sensors/{asset_id}")
    def sensor(request: Request, organization_id: UUID, asset_id: UUID):
        return run(request, organization_id, lambda tx: collection.sensor_detail(tx, asset_id))

    @router.get(ORG + "/equipment/sensors/{asset_id}/pending-readings")
    def pending_readings(
        request: Request,
        organization_id: UUID,
        asset_id: UUID,
        time_from: datetime | None = None,
        time_to: datetime | None = None,
    ):
        return run(
            request,
            organization_id,
            lambda tx: collection_pending.read(tx, asset_id, time_from, time_to),
        )

    @router.get(ORG + "/options")
    def options(
        request: Request,
        organization_id: UUID,
        kind: Action,
        source_id: UUID | None = None,
        occurred_at: datetime | None = None,
        change_id: UUID | None = None,
    ):
        return run(
            request,
            organization_id,
            lambda tx: collection.options(tx, kind, source_id, occurred_at, change_id),
        )

    @router.get(ORG + "/changes")
    def changes(request: Request, organization_id: UUID, gateway_id: UUID | None = None):
        return run(request, organization_id, lambda tx: collection.changes(tx, gateway_id))

    @router.get(ORG + "/changes/{change_id}")
    def change(request: Request, organization_id: UUID, change_id: UUID):
        return run(request, organization_id, lambda tx: collection.change_detail(tx, change_id))

    @router.get(ORG + "/changes/{change_id}/configuration-plan")
    def configuration_plan(request: Request, organization_id: UUID, change_id: UUID):
        return run(
            request,
            organization_id,
            lambda tx: collection_configuration.plan(tx, change_id, adapter(request)),
        )

    @router.post(ORG + "/changes/{change_id}/configuration-plan/imports", status_code=201)
    def configuration_import(
        request: Request,
        organization_id: UUID,
        change_id: UUID,
        body: ConfigurationImport,
    ):
        return run(
            request,
            organization_id,
            lambda tx: collection_configuration.import_plan(
                tx,
                change_id,
                body,
                adapter(request),
                trace_id=getattr(request.state, "trace_id", None),
            ),
            True,
            201,
        )

    @router.post(ORG + "/gateways/{gateway_id}/deployment-moves", status_code=201)
    def deploy(request: Request, organization_id: UUID, gateway_id: UUID, body: m.DeploymentMove):
        return run(request, organization_id, lambda tx: collection.deploy(tx, gateway_id, body), True, 201)

    @router.post(ORG + "/gateways/{gateway_id}/configuration-syncs", status_code=201)
    def configuration_sync(request: Request, organization_id: UUID, gateway_id: UUID, body: Command):
        actor = operator(request, organization_id)
        return result(request, device_operations.resend(service, actor, organization_id, gateway_id), 201)

    @router.put(ORG + "/gateways/{gateway_id}/network-settings")
    def network_save(request: Request, organization_id: UUID, gateway_id: UUID, body: NetworkSettings):
        return run(request, organization_id, lambda tx: network_settings.save(tx, gateway_id, body), True)

    @router.post(ORG + "/gateways/{gateway_id}/network-settings/retries")
    def network_retry(request: Request, organization_id: UUID, gateway_id: UUID, body: Command):
        return run(request, organization_id, lambda tx: network_settings.retry(tx, gateway_id, body), True)

    @router.post(ORG + "/gateways/{gateway_id}/detachments", status_code=201)
    def detach(request: Request, organization_id: UUID, gateway_id: UUID, body: m.GatewayRetirement):
        return run(request, organization_id, lambda tx: collection.detach(tx, gateway_id, body), True, 201)

    @router.post(ORG + "/gateways/{gateway_id}/scraps", status_code=201)
    def scrap(request: Request, organization_id: UUID, gateway_id: UUID, body: m.GatewayRetirement):
        return run(request, organization_id, lambda tx: collection.scrap(tx, gateway_id, body), True, 201)

    @router.post(ORG + "/sensor-assets/registrations", status_code=201)
    def register(request: Request, organization_id: UUID, body: m.SensorRegistration):
        return run(request, organization_id, lambda tx: collection.register(tx, body), True, 201)

    @router.post(ORG + "/sensor-assets/{asset_id}/transfers", status_code=201)
    def transfer(request: Request, organization_id: UUID, asset_id: UUID, body: m.SensorTransfer):
        return run(request, organization_id, lambda tx: collection.transfer(tx, asset_id, body), True, 201)

    @router.post(ORG + "/sensor-assets/{asset_id}/removals", status_code=201)
    def remove(request: Request, organization_id: UUID, asset_id: UUID, body: m.SensorRemoval):
        actor = operator(request, organization_id)
        return result(request, device_operations.remove(service, actor, organization_id, asset_id, body), 201)

    @router.post(ORG + "/sensor-assets/{asset_id}/relocations", status_code=201)
    def relocate(request: Request, organization_id: UUID, asset_id: UUID, body: m.SensorRelocation):
        actor = operator(request, organization_id)
        done = device_operations.relocate(
            service,
            actor,
            organization_id,
            body.target_gateway_id,
            [device_operations.Move(asset_id, body.target_bus_id, body.target_modbus_address)],
            reason=body.reason,
            command=body,
        )
        return result(request, {"change_id": done["change_ids"][str(asset_id)], "boxes": done["boxes"]}, 201)

    @router.post(ORG + "/changes/{change_id}/corrections", status_code=201)
    def correct(request: Request, organization_id: UUID, change_id: UUID, body: m.ChangeCorrection):
        return run(request, organization_id, lambda tx: collection.correct(tx, change_id, body), True, 201)

    @router.post(ORG + "/changes/{change_id}/voids", status_code=201)
    def void(request: Request, organization_id: UUID, change_id: UUID, body: m.ChangeVoid):
        return run(request, organization_id, lambda tx: collection.void(tx, change_id, body), True, 201)

    @router.post(ORG + "/changes/{change_id}/reviews", status_code=201)
    def review(request: Request, organization_id: UUID, change_id: UUID, body: m.ChangeReview):
        return run(request, organization_id, lambda tx: collection.review(tx, change_id, body), True, 201)

    @router.post(ORG + "/gateways/{gateway_id}/control-pauses", status_code=201)
    def pause(request: Request, organization_id: UUID, gateway_id: UUID, body: m.ControlPause):
        return run(request, organization_id, lambda tx: collection.pause(tx, gateway_id, body), True, 201)

    @router.post(ORG + "/gateways/{gateway_id}/control-reconfirmations", status_code=201)
    def reconfirm(request: Request, organization_id: UUID, gateway_id: UUID, body: m.ControlReconfirmation):
        return run(request, organization_id, lambda tx: collection.reconfirm(tx, gateway_id, body), True, 201)
