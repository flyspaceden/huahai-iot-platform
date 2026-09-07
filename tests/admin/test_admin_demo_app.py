from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from huahai_iot_admin.api import API_PREFIX
from huahai_iot_admin.demo_app import (
    DEMO_CONFIRM_ENV,
    DEMO_CONFIRM_VALUE,
    DEMO_PASSWORD,
    DEMO_TOTP_SECRET,
    build_demo_repository,
    create_admin_demo_app,
)
from huahai_iot_admin.security import generate_totp

ORIGIN = "http://127.0.0.1:4174"
ROOT = Path(__file__).resolve().parents[2]


def test_demo_factory_requires_fixed_confirmation_and_refuses_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(DEMO_CONFIRM_ENV, raising=False)
    with pytest.raises(RuntimeError, match="HUAI_ADMIN_DEMO_CONFIRM"):
        create_admin_demo_app()
    monkeypatch.setenv(DEMO_CONFIRM_ENV, DEMO_CONFIRM_VALUE)
    monkeypatch.setenv("HUAI_ENV", "production")
    with pytest.raises(RuntimeError, match="REFUSED_IN_PRODUCTION"):
        create_admin_demo_app()


def test_demo_fixture_injects_argon2_totp_reviewer_and_controller() -> None:
    repository = build_demo_repository()
    for login_name in ("reviewer", "controller"):
        user = repository.find_user_by_login(login_name)
        assert user is not None
        assert user.password_hash.startswith("$argon2id$")
        assert user.totp_secret == DEMO_TOTP_SECRET


def test_demo_runner_rejects_python_without_runtime_dependencies() -> None:
    script = ROOT / "scripts" / "run_admin_demo.sh"
    syntax = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr
    environment = os.environ.copy()
    environment[DEMO_CONFIRM_ENV] = DEMO_CONFIRM_VALUE
    environment["HUAI_ADMIN_DEMO_PYTHON"] = "/usr/bin/false"
    result = subprocess.run(
        ["bash", str(script)],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 2
    assert "Python must be 3.11+ with FastAPI and Uvicorn" in result.stderr


def test_loopback_demo_login_session_phase_snapshot_and_no_dispatch_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(DEMO_CONFIRM_ENV, DEMO_CONFIRM_VALUE)
    monkeypatch.delenv("HUAI_ENV", raising=False)
    app = create_admin_demo_app()
    with TestClient(app, base_url="http://127.0.0.1:8081") as client:
        login = client.post(
            f"{API_PREFIX}/auth/login",
            headers={"Origin": ORIGIN},
            json={"login_name": "viewer", "password": DEMO_PASSWORD},
        )
        assert login.status_code == 200, login.text
        assert login.json()["data"]["status"] == "AUTHENTICATED"
        assert "Secure" not in login.headers["set-cookie"]
        reviewer = client.post(
            f"{API_PREFIX}/auth/login",
            headers={"Origin": ORIGIN},
            json={"login_name": "reviewer", "password": DEMO_PASSWORD},
        )
        assert reviewer.json()["data"]["status"] == "MFA_REQUIRED"
        verified = client.post(
            f"{API_PREFIX}/auth/mfa/verify",
            headers={"Origin": ORIGIN},
            json={"code": generate_totp(DEMO_TOTP_SECRET)},
        )
        assert verified.json()["data"]["user"]["roles"] == ["REVIEWER"]
        bootstrap = client.post(f"{API_PREFIX}/auth/session/bootstrap", headers={"Origin": ORIGIN})
        assert bootstrap.status_code == 200, bootstrap.text
        endpoints = [
            "/organizations",
            "/stations",
            "/gateways",
            "/sensors",
            "/batches",
            "/inspections",
            "/alerts",
            "/decision-advice",
            "/feeding-plans",
            "/telemetry/latest",
            "/telemetry-corrections",
            "/metrics",
            "/metric-change-requests",
        ]
        payloads = {path: client.get(f"{API_PREFIX}{path}").json()["data"] for path in endpoints}
        assert payloads["/organizations"][0]["source_type"] == "TEST_GENERATOR"
        assert payloads["/stations"][0]["data_truth"] == "TEST_ONLY"
        assert payloads["/telemetry/latest"][0]["original"]["source_type"] == "TEST_GENERATOR"
        assert payloads["/decision-advice"][0]["evidence"][0]["source_type"] == "TEST_GENERATOR"
        assert client.get(f"{API_PREFIX}/feeding-plans/demo-plan/dispatch").status_code == 404
        assert client.get(f"{API_PREFIX}/audit-logs").status_code == 403
        for optional_path in ("/ingest/messages", "/ingest/rejections"):
            optional = client.get(f"{API_PREFIX}{optional_path}")
            assert optional.status_code == 503, optional.text
            assert optional.json()["error"]["reason_code"] == "ADMIN_CAPABILITY_DISABLED"
