"""Approved website-host 8883 proxy/firewall step; security group is separate."""

import fcntl
import hashlib
import json
import os
import socket
import ssl
import subprocess
from pathlib import Path

TARGET = Path("/www/server/panel/vhost/nginx/tcp/huahai-mqtt-public-8883.conf")
BACKUP = Path("/data/backups/huahai-mqtt-public-20260914")
CONFIG = b"""# Huahai MQTT TLS passthrough; TLS terminates on IoT ECS.
limit_conn_zone $binary_remote_addr zone=huahai_mqtt_per_ip:1m;
limit_conn_zone $server_port zone=huahai_mqtt_total:1m;
server {
    listen 8883;
    proxy_pass 172.17.228.115:8883;
    proxy_connect_timeout 5s;
    proxy_timeout 140s;
    proxy_socket_keepalive on;
    limit_conn huahai_mqtt_per_ip 8;
    limit_conn huahai_mqtt_total 24;
    proxy_upload_rate 8k;
    proxy_download_rate 8k;
}
"""


def run(args):
    result = subprocess.run(args, capture_output=True, timeout=30)
    if result.returncode:
        raise RuntimeError("COMMAND_FAILED:" + Path(args[0]).name)
    return result.stdout.decode()


def tls(host):
    with (
        socket.create_connection((host, 8883), timeout=10) as sock,
        ssl.create_default_context().wrap_socket(sock, server_hostname="iot-admin.huahainongke.com") as conn,
    ):
        return hashlib.sha256(conn.getpeercert(binary_form=True)).hexdigest()


def save(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def main():
    assert os.geteuid() == 0
    os.umask(0o077)
    network = json.loads(run(["ip", "-json", "address", "show"]))
    assert any(a.get("local") == "172.17.228.114" for n in network for a in n.get("addr_info", []))
    lock = os.open("/run/huahai-mqtt-public-release.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert not os.path.lexists(TARGET) and not BACKUP.exists()
    assert not run(["ss", "-H", "-lnt", "sport = :8883"]).strip()
    for flags in ([], ["--permanent"]):
        r = subprocess.run(
            ["firewall-cmd", "--zone=public", *flags, "--query-port=8883/tcp"], capture_output=True
        )
        assert r.returncode == 1 and r.stdout.strip() == b"no"
    assert run(["firewall-cmd", "--get-zone-of-interface=eth0"]).strip() == "public"
    fingerprint = tls("172.17.228.115")
    old = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in TARGET.parent.glob("*.conf")}
    BACKUP.mkdir(mode=0o700)
    save(
        BACKUP / "before.json",
        json.dumps({"tcp_config_hashes": old, "private_fingerprint": fingerprint}).encode(),
    )
    runtime = permanent = created = False
    try:
        save(TARGET, CONFIG)
        created = True
        os.chmod(TARGET, 0o644)
        run(["/www/server/nginx/sbin/nginx", "-t"])
        assert all(hashlib.sha256((TARGET.parent / n).read_bytes()).hexdigest() == h for n, h in old.items())
        run(["/www/server/nginx/sbin/nginx", "-s", "reload"])
        run(["firewall-cmd", "--zone=public", "--add-port=8883/tcp"])
        runtime = True
        run(["firewall-cmd", "--permanent", "--zone=public", "--add-port=8883/tcp"])
        permanent = True
        assert tls("127.0.0.1") == fingerprint
        answer = {
            "status": "HOST_MQTT_8883_READY",
            "fingerprint_sha256": fingerprint,
            "security_group_changed": False,
            "device_enabled_changed": False,
        }
        save(BACKUP / "verified.json", json.dumps(answer).encode())
        print(json.dumps(answer))
    except Exception:
        if runtime:
            run(["firewall-cmd", "--zone=public", "--remove-port=8883/tcp"])
        if permanent:
            run(["firewall-cmd", "--permanent", "--zone=public", "--remove-port=8883/tcp"])
        if created:
            os.replace(TARGET, BACKUP / "failed-candidate.conf")
            run(["/www/server/nginx/sbin/nginx", "-t"])
            run(["/www/server/nginx/sbin/nginx", "-s", "reload"])
        raise


if __name__ == "__main__":
    main()
