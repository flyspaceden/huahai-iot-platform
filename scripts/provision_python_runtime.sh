#!/usr/bin/env bash
set -Eeuo pipefail

umask 077

PROJECT_ROOT="${PROJECT_ROOT:-/opt/huahai-iot-platform}"
IMPORT_ROOT="${IMPORT_ROOT:-/data/import/python-runtime-20260831}"
PYTHON_ARCHIVE="$IMPORT_ROOT/cpython-3.12.14-amd64.tar.gz"
WHEELHOUSE_ARCHIVE="$IMPORT_ROOT/runtime-wheelhouse-cp312-amd64.tar.gz"
WHEELHOUSE_DIR="$IMPORT_ROOT/wheelhouse"
PYTHON_ROOT="${PYTHON_ROOT:-/opt/huahai-python-3.12.14}"
VENV_ROOT="$PROJECT_ROOT/.venv"
LOCK_FILE="$PROJECT_ROOT/deploy/requirements-runtime.lock"
CONFIRMATION="${CONFIRM_PYTHON_RUNTIME_INSTALL:-}"

PYTHON_SHA256="7ce4a71285d913955a76053cc7605ea96da8ecada54dba9cf395245961816421"
WHEELHOUSE_SHA256="b0dcaf180694f547d0f7808a9e0a54d43e1782288dcbd32dab8b88c3302134b9"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

require_preconditions() {
  [[ "$CONFIRMATION" == "INSTALL_OFFLINE_PYTHON_3_12" ]] ||
    die "set CONFIRM_PYTHON_RUNTIME_INSTALL=INSTALL_OFFLINE_PYTHON_3_12"
  [[ "${EUID:-$(id -u)}" -eq 0 ]] || die "run as root"
  [[ -r /etc/os-release ]] || die "missing /etc/os-release"
  # shellcheck disable=SC1091
  . /etc/os-release
  [[ "${ID:-}" == "ubuntu" && "${VERSION_ID:-}" == "22.04" ]] ||
    die "expected Ubuntu 22.04"
  [[ "$(dpkg --print-architecture)" == "amd64" ]] || die "expected amd64"
  [[ -d "$PROJECT_ROOT" && -f "$PROJECT_ROOT/pyproject.toml" ]] || die "project is missing"
  [[ -f "$LOCK_FILE" ]] || die "runtime lock file is missing"
  [[ -f "$PYTHON_ARCHIVE" && -f "$WHEELHOUSE_ARCHIVE" ]] || die "runtime archives are missing"
  [[ ! -e "$PYTHON_ROOT" ]] || die "Python runtime target already exists"
  [[ ! -e "$VENV_ROOT" ]] || die "virtualenv target already exists"
  [[ ! -e "$WHEELHOUSE_DIR" ]] || die "wheelhouse target already exists"
}

verify_archives() {
  [[ "$(sha256sum "$PYTHON_ARCHIVE" | awk '{print $1}')" == "$PYTHON_SHA256" ]] ||
    die "Python archive checksum mismatch"
  [[ "$(sha256sum "$WHEELHOUSE_ARCHIVE" | awk '{print $1}')" == "$WHEELHOUSE_SHA256" ]] ||
    die "wheelhouse archive checksum mismatch"

  python3 - "$PYTHON_ARCHIVE" "$WHEELHOUSE_ARCHIVE" <<'PY'
import pathlib
import sys
import tarfile

for archive_path, prefix in ((sys.argv[1], "python/"), (sys.argv[2], "wheelhouse/")):
    with tarfile.open(archive_path, "r:gz") as archive:
        names = archive.getnames()
    if not names:
        raise SystemExit("empty archive")
    for name in names:
        member = pathlib.PurePosixPath(name)
        if member.is_absolute() or ".." in member.parts:
            raise SystemExit(f"unsafe archive member: {name}")
    if not all(name == prefix.rstrip("/") or name.startswith(prefix) for name in names):
        raise SystemExit(f"unexpected archive root: {archive_path}")
PY
}

extract_runtime() {
  local python_stage="${PYTHON_ROOT}.new.$$"
  local wheel_stage="${WHEELHOUSE_DIR}.new.$$"

  cleanup_stages() {
    if [[ -d "$python_stage" ]]; then
      find "$python_stage" -depth -delete
    fi
    if [[ -d "$wheel_stage" ]]; then
      find "$wheel_stage" -depth -delete
    fi
  }
  trap cleanup_stages ERR

  install -d -o root -g root -m 0755 "$python_stage" "$wheel_stage"
  tar -xzf "$PYTHON_ARCHIVE" -C "$python_stage"
  [[ -x "$python_stage/python/bin/python3.12" ]] || die "Python binary missing after extraction"
  mv "$python_stage/python" "$PYTHON_ROOT"
  rmdir "$python_stage"
  find "$PYTHON_ROOT" -type d -exec chmod 0555 {} +
  find "$PYTHON_ROOT" -type f -perm /u=x -exec chmod 0555 {} +
  find "$PYTHON_ROOT" -type f ! -perm /u=x -exec chmod 0444 {} +

  tar -xzf "$WHEELHOUSE_ARCHIVE" -C "$wheel_stage" --strip-components=1
  [[ -f "$wheel_stage/SHA256SUMS" ]] || die "wheel checksum manifest missing"
  (cd "$wheel_stage" && sha256sum --check SHA256SUMS >/dev/null)
  [[ "$(find "$wheel_stage" -maxdepth 1 -type f -name '*.whl' | wc -l)" -eq 28 ]] ||
    die "unexpected wheel count"
  mv "$wheel_stage" "$WHEELHOUSE_DIR"

  trap - ERR
}

install_application() {
  "$PYTHON_ROOT/bin/python3.12" -m venv "$VENV_ROOT"
  "$VENV_ROOT/bin/python" -m pip install \
    --disable-pip-version-check --no-index --find-links "$WHEELHOUSE_DIR" \
    --requirement "$LOCK_FILE"
  "$VENV_ROOT/bin/python" -m pip install \
    --disable-pip-version-check --no-index --no-deps --no-build-isolation \
    --editable "$PROJECT_ROOT"
  "$VENV_ROOT/bin/python" -m pip check
  "$VENV_ROOT/bin/python" - <<'PY'
import fastapi
import argon2
import psycopg
import pydantic
import uvicorn
import huahai_iot
from importlib.metadata import version

assert fastapi.__version__ == "0.141.1"
assert version("argon2-cffi") == "23.1.0"
assert psycopg.__version__ == "3.3.4"
assert pydantic.__version__ == "2.13.5"
assert uvicorn.__version__ == "0.52.4"
assert huahai_iot.__name__ == "huahai_iot"
PY
  "$VENV_ROOT/bin/huahai-iot" --help >/dev/null
  [[ "$($VENV_ROOT/bin/python -c 'import platform; print(platform.machine())')" == "x86_64" ]] ||
    die "installed Python runtime is not x86_64"
  find "$VENV_ROOT" -type d -exec chmod 0755 {} +
  find "$VENV_ROOT" -type f -perm /u=x -exec chmod 0755 {} +
  find "$VENV_ROOT" -type f ! -perm /u=x -exec chmod 0644 {} +
}

require_preconditions
verify_archives
extract_runtime
install_application
printf 'HUAI_OFFLINE_PYTHON_RUNTIME_INSTALLED\n'
