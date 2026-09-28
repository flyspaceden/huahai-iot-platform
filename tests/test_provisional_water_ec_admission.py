"""Pending water EC is a field-unverified pilot, never a GOOD control input."""

from huahai_iot.mqtt_v2_storage import metric_admitted_for_frozen_sample


FROZEN = {
    "unit": "μS/cm", "quality": "SUSPECT", "calibration_state": "UNVERIFIED",
    "control_eligible": False,
}


def allowed(metric, source="DEVICE", code=41204, **changes):
    frozen = {**FROZEN, **changes}
    return metric_admitted_for_frozen_sample(
        metric, source=source, metric_code=code, frozen=frozen,
    )


def test_water_ec_pending_is_only_admitted_as_unverified_field_data():
    metric = ("μS/cm", "PENDING_CONFIRMATION", "FIELD_UNVERIFIED")
    assert allowed(metric)
    assert not allowed(metric, code=41202)
    assert not allowed(metric, source="TEST_GENERATOR")
    assert not allowed(("μS/cm", "PENDING_CONFIRMATION", "FIELD_VERIFIED"))
    assert not allowed(("mS/cm", "PENDING_CONFIRMATION", "FIELD_UNVERIFIED"))
    assert not allowed(metric, quality="GOOD")
    assert not allowed(metric, calibration_state="VERIFIED")
    assert not allowed(metric, control_eligible=True)


def test_existing_active_and_test_only_policies_are_unchanged():
    assert allowed(("μS/cm", "ACTIVE", "FIELD_VERIFIED"))
    assert allowed(("μS/cm", "TEST_ONLY", "TEST_ONLY"), source="TEST_GENERATOR")
    assert not allowed(("μS/cm", "TEST_ONLY", "FIELD_UNVERIFIED"))
    assert not allowed(("μS/cm", "DEPRECATED", "FIELD_UNVERIFIED"))
