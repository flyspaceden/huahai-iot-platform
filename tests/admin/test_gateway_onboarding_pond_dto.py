"""Pond onboarding replies keep the same scope fields across create/read/initial paths."""

from copy import deepcopy
from uuid import UUID

import pytest

from huahai_iot_admin.gateway_onboarding import OnboardingRepository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.pond_request_context import PondRequest, current_pond_request

STATION = "20000000-0000-4000-8000-000000000001"
UNIT = "40000000-0000-4000-8000-000000000001"
OTHER = "40000000-0000-4000-8000-000000000002"
SESSION = "50000000-0000-4000-8000-000000000001"
GATEWAY = "60000000-0000-4000-8000-000000000001"
ACTOR = "90000000-0000-4000-8000-000000000003"


def row(**changes):
    return dict(
        id=SESSION,
        gateway_id=GATEWAY,
        station_id=STATION,
        phase="DRAFT",
        version=1,
        name="新盒子",
        install_position="塘边",
        **changes,
    )


class RPC:
    def __init__(self, value):
        self.value, self.calls = value, []

    def _protected_rpc(self, action, statement, params=(), **kwargs):
        self.calls.append((action, statement, params, kwargs))
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


@pytest.fixture
def initial_context():
    marker = current_pond_request.set(PondRequest(ACTOR, UNIT, "INITIAL_ONBOARDING", SESSION))
    try:
        yield
    finally:
        current_pond_request.reset(marker)


def test_normal_pond_list_adds_no_control_entitlement_without_changing_proven_assignment():
    original = [
        row(unit_id=UNIT, assignment_basis="ACTUAL_DEPLOYMENT", target_registered_at="2026-11-08T00:00:00Z")
    ]
    before = deepcopy(original)
    rpc = RPC(original)
    result = OnboardingRepository(rpc).list_for_pond(STATION, UNIT)
    assert result == [{**original[0], "control_eligible": False}]
    assert original == before
    assert rpc.calls == [
        (
            "gateway.read",
            "SELECT admin_rpc.gateway_onboarding_list_for_pond(%s::uuid,%s::uuid)",
            (STATION, UNIT),
            {"write": False},
        )
    ]


def test_create_only_list_uses_only_initial_rpc_and_keeps_creator_plan_scope():
    original = [row(initial_access=True)]
    rpc = RPC(original)
    result = OnboardingRepository(rpc).list_for_pond(STATION, UNIT, initial=True)
    assert result == [
        {
            **original[0],
            "initial_access": True,
            "unit_id": UNIT,
            "assignment_basis": "REGISTERED_PLAN",
            "control_eligible": False,
        }
    ]
    assert "unit_id" not in original[0]
    assert rpc.calls[0][:3] == (
        "gateway.create",
        "SELECT admin_rpc.gateway_initial_onboarding_list(%s::uuid,%s::uuid)",
        (STATION, UNIT),
    )
    assert len(rpc.calls) == 1


def test_create_only_get_preserves_closed_initial_history_in_original_pond(initial_context):
    original = row(initial_access=True)
    original.update(phase="READY", ready_at="2026-11-08T01:00:00Z")
    rpc = RPC(original)
    result = OnboardingRepository(rpc).get(SESSION, initial=True)
    assert result["unit_id"] == UNIT
    assert result["assignment_basis"] == "REGISTERED_PLAN"
    assert result["control_eligible"] is False
    assert result["phase"] == "READY" and result["ready_at"] == original["ready_at"]
    assert rpc.calls[0][:3] == (
        "gateway.create",
        "SELECT admin_rpc.gateway_initial_onboarding_get(%s::uuid)",
        (SESSION,),
    )
    assert "unit_id" not in original


def test_create_only_mutation_receipt_has_same_scope_without_changing_request(initial_context):
    original = row()
    original.update(phase="DETECTED", version=2)
    rpc = RPC(original)
    result = OnboardingRepository(rpc).mutate(
        SESSION, 1, "probe", {"hardware": "ED1-V2"}, "same-key", STATION, initial=True
    )
    assert (
        result["unit_id"] == UNIT and result["control_eligible"] is False and result["initial_access"] is True
    )
    assert result["version"] == 2 and result["id"] == SESSION
    action, statement, params, opts = rpc.calls[0]
    assert action == "gateway.create" and statement.startswith(
        "SELECT admin_rpc.gateway_initial_onboarding_mutate("
    )
    assert params[:3] == (SESSION, 1, "probe") and params[3].obj == {"hardware": "ED1-V2"}
    assert params[4:] == ("same-key", STATION) and opts == {"write": True}
    assert "unit_id" not in original


@pytest.mark.parametrize("initial", [False, True])
def test_pond_list_never_overwrites_conflicting_unit(initial):
    rpc = RPC([row(unit_id=OTHER)])
    with pytest.raises(MetadataRepositoryError) as error:
        OnboardingRepository(rpc).list_for_pond(STATION, UNIT, initial=initial)
    assert error.value.status_code == 503
    assert error.value.reason_code == "ONBOARDING_RESPONSE_INVALID"
    assert rpc.value[0]["unit_id"] == OTHER


@pytest.mark.parametrize("initial", [False, True])
@pytest.mark.parametrize("invalid", [True, 0, "false"])
def test_onboarding_cannot_silently_turn_an_invalid_control_claim_into_permission(initial, invalid):
    rpc = RPC([row(unit_id=UNIT, control_eligible=invalid)])
    with pytest.raises(MetadataRepositoryError, match="接入会话归属"):
        OnboardingRepository(rpc).list_for_pond(STATION, UNIT, initial=initial)


def test_normal_list_requires_the_actual_rpc_unit_not_the_request_argument():
    with pytest.raises(MetadataRepositoryError):
        OnboardingRepository(RPC([row()])).list_for_pond(STATION, UNIT)


@pytest.mark.parametrize('access', [False, None])
def test_initial_response_does_not_override_an_explicit_negative_access_claim(access):
    with pytest.raises(MetadataRepositoryError):
        OnboardingRepository(RPC([row(initial_access=access)])).list_for_pond(STATION, UNIT, initial=True)


def test_initial_get_does_not_invent_a_pond_without_authenticated_pond_context():
    marker = current_pond_request.set(None)
    try:
        with pytest.raises(MetadataRepositoryError) as error:
            OnboardingRepository(RPC(row(initial_access=True))).get(SESSION, initial=True)
        assert error.value.reason_code == "POND_REQUIRED"
    finally:
        current_pond_request.reset(marker)


@pytest.mark.parametrize("initial", [False, True])
def test_denied_rpc_stays_denied_without_fallback_or_scope_decoration(initial):
    denied = MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "不可访问")
    rpc = RPC(denied)
    with pytest.raises(MetadataRepositoryError) as error:
        OnboardingRepository(rpc).list_for_pond(STATION, UNIT, initial=initial)
    assert error.value is denied and len(rpc.calls) == 1


@pytest.mark.parametrize("initial", [False, True])
def test_empty_authorized_pond_list_remains_empty(initial):
    assert OnboardingRepository(RPC([])).list_for_pond(STATION, UNIT, initial=initial) == []


@pytest.mark.parametrize("invalid", [None, {}, "bad"])
def test_invalid_collection_is_not_claimed_as_empty(invalid):
    with pytest.raises(MetadataRepositoryError):
        OnboardingRepository(RPC(invalid)).list_for_pond(STATION, UNIT, initial=True)


def test_existing_normal_get_and_mutate_payloads_are_not_reinterpreted():
    original = row(unit_id=UNIT, control_eligible=False)
    rpc = RPC(original)
    repo = OnboardingRepository(rpc)
    assert repo.get(SESSION) is original
    assert repo.mutate(SESSION, 1, "cancel", {}, "key", STATION) is original
    assert [c[0] for c in rpc.calls] == ["gateway.read", "gateway.update"]
    assert UUID(repo.get(SESSION)["unit_id"]) == UUID(UNIT)
