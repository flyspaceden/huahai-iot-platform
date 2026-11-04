"""Global metric identity checks; permissions and maker/checker stay in existing governance."""

from collections.abc import Mapping

from .metadata_repository import MetadataRepositoryError

EXECUTION_FIELDS = frozenset(
    {
        "measurement_object",
        "measurement_basis",
        "source_family",
        "wire_schema",
        "decoder",
    }
)


def execution_contract(code: int, metadata: Mapping):
    if not 40000 <= code <= 49999:
        return None
    if not isinstance(metadata, Mapping):
        raise MetadataRepositoryError(422, "METRIC_EXECUTION_CONTRACT_INVALID", "指标附加资料格式不正确。")
    if "execution_contract" not in metadata:
        return None
    contract = metadata["execution_contract"]
    if (
        not isinstance(contract, Mapping)
        or set(contract) != EXECUTION_FIELDS
        or any(
            not isinstance(value, str) or not value.strip() or len(value) > 200 for value in contract.values()
        )
    ):
        raise MetadataRepositoryError(
            422,
            "METRIC_EXECUTION_CONTRACT_INVALID",
            "数值采集口径须包含五项非空文本，每项不超过200字。",
        )
    return contract


def validate_metric_semantics(*, code, unit, value_type, metadata, current=None):
    if not 40000 <= code <= 49999:
        return
    proposed = execution_contract(code, metadata)
    if current is not None and (
        unit != current.unit
        or value_type != current.value_type
        or proposed != execution_contract(code, current.metadata)
    ):
        raise MetadataRepositoryError(
            422,
            "METRIC_SEMANTIC_CHANGE_REQUIRES_NEW_CODE",
            "同一指标编码的计量单位、值类型及计量口径不可改变；请另建编码。",
        )
