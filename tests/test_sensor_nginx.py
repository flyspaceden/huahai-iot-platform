"""Compile candidate edge/relay configs using isolated, portless Nginx."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "nginx@sha256:73c75df4075c918f91017fdda46ad81e55e5af77ba3a64ca3d5014bd9244fe7f"


@pytest.mark.skipif(
    os.getenv("HUAI_SENSOR_NGINX_TEST") != "1", reason="explicit isolated Nginx container opt-in"
)
def test_edge_and_relay_syntax_with_exact_body_and_download_routes(tmp_path):
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-keyout",
            str(tmp_path / "key.pem"),
            "-out",
            str(tmp_path / "cert.pem"),
        ],
        check=True,
        capture_output=True,
        timeout=20,
    )
    common = (ROOT / "deploy/nginx-admin-http-context.conf.example").read_text()
    routes = (ROOT / "deploy/nginx-admin-route-map.conf.example").read_text()
    for name in ("edge", "relay"):
        vhost = (ROOT / f"deploy/nginx-admin-{name}-vhost.conf.example").read_text()
        vhost = vhost.replace(
            "/etc/letsencrypt/live/iot-admin.huahainongke.com/fullchain.pem", "/qa/cert.pem"
        )
        vhost = vhost.replace("/etc/letsencrypt/live/iot-admin.huahainongke.com/privkey.pem", "/qa/key.pem")
        # The production private interface does not exist in a network-none
        # namespace. Change only this listen address, never the route rules.
        vhost = vhost.replace("listen 172.17.228.115:18081;", "listen 127.0.0.1:18081;")
        path = tmp_path / f"{name}.conf"
        path.write_text("events {}\nhttp {\n" + common + routes + vhost + "\n}\n")
        result = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--entrypoint",
                "nginx",
                "-v",
                f"{tmp_path}:/qa:ro",
                IMAGE,
                "-t",
                "-c",
                f"/qa/{name}.conf",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
