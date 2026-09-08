#!/usr/bin/env python3
"""LOCAL REVIEW CANDIDATE. Stage A only; never transfers certificates or opens ports.

Python >=3.11. Preflight output is a review artifact, not authorization. Apply needs
its exact SHA256, a pinned payload manifest, and an explicit unique UTC batch.
Rollback retains machine-key material in a root-only quarantine, never deletes it.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import pwd
import grp
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import fcntl

ACCOUNT = "huahai-cert-sync"
BASE = Path("/opt/huahai-mqtt-certificate")
ETC = Path("/etc/huahai-mqtt")
RUNTIME = Path("/opt/huahai-iot-platform/.venv/bin/python")
BACKUPS = Path("/var/backups/huahai-cert-sync-stage-a")
HOST_FP = "SHA256:o3806bG6JxFOLpTpC77Z7i4VM5e00ScN+1HTvcjXYoY"
FILES = {"mqtt_certificate_ssh_entry.sh", "mqtt_certificate_receive_wrapper.sh",
         "receive_mqtt_certificate.py", "mqtt_certificate_rotation.py",
         "mqtt_certificate_broker.py", "validate_mqtt_certificate.py"}
DROPIN = Path("/etc/ssh/sshd_config.d/80-huahai-cert-sync.conf")
AUTH = Path("/etc/ssh/authorized_keys/huahai-cert-sync")
SUDO = Path("/etc/sudoers.d/huahai-cert-sync")
KEY = ETC / "private/cert-sync-ed25519"
KNOWN = ETC / "cert-sync-known-hosts"
CONFIG = ETC / "cert-sync-ssh.conf"


def fail(message):
    raise RuntimeError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run(argv):
    # Suppress subprocess stdout/stderr: commands must never leak key material.
    p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=30, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
    if p.returncode:
        fail("command failed: " + Path(argv[0]).name)
    return p.stdout


def trusted(path, allow_link=False):
    """Check original ancestor chain and (for runtime only) fully resolved chain."""
    p = Path(path)
    for item in [p, *p.parents]:
        st = item.lstat()
        if stat.S_ISLNK(st.st_mode):
            if not allow_link:
                fail("symlink rejected: " + str(item))
        elif st.st_uid != 0 or st.st_mode & 0o022:
            fail("unsafe owner/mode: " + str(item))
    if allow_link:
        resolved = p.resolve(strict=True)
        trusted(resolved)


def parent_trusted(path):
    p = Path(path).parent
    while not p.exists():
        if p.is_symlink():
            fail("dangling parent symlink")
        p = p.parent
    trusted(p)


def public_key(path, expected=None):
    # Only PUBLIC-key files may be passed here.
    path = Path(path)
    trusted(path)
    if not path.is_file() or path.stat().st_nlink != 1:
        fail("public key must be a regular single-link file")
    text = path.read_text().strip()
    fields = text.split()
    if len(fields) not in (2, 3) or fields[0] != "ssh-ed25519" or "\n" in text:
        fail("expected one ed25519 public key")
    try:
        blob = base64.b64decode(fields[1], validate=True)
        # OpenSSH wire encoding: string algorithm + string 32-byte public key.
        if blob[:19] != b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" or len(blob) != 51:
            fail("invalid ed25519 public key encoding")
    except ValueError:
        fail("invalid public key encoding")
    fp = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    if expected and fp != expected:
        fail("trusted host fingerprint mismatch")
    return " ".join(fields[:2]), fp


def payload(args):
    data = Path(args.manifest).read_bytes()
    if digest(data) != args.payload_sha:
        fail("payload manifest SHA mismatch")
    manifest = json.loads(data)
    if set(manifest) != FILES:
        fail("payload must contain EXACT six receiver files")
    result = {}
    for name, sha in manifest.items():
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            fail("invalid payload digest")
        path = Path(args.payload_dir) / name
        trusted(path)
        if not path.is_file() or digest(path.read_bytes()) != sha:
            fail("payload file mismatch: " + name)
        result[name] = path.read_bytes()
    return result


def targets(role):
    if role == "iot":
        return [*(BASE / n for n in sorted(FILES)), DROPIN, AUTH, SUDO]
    return [KEY, Path(str(KEY) + ".pub"), KNOWN, CONFIG]


def account_marker(batch):
    if not isinstance(batch, str) or not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", batch):
        fail("invalid account marker batch")
    # GECOS is a colon-delimited passwd field. No colon/newline may be used.
    return "huahai-cert-stage-a-" + batch


def settings(args):
    return {"role": args.role, "batch": args.batch, "payload_sha": args.payload_sha,
            "account_marker": account_marker(args.batch),
            "public_key": public_key(args.public_key, HOST_FP if args.role == "website" else None)[0]}


def preflight(args):
    payload(args)  # Required even on website, pins the coordinated receiver bundle.
    state = {"settings": settings(args), "files": {},
             "machine_id_sha": digest(Path("/etc/machine-id").read_bytes())}
    for p in targets(args.role):
        parent_trusted(p)
        if p.exists() or p.is_symlink():
            fail("stage A never overwrites an existing target: " + str(p))
        state["files"][str(p)] = "ABSENT"
    if args.role == "iot":
        try:
            pwd.getpwnam(ACCOUNT)
        except KeyError:
            pass
        else:
            fail("dedicated account already exists; manual review required")
        try:
            grp.getgrnam(ACCOUNT)
        except KeyError:
            pass
        else:
            fail("dedicated group already exists; manual review required")
        trusted(RUNTIME, allow_link=True)
        if not os.access(RUNTIME, os.X_OK):
            fail("runtime is not executable")
        state["runtime_target"] = str(RUNTIME.resolve())
        state["runtime_sha"] = digest(RUNTIME.resolve().read_bytes())
        for p in [Path("/etc/ssh/sshd_config"), Path("/etc/sudoers")]:
            trusted(p)
            state["files"][str(p)] = digest(p.read_bytes())
        ssh = Path("/etc/ssh/sshd_config").read_text()
        if not re.search(r"(?m)^Include\s+/etc/ssh/sshd_config\.d/\*\.conf\s*$", ssh):
            fail("expected active sshd drop-in Include missing")
        # Pin every existing drop-in; adding Match must not silently change baseline.
        for folder in ("/etc/ssh/sshd_config.d", "/etc/sudoers.d"):
            trusted(folder)
            state[folder + ":members"] = sorted(p.name for p in Path(folder).iterdir())
            for p in sorted(Path(folder).iterdir()):
                trusted(p)
                if p.is_file():
                    state["files"][str(p)] = digest(p.read_bytes())
        run(["/usr/sbin/sshd", "-t"])
        run(["/usr/sbin/visudo", "-c"])
        for binary in ("sudo", "flock", "timeout", "useradd", "usermod"):
            found = shutil.which(binary, path="/usr/sbin:/usr/bin:/sbin:/bin")
            if not found:
                fail("missing tool " + binary)
            trusted(found, allow_link=True)
    state["security_group"] = "SG_PENDING: sg-7xvihusl0n3l1e3fyfj7 TCP22 source172.17.228.114/32; retain Workbench"
    return state


def save_journal(folder, journal):
    path = folder / "journal.json"
    tmp = folder / "journal.next"
    with open(tmp, "x", encoding="utf8") as f:
        os.chmod(tmp, 0o600)
        json.dump(journal, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def ensure_dir(path, mode=0o755):
    missing = []
    p = path
    while not p.exists():
        if p.is_symlink():
            fail("directory symlink")
        missing.append(p)
        p = p.parent
    trusted(p)
    for p in reversed(missing):
        p.mkdir(mode=mode)
        os.chmod(p, mode)  # Explicit mode, independent of caller's restrictive umask.
    trusted(path)


def configs(args, frozen_key=None):
    key = frozen_key if frozen_key is not None else settings(args)["public_key"]
    if args.role == "website":
        return {KNOWN: (f"172.17.228.115 {key}\n".encode(), 0o600),
                CONFIG: (("Host huahai-mqtt-certificate-receiver\n  HostName 172.17.228.115\n  Port 22\n"
                          f"  User {ACCOUNT}\n  IdentityFile {KEY}\n  UserKnownHostsFile {KNOWN}\n"
                          "  GlobalKnownHostsFile /dev/null\n  StrictHostKeyChecking yes\n"
                          "  IdentitiesOnly yes\n  IdentityAgent none\n  ForwardAgent no\n"
                          "  ClearAllForwardings yes\n  RequestTTY no\n  BatchMode yes\n"
                          "  PasswordAuthentication no\n  KbdInteractiveAuthentication no\n"
                          "  PreferredAuthentications publickey\n  HostKeyAlgorithms ssh-ed25519\n"
                          "  ConnectTimeout 10\n").encode(), 0o600)}
    entry = BASE / "mqtt_certificate_ssh_entry.sh"
    wrapper = BASE / "mqtt_certificate_receive_wrapper.sh"
    return {
        # sshd opens authorized keys under the login uid. Public, root-managed 0644
        # is necessary; root-only 0600 would make the forced-command account fail.
        AUTH: (f'from="172.17.228.114/32",restrict,command="{entry}" {key}\n'.encode(), 0o644),
        SUDO: (f'{ACCOUNT} ALL=(root) NOPASSWD: NOSETENV: {wrapper} ""\n'.encode(), 0o440),
        DROPIN: ((f"Match User {ACCOUNT}\n    ForceCommand {entry}\n"
                  f"    AuthorizedKeysFile {AUTH}\n    AuthenticationMethods publickey\n"
                  "    PubkeyAuthentication yes\n"
                  "    PasswordAuthentication no\n    KbdInteractiveAuthentication no\n"
                  "    PermitTTY no\n    DisableForwarding yes\n    AllowAgentForwarding no\n"
                  "    AllowTcpForwarding no\n    AllowStreamLocalForwarding no\n"
                  "    X11Forwarding no\n    PermitTunnel no\n    PermitUserRC no\n"
                  "    MaxSessions 1\nMatch all\n").encode(), 0o644)}


def validate_candidate(args, frozen_key=None):
    """Validate in temporary files BEFORE system mutation; never guess placement.

    In particular an early Include containing Match may invalidate later globals.
    Such a candidate is intentionally rejected pending separate layout review.
    """
    if args.role != "iot":
        return
    with tempfile.TemporaryDirectory(prefix="huahai-stage-a-check-") as tmp:
        tmp = Path(tmp)
        drops = tmp / "sshd_config.d"
        drops.mkdir()
        for source in Path("/etc/ssh/sshd_config.d").iterdir():
            if source.is_file():
                (drops / source.name).write_bytes(source.read_bytes())
        (drops / DROPIN.name).write_bytes(configs(args, frozen_key)[DROPIN][0])
        main = tmp / "sshd_config"
        content = Path("/etc/ssh/sshd_config").read_text()
        main.write_text(content.replace("/etc/ssh/sshd_config.d/*.conf", str(drops / "*.conf")))
        sudo = tmp / "sudoers-candidate"
        sudo.write_bytes(configs(args, frozen_key)[SUDO][0])
        run(["/usr/sbin/visudo", "-cf", str(sudo)])
        run(["/usr/sbin/sshd", "-t", "-f", str(main)])
        for addr in ("172.17.228.114", "47.96.60.1", "118.31.243.1"):
            context = f"user=root,host=huahai-iot,addr={addr},laddr=172.17.228.115,lport=22"
            before = run(["/usr/sbin/sshd", "-T", "-C", context])
            after = run(["/usr/sbin/sshd", "-T", "-f", str(main), "-C", context])
            if before != after:
                fail("candidate changes root/Workbench effective SSH settings")
        validate_effective(main)


def validate_effective(config=None):
    cmd = ["/usr/sbin/sshd", "-T"]
    if config is not None:
        cmd += ["-f", str(config)]
    cmd += ["-C", f"user={ACCOUNT},host=huahai-iot,addr=172.17.228.114,laddr=172.17.228.115,lport=22"]
    parsed = dict(line.split(" ", 1) for line in run(cmd).decode().splitlines() if " " in line)
    expected = {"forcecommand": str(BASE / "mqtt_certificate_ssh_entry.sh"),
                    "authorizedkeysfile": str(AUTH), "authenticationmethods": "publickey",
                    "pubkeyauthentication": "yes",
                    "passwordauthentication": "no", "kbdinteractiveauthentication": "no",
                    "permittty": "no", "disableforwarding": "yes", "allowagentforwarding": "no",
                    "allowtcpforwarding": "no", "allowstreamlocalforwarding": "no", "x11forwarding": "no",
                    "permittunnel": "no", "permituserrc": "no", "maxsessions": "1"}
    if any(parsed.get(k) != v for k, v in expected.items()):
        fail("dedicated-account effective SSH restrictions mismatch")


def rollback(folder):
    trusted(folder)
    journal = json.loads((folder / "journal.json").read_text())
    if journal.get("role") not in ("iot", "website"):
        fail("invalid rollback role")
    allowed = {str(p) for p in targets(journal["role"])}
    errors = []
    # Disable first, even when a later validation detects drift.
    if journal.get("account_attempted"):
        try:
            account = pwd.getpwnam(ACCOUNT)
            if (not journal.get("account_marker") or account.pw_gecos != journal["account_marker"]
                    or (journal.get("account_uid") is not None and account.pw_uid != journal["account_uid"])):
                fail("account ownership marker drift; refusing to disable")
            run(["/usr/sbin/usermod", "-L", "-s", "/usr/sbin/nologin", ACCOUNT])
        except KeyError:
            pass
        except Exception:
            errors.append("account disable failed")
    q = folder / "quarantine"
    ensure_dir(q, 0o700)
    for record in reversed(journal["created"]):
        p = Path(record["path"])
        try:
            if str(p) not in allowed:
                fail("journal path outside allowlist")
            if not p.exists() and not p.is_symlink():
                continue
            trusted(p)
            if record.get("sha") is None or digest(p.read_bytes()) != record["sha"]:
                fail("created file drift; manual review required")
            dest = q / str(p).lstrip("/")
            ensure_dir(dest.parent, 0o700)
            if dest.exists():
                fail("quarantine target exists")
            os.rename(p, dest)
        except Exception as e:
            errors.append(str(e))
    if journal["role"] == "iot":
        try:
            run(["/usr/sbin/sshd", "-t"])
            run(["/usr/sbin/visudo", "-c"])
            run(["/usr/bin/systemctl", "reload", "ssh"])
        except Exception:
            errors.append("rollback config validation/reload failed")
    journal["status"] = "ROLLBACK_FAILED" if errors else "ROLLED_BACK_PRESERVED"
    journal["errors"] = errors
    save_journal(folder, journal)
    if errors:
        fail("rollback incomplete; inspect root-only journal")


def apply(args):
    reviewed = Path(args.preflight).read_bytes()
    if digest(reviewed) != args.preflight_sha:
        fail("reviewed preflight SHA mismatch")
    current = preflight(args)
    if json.loads(reviewed) != current:
        fail("preflight drift")
    frozen_key = current["settings"]["public_key"]
    validate_candidate(args, frozen_key)
    folder = BACKUPS / args.batch
    ensure_dir(BACKUPS, 0o700)
    folder.mkdir(mode=0o700)  # Fails on reuse; never overwrite a previous batch.
    journal = {"role": args.role, "created": [], "status": "PREPARED", "account_attempted": False,
               "account_marker": current["settings"]["account_marker"], "account_uid": None}
    save_journal(folder, journal)
    (folder / "preflight.json").write_bytes(reviewed)
    os.chmod(folder / "preflight.json", 0o600)
    baseline = folder / "baseline"
    ensure_dir(baseline, 0o700)
    for path, sha in current["files"].items():
        if sha == "ABSENT":
            continue
        source = Path(path)
        dest = baseline / str(source).lstrip("/")
        ensure_dir(dest.parent, 0o700)
        data = source.read_bytes()
        if digest(data) != sha:
            fail("baseline changed during backup")
        with open(dest, "xb") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if digest(dest.read_bytes()) != sha:
            fail("baseline backup validation failed")

    def write(path, data, mode):
        ensure_dir(path.parent, 0o700 if path.parent == KEY.parent else 0o755)
        record = {"path": str(path), "sha": digest(data)}
        journal["created"].append(record)
        save_journal(folder, journal)  # Durable intent BEFORE creation.
        with open(path, "xb") as f:
            os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())

    try:
        if args.role == "iot":
            for name, data in payload(args).items():
                write(BASE / name, data, 0o755 if name.endswith(".sh") else 0o644)
            journal["account_attempted"] = True
            save_journal(folder, journal)
            run(["/usr/sbin/useradd", "--system", "--user-group", "--no-create-home", "--home-dir", "/nonexistent",
                 "--shell", "/bin/sh", "--password", "!", "--comment", journal["account_marker"], ACCOUNT])
            account = pwd.getpwnam(ACCOUNT)
            if account.pw_gecos != journal["account_marker"]:
                fail("created account marker mismatch")
            journal["account_uid"] = account.pw_uid
            save_journal(folder, journal)
            primary = grp.getgrnam(ACCOUNT)
            if account.pw_gid != primary.gr_gid or set(os.getgrouplist(ACCOUNT, primary.gr_gid)) != {primary.gr_gid}:
                fail("dedicated account has unexpected group membership")
            run(["/usr/sbin/usermod", "-L", ACCOUNT])
        else:
            ensure_dir(KEY.parent, 0o700)
            if stat.S_IMODE(KEY.parent.stat().st_mode) != 0o700:
                fail("private directory must be 0700")
            for p in [KEY, Path(str(KEY) + ".pub")]:
                journal["created"].append({"path": str(p), "sha": None})
            save_journal(folder, journal)
            run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", ACCOUNT, "-f", str(KEY)])
            os.chmod(KEY, 0o600)
            for record in journal["created"]:
                record["sha"] = digest(Path(record["path"]).read_bytes())
            save_journal(folder, journal)
        for p, (data, mode) in configs(args, frozen_key).items():
            write(p, data, mode)
        if args.role == "iot":
            run(["/usr/sbin/visudo", "-cf", str(SUDO)])
            run(["/usr/sbin/sshd", "-t"])
            validate_effective()
            run(["/usr/bin/systemctl", "reload", "ssh"])
        journal["status"] = "STAGE_A_ONLY_SG_PENDING"
        save_journal(folder, journal)
    except BaseException:
        rollback(folder)  # An incomplete rollback raises; never prints success.
        raise
    print("STAGE_A_ONLY; SG_PENDING; no certificate transfer, services or network changes")


def main():
    if sys.version_info < (3, 11):
        fail("Python 3.11 or newer required")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["preflight", "apply", "rollback"])
    p.add_argument("--role", choices=["iot", "website"], required=True)
    p.add_argument("--batch", required=True)
    p.add_argument("--manifest")
    p.add_argument("--payload-dir")
    p.add_argument("--payload-sha")
    p.add_argument("--public-key", help="PUBLIC key only: website sender key on IoT; trusted IoT host key on website")
    p.add_argument("--preflight")
    p.add_argument("--preflight-sha")
    args = p.parse_args()
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", args.batch):
        fail("invalid explicit UTC batch")
    if os.geteuid() != 0:
        fail("run with root privileges on the intended host")
    os.umask(0o077)
    if args.mode != "preflight":
        lock_path = Path("/run/huahai-cert-sync-stage-a.lock")
        parent_trusted(lock_path)
        if lock_path.exists() or lock_path.is_symlink():
            trusted(lock_path)
        lock = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if args.mode == "rollback":
        rollback(BACKUPS / args.batch)
    else:
        if not all([args.manifest, args.payload_dir, args.payload_sha, args.public_key]):
            fail("manifest, payload dir/SHA and public key required")
        if args.mode == "preflight":
            print(json.dumps(preflight(args), sort_keys=True, indent=2))
        else:
            if not args.preflight or not args.preflight_sha:
                fail("reviewed preflight file/SHA required")
            apply(args)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        sys.exit(1)
