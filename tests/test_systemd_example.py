from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNIT = (ROOT / "deploy" / "huahai-iot.service.example").read_text(
    encoding="utf-8"
)


def test_systemd_example_runs_nonroot_with_restart_and_sandbox() -> None:
    assert "User=huahai-iot" in UNIT
    assert "ExecStart=/opt/huahai-iot-platform/.venv/bin/huahai-iot serve" in UNIT
    assert "EnvironmentFile=/opt/huahai-iot-platform/deploy/.env" in UNIT
    assert "Restart=on-failure" in UNIT
    assert "NoNewPrivileges=true" in UNIT
    assert "ProtectSystem=strict" in UNIT
    assert "ProtectProc=invisible" in UNIT
    assert "RestrictNamespaces=true" in UNIT
    assert "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6" in UNIT
    assert "CapabilityBoundingSet=" in UNIT
    assert "WantedBy=multi-user.target" in UNIT
