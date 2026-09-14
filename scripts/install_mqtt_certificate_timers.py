"""Install fixed certificate maintenance units; no port, key or account changes."""

import argparse
import hashlib
import io
import json
import os
import stat
import subprocess
import tarfile
from contextlib import suppress
from pathlib import Path

NAMES = (
    "huahai-mqtt-certificate-sync.service",
    "huahai-mqtt-certificate-sync.timer",
    "huahai-mqtt-certificate-check.service",
    "huahai-mqtt-certificate-check.timer",
    "huahai-mqtt-certificate-alert@.service",
    "certbot-mqtt-deploy-hook.sh",
)
EXPECTED = {
    "website": {
        "send_mqtt_certificate.py": "f74a8a44f10615ae5ab9bc7087de0bfa94aa6e2f97a925575c76bd47dea75cbc"
    },
    "iot": {
        "receive_mqtt_certificate.py": "cae32f01dc77f669f865ccd18bfd9d448f23c8a8676094478af9ca79b6cd3d39",
        "mqtt_certificate_broker.py": "10c3865ce221fe5396e2a1800746e70793da37849dc040c9380db816d95eff3d",
        "mqtt_certificate_rotation.py": "effa36efcb8b1d3981755ddd9088b7281d1661eea9ccbf625726a6d5df65ea5f",
    },
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(args):
    r = subprocess.run(args, capture_output=True, timeout=190)
    if r.returncode:
        raise RuntimeError("CERT_TIMER_COMMAND_FAILED:" + Path(args[0]).name)
    return r.stdout.decode()


def bundle(output):
    root = Path(__file__).resolve().parents[1]
    files = {name: (root / "deploy/mqtt" / name).read_bytes() for name in NAMES}
    files["check_mqtt_certificate_delivery.py"] = (
        root / "scripts/check_mqtt_certificate_delivery.py"
    ).read_bytes()
    files["installer.py"] = Path(__file__).read_bytes()
    files["manifest.json"] = json.dumps({n: sha(b) for n, b in files.items()}, sort_keys=True).encode()
    with tarfile.open(output, "x:gz") as archive:
        for name, data in sorted(files.items()):
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o600
            archive.addfile(member, io.BytesIO(data))
    print(
        json.dumps(
            {"path": output, "sha256": sha(Path(output).read_bytes()), "bytes": Path(output).stat().st_size}
        )
    )


def install(side, package):
    if os.geteuid() != 0:
        raise RuntimeError("ROOT_REQUIRED")
    address = "172.17.228.114" if side == "website" else "172.17.228.115"
    network = json.loads(run(["ip", "-json", "address", "show"]))
    if not any(a.get("local") == address for n in network for a in n.get("addr_info", [])):
        raise RuntimeError("WRONG_HOST")
    for name, expected in EXPECTED[side].items():
        p = Path("/opt/huahai-mqtt-certificate") / name
        if not p.is_file() or p.is_symlink() or sha(p.read_bytes()) != expected:
            raise RuntimeError("CERT_SOURCE_DRIFT")
    with tarfile.open(package, "r:gz") as archive:
        members = archive.getmembers()
        allowed = set(NAMES) | {"check_mqtt_certificate_delivery.py", "installer.py", "manifest.json"}
        if (
            len(members) != len(allowed)
            or {m.name for m in members} != allowed
            or any(not m.isfile() for m in members)
        ):
            raise RuntimeError("PACKAGE_MEMBERS")
        files = {m.name: archive.extractfile(m).read() for m in members}
    manifest = json.loads(files["manifest.json"])
    if set(manifest) != allowed - {"manifest.json"} or any(sha(files[n]) != h for n, h in manifest.items()):
        raise RuntimeError("PACKAGE_HASHES")
    task = "sync" if side == "website" else "check"
    service = "huahai-mqtt-certificate-" + task + ".service"
    timer = "huahai-mqtt-certificate-" + task + ".timer"
    targets = {
        Path("/etc/systemd/system") / name: (files[name], 0o644)
        for name in (service, timer, "huahai-mqtt-certificate-alert@.service")
    }
    lockname = "sync" if side == "website" else "receiver"
    tmpfile = Path("/etc/tmpfiles.d/huahai-mqtt-certificate-" + side + ".conf")
    targets[tmpfile] = (
        ("f /run/huahai-mqtt-certificate-" + lockname + ".lock 0600 root root -\n").encode(),
        0o644,
    )
    if side == "website":
        targets[Path("/etc/letsencrypt/renewal-hooks/deploy/huahai-mqtt-certificate-sync.sh")] = (
            files["certbot-mqtt-deploy-hook.sh"],
            0o700,
        )
    else:
        targets[Path("/opt/huahai-mqtt-certificate/check_mqtt_certificate_delivery.py")] = (
            files["check_mqtt_certificate_delivery.py"],
            0o600,
        )
    # Reject differing existing files before writing anything.
    for p, (data, mode) in targets.items():
        if os.path.lexists(p):
            info = p.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != 0
                or p.read_bytes() != data
                or stat.S_IMODE(info.st_mode) != mode
            ):
                raise RuntimeError("EXISTING_TIMER_FILE_DIFFERS:" + p.name)
    backup = Path("/data/backups/huahai-mqtt-cert-timers-20260914-" + side)
    backup.mkdir(mode=0o700)
    os.umask(0o077)
    for p, (data, mode) in targets.items():
        if p.exists():
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(p, mode)
    run(["systemd-tmpfiles", "--create", str(tmpfile)])
    run(["systemd-analyze", "verify", "/etc/systemd/system/" + service, "/etc/systemd/system/" + timer])
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "start", service])
    result = run(["systemctl", "show", service, "-p", "Result", "--value"]).strip()
    status = run(["systemctl", "show", service, "-p", "ExecMainStatus", "--value"]).strip()
    if result != "success" or status != "0":
        raise RuntimeError("CERT_TIMER_FIRST_RUN_FAILED")
    log = run(["journalctl", "-u", service, "--since", "-2 minutes", "--no-pager", "-o", "cat"])
    replies = []
    for line in log.splitlines():
        if line.startswith("{"):
            with suppress(ValueError):
                replies.append(json.loads(line))
    if not replies or replies[-1].get("status") != "VERIFIED":
        raise RuntimeError("CERT_TIMER_VERIFIED_REPLY_MISSING")
    run(["systemctl", "enable", "--now", timer])
    if run(["systemctl", "is-active", timer]).strip() != "active":
        raise RuntimeError("CERT_TIMER_NOT_ACTIVE")
    answer = {
        "status": "CERTIFICATE_TIMER_VERIFIED",
        "side": side,
        "timer": timer,
        "fingerprint_sha256": replies[-1]["fingerprint_sha256"],
        "public_port_changed": False,
    }
    with (backup / "verified.json").open("x") as stream:
        json.dump(answer, stream)
    print(json.dumps(answer))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build")
    parser.add_argument("--side", choices=["website", "iot"])
    parser.add_argument("--package")
    args = parser.parse_args()
    if args.build:
        bundle(args.build)
    elif args.side and args.package:
        install(args.side, args.package)
    else:
        parser.error("build or side/package required")
