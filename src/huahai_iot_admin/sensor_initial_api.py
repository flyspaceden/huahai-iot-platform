"""本人新探头首次配置的固定HTTP入口；不接收或公开整盒配置。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime
from uuid import UUID, uuid4

from fastapi import Query, Request

from huahai_iot.sensor_configuration import ConfigurationError

from .metadata_repository import MetadataRepositoryError
from .sensor_initial_models import (
    SensorInitialDiagnostics,
    SensorInitializationConfiguration,
    SensorInitializationCreate,
    SensorInitialSample,
)

PREFIX = "/api/iot/admin/v1"
FRAME_FIELDS = ("mode", "organization_id", "station_id", "unit_id", "gateway_id", "control_eligible")
MODEL_FIELDS = ("template_id", "version", "model_name", "manufacturer")
CHOICE_FIELDS = ("display_name", "use_kind", "factory_address", "address_profile", "platform")
OUTPUT_FIELDS = ("channel_key", "metric_code", "metric_name", "unit")
INPUT_FIELDS = ("bus_id", "modbus_address", "interval_seconds", "enabled_channel_keys")
ACCEPTANCE_FIELDS = (
    "state",
    "accepted_ack",
    "valid_sample",
    "ack_at",
    "sample_observed_at",
    "completed_at",
    "source_type",
    "test_only",
)
CONFIG_FIELDS = ("base_revision", "target_revision", "reported_revision", "sync_status", "application_state")


def _copy_fields(value, fields):
    if not isinstance(value, Mapping) or any(key not in value for key in fields):
        raise MetadataRepositoryError(503, "SENSOR_INITIAL_RESPONSE_INVALID", "新探头资料暂不可确认。")
    return {key: value[key] for key in fields}


def _frame(value, unit_id, gateway_id=None):
    item = _copy_fields(value, FRAME_FIELDS)
    if (
        item["mode"] != "SENSOR_INITIALIZATION"
        or item["control_eligible"] is not False
        or str(item["unit_id"]) != str(unit_id)
        or gateway_id is not None
        and str(item["gateway_id"]) != str(gateway_id)
    ):
        raise MetadataRepositoryError(503, "SENSOR_INITIAL_RESPONSE_INVALID", "新探头归属暂不可确认。")
    return item


def _model(value):
    result = _copy_fields(value, MODEL_FIELDS)
    if not isinstance(value.get("outputs"), list):
        raise MetadataRepositoryError(503, "SENSOR_INITIAL_RESPONSE_INVALID", "型号资料暂不可确认。")
    result["outputs"] = [_copy_fields(output, OUTPUT_FIELDS) for output in value["outputs"]]
    return result


def public_job(value, unit_id, gateway_id=None, initialization_id=None):
    """显式白名单；内部的旧payload、owner、协议块和控制证明永不进入DTO。"""
    result = _frame(value, unit_id, gateway_id)
    result.update(
        _copy_fields(
            value,
            (
                "initialization_id",
                "asset_id",
                "name",
                "phase",
                "version",
                "can_edit",
                "read_only",
                "created_at",
            ),
        )
    )
    if initialization_id is not None and str(result["initialization_id"]) != str(initialization_id):
        raise MetadataRepositoryError(503, "SENSOR_INITIAL_RESPONSE_INVALID", "任务回执暂不可确认。")
    result["point"] = _copy_fields(value.get("point"), ("point_id", "name"))
    result["model"] = _model(value.get("model"))
    result["configuration"] = _copy_fields(value.get("configuration"), CONFIG_FIELDS)
    result["acceptance"] = _copy_fields(value.get("acceptance"), ACCEPTANCE_FIELDS)
    acceptance = result["acceptance"]
    if (
        result["phase"] not in {"DRAFT", "CONFIGURED", "COMPLETE"}
        or any(type(result[field]) is not bool for field in ("can_edit", "read_only"))
        or result["can_edit"]
        and result["read_only"]
    ):
        raise MetadataRepositoryError(503, "SENSOR_INITIAL_RESPONSE_INVALID", "任务状态暂不可确认。")
    if acceptance["state"] not in {"PENDING", "COMPLETE"} or any(
        type(acceptance[field]) is not bool for field in ("accepted_ack", "valid_sample")
    ):
        raise MetadataRepositoryError(503, "SENSOR_INITIAL_RESPONSE_INVALID", "接入证据暂不可确认。")
    for field in ("ack_at", "sample_observed_at", "completed_at"):
        if acceptance[field] is not None and (
            not isinstance(acceptance[field], str)
            or datetime.fromisoformat(acceptance[field].replace("Z", "+00:00")).tzinfo is None
        ):
            raise MetadataRepositoryError(503, "SENSOR_INITIAL_RESPONSE_INVALID", "证据时间暂不可确认。")
    if (result["phase"] == "COMPLETE") != (acceptance["state"] == "COMPLETE") or (
        result["phase"] == "COMPLETE"
        and (
            result["can_edit"] is not False
            or result["read_only"] is not True
            or acceptance["accepted_ack"] is not True
            or acceptance["valid_sample"] is not True
            or any(acceptance[field] is None for field in ("ack_at", "sample_observed_at", "completed_at"))
            or acceptance["source_type"] not in {"DEVICE", "TEST_GENERATOR"}
            or type(acceptance["test_only"]) is not bool
            or (acceptance["source_type"] == "TEST_GENERATOR") != acceptance["test_only"]
        )
    ):
        raise MetadataRepositoryError(503, "SENSOR_INITIAL_RESPONSE_INVALID", "完成证据暂不可确认。")
    result["new_device_config"] = (
        None
        if value.get("new_device_config") is None
        else _copy_fields(value["new_device_config"], INPUT_FIELDS)
    )
    diagnostics = value.get("diagnostics")
    sample = value.get("first_sample")
    outputs = {row["channel_key"]: row for row in result["model"]["outputs"]}
    if diagnostics is not None:
        diagnostics = SensorInitialDiagnostics.model_validate(diagnostics)
        keys = [row.channel_key for row in diagnostics.channels]
        if len(keys) != len(set(keys)) or not set(keys) <= outputs.keys():
            raise ValueError("SENSOR_INITIAL_DIAGNOSTICS_INVALID")
        diagnostics = diagnostics.model_dump(mode="json")
    if sample is not None:
        sample = SensorInitialSample.model_validate(sample)
        output = outputs.get(sample.channel_key)
        if (
            acceptance["state"] != "COMPLETE"
            or not output
            or sample.metric_code != output["metric_code"]
            or sample.unit != output["unit"]
            or sample.source_type != acceptance["source_type"]
            or sample.test_only != acceptance["test_only"]
            or sample.observed_at
            != datetime.fromisoformat(acceptance["sample_observed_at"].replace("Z", "+00:00"))
        ):
            raise ValueError("SENSOR_INITIAL_SAMPLE_INVALID")
        sample = sample.model_dump(mode="json")
    result.update(diagnostics=diagnostics, first_sample=sample)
    return result


def public_options(value, unit_id, gateway_id):
    result = _frame(value, unit_id, gateway_id)
    result["can_create"] = value["can_create"]
    result["readiness"] = _copy_fields(value.get("readiness"), ("state", "reason_code"))
    result["configuration"] = _copy_fields(
        value.get("configuration"), ("revision", "reported_revision", "sync_status")
    )
    result["limits"] = _copy_fields(value.get("limits"), ("min_interval_seconds", "max_interval_seconds"))
    result["buses"] = [
        _copy_fields(
            bus,
            (
                "bus_id",
                "baudrate",
                "data_bits",
                "parity",
                "stop_bits",
                "read_only",
                "occupied_addresses",
            ),
        )
        for bus in value["buses"]
    ]
    result["points"] = [_copy_fields(point, ("point_id", "name")) for point in value["points"]]
    result["models"] = [{**_model(model), **_copy_fields(model, CHOICE_FIELDS)} for model in value["models"]]
    return result


def install_sensor_initial_routes(
    app, *, repository, authenticated_dependency, write_dependency, api_error, success
):
    """只由已启用Farm+采集配置的工厂装配；所有策略仍在原认证/CSRF和SQL边界。"""

    def message(code):
        return {
            "CONFIG_VERSION_CONFLICT": "盒子配置已变化，请重新读取并预览。",
            "SENSOR_INITIAL_VERSION_CONFLICT": "本次任务已变化，请重新读取。",
            "SENSOR_INITIAL_CLOSED": "本次首次配置已结束，不能修改已有探头。",
            "SENSOR_INITIAL_CONTEXT_CHANGED": "本次探头已被调整，请联系有配置权限的人。",
            "SENSOR_INITIAL_APPEND_ONLY": "只能配置本次新探头，原盒子和其它探头必须保持不变。",
            "SENSOR_INITIAL_BASE_NOT_READY": "盒子的基础采集配置尚未就绪。",
            "BASE_BOX_WEATHER_ONLY": "水质和土壤探头要装在塘或地块的盒子上",
            "CONFIG_BUS_LIST_INVALID": "这台盒子的 485 路数和配置对不上，请刷新后重试。",
            "TEMPLATE_PLATFORM_CONFLICT": "本公司已有编号相同、内容不同的探头型号，请刷新后重新选择。",
            "MODBUS_ADDRESS_CONFLICT": "该总线地址已占用，请核对探头实际地址。",
            "IDEMPOTENCY_CONFLICT": "请求编号与原内容不一致，请保留原步骤核对。",
            "RESOURCE_NOT_FOUND": "任务不存在或当前无权访问。",
        }.get(code, "新探头请求未完成，请核对权限或保留原步骤重试。")

    async def call(request, method, *args, project=lambda value: value, status=200):
        try:
            result = await asyncio.to_thread(method, *args)
            return success(request, project(result), status_code=status)
        except MetadataRepositoryError as error:
            raise api_error(error.status_code, error.reason_code, message(error.reason_code)) from error
        except ConfigurationError as error:
            raise api_error(
                409
                if "CONFLICT" in error.reason_code or error.reason_code == "SENSOR_INITIAL_CLOSED"
                else 422,
                error.reason_code,
                message(error.reason_code),
            ) from error
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise api_error(503, "SENSOR_INITIAL_RESPONSE_INVALID", "新探头资料暂不可确认。") from error

    def key(request):
        value = request.headers.get("Idempotency-Key", "").strip()
        if not value:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "请保留本次请求编号后重试。")
        if len(value) > 256 or any(ord(char) < 33 or ord(char) > 126 for char in value):
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "请求编号格式无效。")
        return value

    def trace(request):
        try:
            return str(UUID(str(getattr(request.state, "trace_id", ""))))
        except ValueError:
            return str(uuid4())

    @app.get(PREFIX + "/sensor-initialization-options")
    async def options(request: Request, unit_id: UUID, gateway_id: UUID, principal=authenticated_dependency):
        del principal
        return await call(
            request,
            repository.options,
            str(unit_id),
            str(gateway_id),
            project=lambda value: public_options(value, unit_id, gateway_id),
        )

    @app.get(PREFIX + "/sensor-initializations")
    async def tasks(
        request: Request,
        unit_id: UUID,
        gateway_id: UUID | None = None,
        limit: int = Query(100, ge=1, le=200),
        cursor: UUID | None = None,
        principal=authenticated_dependency,
    ):
        del principal

        def project(value):
            result = _copy_fields(value, ("unit_id", "has_more", "next_cursor"))
            if str(result["unit_id"]) != str(unit_id) or type(result["has_more"]) is not bool:
                raise ValueError("scope")
            rows = [public_job(row, unit_id, gateway_id) for row in value["items"]]
            if len(rows) > limit or len({row["initialization_id"] for row in rows}) != len(rows):
                raise ValueError("scope")
            result["items"] = rows
            return result

        return await call(
            request,
            repository.list,
            str(unit_id),
            str(gateway_id) if gateway_id else None,
            limit,
            str(cursor) if cursor else None,
            project=project,
        )

    @app.post(PREFIX + "/sensor-initializations")
    async def create(request: Request, body: SensorInitializationCreate, principal=write_dependency):
        del principal
        return await call(
            request,
            repository.create,
            body,
            key(request),
            trace(request),
            project=lambda value: public_job(value, body.unit_id, body.gateway_id),
            status=201,
        )

    @app.get(PREFIX + "/sensor-initializations/{initialization_id}")
    async def get(
        request: Request, initialization_id: UUID, unit_id: UUID, principal=authenticated_dependency
    ):
        del principal
        return await call(
            request,
            repository.get,
            str(initialization_id),
            str(unit_id),
            project=lambda value: public_job(value, unit_id, initialization_id=initialization_id),
        )

    @app.post(PREFIX + "/sensor-initializations/{initialization_id}/preview")
    async def preview(
        request: Request,
        initialization_id: UUID,
        body: SensorInitializationConfiguration,
        principal=write_dependency,
    ):
        del principal

        def project(value):
            result = _frame(value, body.unit_id)
            result.update(
                _copy_fields(
                    value,
                    (
                        "initialization_id",
                        "task_version",
                        "expected_revision",
                        "revision",
                        "payload_hash",
                        "payload_size",
                        "noop",
                    ),
                )
            )
            if str(result["initialization_id"]) != str(initialization_id):
                raise ValueError("scope")
            result.update(device_applied=False, application_status="PENDING_NOT_APPLIED")
            result["new_device_config"] = _copy_fields(value.get("new_device_config"), INPUT_FIELDS)
            return result

        return await call(request, repository.preview, str(initialization_id), body, project=project)

    @app.post(PREFIX + "/sensor-initializations/{initialization_id}/save")
    async def save(
        request: Request,
        initialization_id: UUID,
        body: SensorInitializationConfiguration,
        principal=write_dependency,
    ):
        del principal

        def project(value):
            if type(value.get("replayed")) is not bool:
                raise ValueError("receipt")
            return {
                "job": public_job(value.get("job"), body.unit_id, initialization_id=initialization_id),
                "replayed": value["replayed"],
                "submission": {
                    **_copy_fields(
                        value.get("submission"),
                        (
                            "expected_task_version",
                            "expected_revision",
                            "task_version_after_save",
                            "configuration_revision",
                            "payload_hash",
                        ),
                    ),
                    "new_device_config": _copy_fields(
                        value.get("submission", {}).get("new_device_config"), INPUT_FIELDS
                    ),
                },
            }

        return await call(
            request,
            repository.save,
            str(initialization_id),
            body,
            key(request),
            trace(request),
            project=project,
        )
