"""Build the explicit 023 SQL migration from pinned earlier function bodies.

This is a development-time mechanical generator. The emitted SQL is checked
in and reviewed; production never rewrites pg_get_functiondef dynamically.
Each replacement must match exactly once, so source drift fails closed.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "sql/postgresql/migrations"
HEADER = ROOT / "scripts/admin_self_approval_header.sql.txt"
FOOTER = ROOT / "scripts/admin_self_approval_footer.sql.txt"
OUTPUT = MIGRATIONS / "023_admin_self_approval.sql"
ROLLBACK_HEADER = ROOT / "scripts/admin_self_approval_rollback_header.sql.txt"
ROLLBACK_FOOTER = ROOT / "scripts/admin_self_approval_rollback_footer.sql.txt"
ROLLBACK_OUTPUT = MIGRATIONS / "023_admin_self_approval_rollback.sql"

# Function names are selected from the last non-rollback definition in the
# numbered migration sequence. Patches are literal (old, new) pairs.
FUNCTION_PATCHES: dict[str, list[tuple[str, str]]] = {
    "iam.enforce_change_request_transition": [
        (
            "BEGIN\n  IF TG_OP = 'INSERT' THEN",
            "BEGIN\n"
            "  IF NEW.intended_applier_id=NEW.created_by\n"
            "    AND NOT iam.admin_can_self_approve(NEW.created_by) THEN\n"
            "    RAISE EXCEPTION 'change request requires an independent applier'; END IF;\n"
            "  IF NEW.applied_by IS NOT NULL AND NEW.applied_by=NEW.submitted_by\n"
            "    AND NOT iam.admin_can_self_approve(NEW.applied_by) THEN\n"
            "    RAISE EXCEPTION 'change request requires an independent applying actor'; END IF;\n"
            "  IF TG_OP = 'INSERT' THEN",
        ),
        (
            "OR NEW.applied_by = NEW.submitted_by",
            "OR (NEW.applied_by = NEW.submitted_by "
            "AND NOT iam.admin_can_self_approve(NEW.applied_by))",
        ),
    ],
    "iam.enforce_change_request_review_insert": [
        (
            "IF NEW.reviewer_id = request_row.submitted_by THEN",
            "IF NEW.reviewer_id = request_row.submitted_by "
            "AND NOT iam.admin_can_self_approve(NEW.reviewer_id) THEN",
        ),
    ],
    "iot.enforce_inspection_revision_state": [
        (
            "BEGIN\n  IF TG_OP = 'INSERT' THEN",
            "BEGIN\n"
            "  IF NEW.approved_by IS NOT NULL AND NEW.approved_by=NEW.submitted_by\n"
            "    AND NOT iam.admin_can_self_approve(NEW.approved_by) THEN\n"
            "    RAISE EXCEPTION 'inspection revision requires an independent reviewer'; END IF;\n"
            "  IF TG_OP = 'INSERT' THEN",
        ),
        (
            "OR NEW.approved_by = NEW.submitted_by",
            "OR (NEW.approved_by = NEW.submitted_by "
            "AND NOT iam.admin_can_self_approve(NEW.approved_by))",
        ),
    ],
    "iot.enforce_telemetry_correction_state": [
        (
            "BEGIN\n  IF TG_OP = 'INSERT' AND NEW.status",
            "BEGIN\n"
            "  IF NEW.approved_by IS NOT NULL AND NEW.approved_by=NEW.submitted_by\n"
            "    AND NOT iam.admin_can_self_approve(NEW.approved_by) THEN\n"
            "    RAISE EXCEPTION 'telemetry correction requires an independent reviewer'; END IF;\n"
            "  IF TG_OP = 'INSERT' AND NEW.status",
        ),
        (
            "OR NEW.approved_by = NEW.submitted_by",
            "OR (NEW.approved_by = NEW.submitted_by "
            "AND NOT iam.admin_can_self_approve(NEW.approved_by))",
        ),
    ],
    "iot.enforce_feeding_plan_transition": [
        (
            "OR NEW.approved_by = NEW.submitted_by",
            "OR (NEW.approved_by = NEW.submitted_by "
            "AND NOT iam.admin_can_self_approve(NEW.approved_by))",
        ),
    ],
    "iot.enforce_feeder_safety_state": [
        (
            "BEGIN\n  PERFORM iot.lock_feeding_scope",
            "BEGIN\n"
            "  IF NEW.released_by IS NOT NULL AND NEW.released_by=NEW.locked_by\n"
            "    AND NOT iam.admin_can_self_approve(NEW.released_by) THEN\n"
            "    RAISE EXCEPTION 'safety lock release requires an independent actor'; END IF;\n"
            "  PERFORM iot.lock_feeding_scope",
        ),
        (
            "OR NEW.released_by=OLD.locked_by",
            "OR (NEW.released_by=OLD.locked_by "
            "AND NOT iam.admin_can_self_approve(NEW.released_by))",
        ),
    ],
    "iot.enforce_advice_review_insert": [
        (
            "IF actual_generated_by_user_id=NEW.reviewer_user_id THEN",
            "IF actual_generated_by_user_id=NEW.reviewer_user_id "
            "AND NOT iam.admin_can_self_approve(NEW.reviewer_user_id) THEN",
        ),
        (
            ") THEN RAISE EXCEPTION 'AI reviewer lacks active MFA, review role, or exact scope'; END IF;",
            ") AND NOT iam.admin_can_self_approve(NEW.reviewer_user_id) "
            "THEN RAISE EXCEPTION 'AI reviewer lacks active MFA, review role, or exact scope'; END IF;",
        ),
    ],
    "admin_rpc.phase5_select_checker": [
        (
            "BEGIN\n  SELECT users.user_id INTO checker",
            "BEGIN\n"
            "  IF iam.admin_can_self_approve(maker) THEN RETURN maker; END IF;\n"
            "  SELECT users.user_id INTO checker",
        ),
    ],
    "admin_rpc.review_phase5_correction": [
        (
            "IF actor=row_value.submitted_by THEN RAISE EXCEPTION",
            "IF actor=row_value.submitted_by AND NOT iam.admin_can_self_approve(actor) "
            "THEN RAISE EXCEPTION",
        ),
    ],
    "admin_rpc.review_phase5_metric_request": [
        (
            "IF actor=request_value.created_by THEN RAISE EXCEPTION",
            "IF actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor) "
            "THEN RAISE EXCEPTION",
        ),
        (
            "IF actor=request_value.intended_applier_id THEN",
            "IF actor=request_value.intended_applier_id "
            "AND NOT iam.admin_can_self_approve(actor) THEN",
        ),
        (
            "AND permission.permission_code='metric:change') THEN\n"
            "    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEWER_REQUIRED';",
            "AND permission.permission_code='metric:change') "
            "AND NOT iam.admin_can_self_approve(actor) THEN\n"
            "    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEWER_REQUIRED';",
        ),
    ],
    "admin_rpc.apply_phase5_metric_request": [
        (
            "IF actor=request_value.created_by THEN RAISE EXCEPTION",
            "IF actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor) "
            "THEN RAISE EXCEPTION",
        ),
        (
            "AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))\n"
            "    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_GLOBAL_APPLY_FORBIDDEN';",
            "AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))\n"
            "    AND NOT iam.admin_can_self_approve(actor)\n"
            "    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_GLOBAL_APPLY_FORBIDDEN';",
        ),
        (
            "IF actor=approving_reviewer THEN",
            "IF actor=approving_reviewer AND NOT iam.admin_can_self_approve(actor) THEN",
        ),
        (
            "AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())) THEN\n"
            "    RAISE EXCEPTION 'HUAI_REASON:METRIC_MAKER_AUTHORIZATION_CHANGED';",
            "AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))\n"
            "    AND NOT iam.admin_can_self_approve(request_value.created_by) THEN\n"
            "    RAISE EXCEPTION 'HUAI_REASON:METRIC_MAKER_AUTHORIZATION_CHANGED';",
        ),
        (
            "AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())) THEN\n"
            "    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEWER_AUTHORIZATION_CHANGED';",
            "AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))\n"
            "    AND NOT iam.admin_can_self_approve(approving_reviewer) THEN\n"
            "    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEWER_AUTHORIZATION_CHANGED';",
        ),
    ],
    "admin_rpc.create_gateway_change_request": [
        (
            "IF checker IS NULL THEN RAISE EXCEPTION",
            "IF iam.admin_can_self_approve(actor) THEN checker:=actor; END IF;\n"
            "  IF checker IS NULL THEN RAISE EXCEPTION",
        ),
    ],
    "admin_rpc.review_change_request": [
        (
            "IF request_value.created_by = actor THEN RAISE EXCEPTION",
            "IF request_value.created_by = actor AND NOT iam.admin_can_self_approve(actor) "
            "THEN RAISE EXCEPTION",
        ),
    ],
    "admin_rpc.apply_gateway_change_request": [
        (
            "request_value.intended_applier_id <> actor OR request_value.created_by = actor",
            "request_value.intended_applier_id <> actor OR "
            "(request_value.created_by = actor AND NOT iam.admin_can_self_approve(actor))",
        ),
    ],
    "admin_rpc.create_phase3_change_request": [
        (
            "IF checker IS NULL THEN RAISE EXCEPTION",
            "IF iam.admin_can_self_approve(actor) THEN checker:=actor; END IF;\n"
            "  IF checker IS NULL THEN RAISE EXCEPTION",
        ),
    ],
    "admin_rpc.review_phase3_change_request": [
        (
            "IF request_value.created_by = actor\n",
            "IF request_value.created_by = actor AND NOT iam.admin_can_self_approve(actor)\n",
        ),
        (
            "IF inspection_value.created_by = actor\n",
            "IF inspection_value.created_by = actor AND NOT iam.admin_can_self_approve(actor)\n",
        ),
    ],
    "admin_rpc.apply_phase3_change_request": [
        (
            "request_value.intended_applier_id <> actor OR request_value.created_by = actor",
            "request_value.intended_applier_id <> actor OR "
            "(request_value.created_by = actor AND NOT iam.admin_can_self_approve(actor))",
        ),
        (
            "IF inspection_value.created_by = actor\n",
            "IF inspection_value.created_by = actor AND NOT iam.admin_can_self_approve(actor)\n",
        ),
    ],
    "admin_rpc.phase4_select_checker": [
        (
            "BEGIN\n  SELECT users.user_id INTO checker",
            "BEGIN\n"
            "  IF iam.admin_can_self_approve(maker) THEN RETURN maker; END IF;\n"
            "  SELECT users.user_id INTO checker",
        ),
    ],
    "admin_rpc.phase4_approve_review_request": [
        (
            "IF request_value.created_by=checker THEN",
            "IF request_value.created_by=checker AND NOT iam.admin_can_self_approve(checker) THEN",
        ),
    ],
    "admin_rpc.review_phase4_advice": [
        (
            "advice_value.generated_by_user_id=actor THEN",
            "(advice_value.generated_by_user_id=actor "
            "AND NOT iam.admin_can_self_approve(actor)) THEN",
        ),
    ],
    "admin_rpc.review_feeding_plan": [
        (
            "IF actor=plan_value.created_by_user_id OR actor=plan_value.submitted_by_user_id THEN",
            "IF (actor=plan_value.created_by_user_id OR actor=plan_value.submitted_by_user_id)\n"
            "    AND NOT iam.admin_can_self_approve(actor) THEN",
        ),
    ],
    "admin_rpc.release_feeding_safety_lock": [
        (
            "IF actor=safety_value.release_requested_by THEN",
            "IF actor=safety_value.release_requested_by "
            "AND NOT iam.admin_can_self_approve(actor) THEN",
        ),
    ],
    "admin_rpc.create_user_role_change_request": [
        (
            "IF checker IS NULL THEN RAISE EXCEPTION",
            "IF iam.admin_can_self_approve(actor) THEN checker:=actor; END IF;\n"
            "  IF checker IS NULL THEN RAISE EXCEPTION",
        ),
    ],
    "admin_rpc.review_user_role_change_request": [
        (
            "actor<>reviewer_value OR actor=request_value.created_by "
            "OR actor<>request_value.intended_applier_id",
            "actor<>reviewer_value OR "
            "(actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor)) "
            "OR actor<>request_value.intended_applier_id",
        ),
    ],
    "admin_rpc.apply_user_role_change_request": [
        (
            "actor<>actor_value OR actor=request_value.created_by "
            "OR actor<>request_value.intended_applier_id",
            "actor<>actor_value OR "
            "(actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor)) "
            "OR actor<>request_value.intended_applier_id",
        ),
    ],
    "admin_rpc.create_calibration_change_request": [
        (
            "IF checker IS NULL THEN RAISE EXCEPTION",
            "IF iam.admin_can_self_approve(actor) THEN checker:=actor; END IF;\n"
            "  IF checker IS NULL THEN RAISE EXCEPTION",
        ),
    ],
    "admin_rpc.review_calibration_change_request": [
        (
            "actor=request_value.created_by OR actor<>candidate.intended_checker_id",
            "(actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor)) "
            "OR actor<>candidate.intended_checker_id",
        ),
    ],
    "admin_rpc.apply_calibration_change_request": [
        (
            "actor<>candidate.intended_checker_id OR actor=request_value.created_by",
            "actor<>candidate.intended_checker_id OR "
            "(actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor))",
        ),
    ],
}


def latest_function(name: str) -> str:
    pattern = re.compile(
        rf"(?ms)^CREATE OR REPLACE FUNCTION\s+{re.escape(name)}\s*\(.*?\$\$;"
    )
    matches: list[str] = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if "rollback" in path.name or path == OUTPUT:
            continue
        matches.extend(match.group() for match in pattern.finditer(path.read_text()))
    if not matches:
        raise RuntimeError(f"function not found: {name}")
    return matches[-1]


def patched_function(name: str, replacements: list[tuple[str, str]]) -> str:
    definition = latest_function(name)
    for old, new in replacements:
        count = definition.count(old)
        if count != 1:
            raise RuntimeError(f"{name}: expected one match, found {count}: {old!r}")
        definition = definition.replace(old, new, 1)
    return definition


def build() -> str:
    definitions = [
        f"-- admin self-approval override: {name}\n{patched_function(name, replacements)}"
        for name, replacements in FUNCTION_PATCHES.items()
    ]
    return "\n\n".join(
        [HEADER.read_text().rstrip(), *definitions, FOOTER.read_text().lstrip()]
    ).rstrip() + "\n"


def build_rollback() -> str:
    originals = [
        f"-- restore prior function: {name}\n{latest_function(name)}"
        for name in FUNCTION_PATCHES
    ]
    return "\n\n".join(
        [ROLLBACK_HEADER.read_text().rstrip(), *originals, ROLLBACK_FOOTER.read_text().lstrip()]
    ).rstrip() + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rendered = build()
    rollback = build_rollback()
    if args.check:
        if (not OUTPUT.exists() or OUTPUT.read_text() != rendered
            or not ROLLBACK_OUTPUT.exists() or ROLLBACK_OUTPUT.read_text() != rollback):
            raise SystemExit("023 admin self approval SQL is stale")
        return
    OUTPUT.write_text(rendered)
    ROLLBACK_OUTPUT.write_text(rollback)


if __name__ == "__main__":
    main()
