#!/usr/bin/env bash
set -Eeuo pipefail

umask 077

PROJECT_ROOT="${PROJECT_ROOT:-/opt/huahai-iot-platform}"
COMPOSE_FILE="$PROJECT_ROOT/deploy/docker-compose.yml"
ENV_FILE="$PROJECT_ROOT/deploy/.env"
DATA_MOUNT="${DATA_MOUNT:-/data}"
SECRET_DIR="${SECRET_DIR:-/opt/huahai-iot/secrets}"
CONTAINER_SECRET_DIR="${CONTAINER_SECRET_DIR:-/opt/huahai-iot/container-secrets}"
EXPECTED_DATA_DEVICE="${EXPECTED_DATA_DEVICE:-/dev/vdb}"
HEALTH_TIMEOUT_SECONDS="${HEALTH_TIMEOUT_SECONDS:-360}"
ALLOW_IMAGE_PULL="${ALLOW_IMAGE_PULL:-0}"
EXPECTED_IMAGE_ARCH="${EXPECTED_IMAGE_ARCH:-amd64}"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

require_root() {
  [[ "${EUID:-$(id -u)}" -eq 0 ]] || die "run as root"
}

verify_host() {
  [[ -r /etc/os-release ]] || die "missing /etc/os-release"
  # shellcheck disable=SC1091
  . /etc/os-release
  [[ "${ID:-}" == "ubuntu" ]] || die "expected Ubuntu"
  [[ "${VERSION_ID:-}" == "22.04" ]] || die "expected Ubuntu 22.04"
  [[ "$(dpkg --print-architecture)" == "amd64" ]] || die "expected amd64"

  [[ -d "$PROJECT_ROOT" ]] || die "project not found at $PROJECT_ROOT"
  [[ -f "$COMPOSE_FILE" ]] || die "missing compose file"
  [[ -f "$PROJECT_ROOT/deploy/.env.example" ]] || die "missing env example"

  [[ "$(findmnt -rn -o FSTYPE "$DATA_MOUNT")" == "ext4" ]] ||
    die "$DATA_MOUNT is not an ext4 mount"
  mounted_source="$(findmnt -rn -o SOURCE "$DATA_MOUNT")"
  mounted_source="$(readlink -f "$mounted_source")"
  [[ "$mounted_source" == "$EXPECTED_DATA_DEVICE" ]] ||
    die "$DATA_MOUNT is mounted from $mounted_source, expected $EXPECTED_DATA_DEVICE"
  mount_uuid="$(findmnt -rn -o UUID "$DATA_MOUNT")"
  [[ -n "$mount_uuid" ]] || die "mounted filesystem has no UUID"
  grep -Fq "UUID=$mount_uuid $DATA_MOUNT ext4 " /etc/fstab ||
    die "$DATA_MOUNT UUID is not persisted in /etc/fstab"
}

install_docker() {
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    printf 'Docker and Compose are already installed; leaving packages unchanged.\n'
    return
  fi

  conflicting_packages=(
    docker.io docker-compose docker-compose-v2 docker-doc docker-buildx
    podman-docker containerd runc
  )
  installed_conflicts=()
  for package in "${conflicting_packages[@]}"; do
    if dpkg-query -W -f='${db:Status-Abbrev}' "$package" 2>/dev/null | grep -q '^ii '; then
      installed_conflicts+=("$package")
    fi
  done
  ((${#installed_conflicts[@]} == 0)) ||
    die "conflicting packages are installed: ${installed_conflicts[*]}"

  export DEBIAN_FRONTEND=noninteractive
  apt-get update
  apt-get install -y --no-install-recommends ca-certificates curl
  install -d -m 0755 /etc/apt/keyrings
  curl --fail --silent --show-error --location \
    https://download.docker.com/linux/ubuntu/gpg \
    --output /etc/apt/keyrings/docker.asc
  chmod 0644 /etc/apt/keyrings/docker.asc

  ubuntu_codename="${UBUNTU_CODENAME:-${VERSION_CODENAME:-}}"
  [[ -n "$ubuntu_codename" ]] || die "unable to determine Ubuntu codename"
  cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $ubuntu_codename
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF

  apt-get update
  apt-get install -y --no-install-recommends \
    docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  systemctl enable --now docker.service containerd.service
  docker version
  docker compose version
}

create_secret_if_missing() {
  local path="$1"
  local prefix="$2"
  local random_bytes="$3"

  if [[ -s "$path" ]]; then
    chmod 0600 "$path"
    return
  fi
  [[ ! -e "$path" ]] || die "secret exists but is empty: $path"
  printf '%s%s' "$prefix" "$(openssl rand -hex "$random_bytes")" > "$path"
  chmod 0600 "$path"
}

prepare_directories_and_secrets() {
  install -d -o 999 -g 999 -m 0700 /data/postgresql
  install -d -o root -g root -m 0750 /data/tdengine/data /data/tdengine/log
  install -d -o root -g root -m 0700 /data/backups/postgresql /data/backups/tdengine
  install -d -o root -g root -m 0700 "$SECRET_DIR"
  install -d -o root -g root -m 0700 "$CONTAINER_SECRET_DIR"

  create_secret_if_missing "$SECRET_DIR/postgres_superuser_password" "Pg1!" 32
  create_secret_if_missing "$SECRET_DIR/postgres_runtime_password" "Rt1!" 24
  create_secret_if_missing "$SECRET_DIR/tdengine_root_password" "Aa1!" 22
  create_secret_if_missing "$SECRET_DIR/test_ingest_token" "Ti1!" 24

  # Canonical secrets remain root-only. PostgreSQL runs as UID/GID 999 and
  # receives dedicated copies whose parent directory is still root-only on the
  # host. This avoids group/world-readable canonical secrets and avoids running
  # the database container as root.
  install -o 999 -g 999 -m 0400 \
    "$SECRET_DIR/postgres_superuser_password" \
    "$CONTAINER_SECRET_DIR/postgres_superuser_password"
  install -o 999 -g 999 -m 0400 \
    "$SECRET_DIR/postgres_runtime_password" \
    "$CONTAINER_SECRET_DIR/postgres_runtime_password"

  if [[ ! -e "$ENV_FILE" ]]; then
    cp "$PROJECT_ROOT/deploy/.env.example" "$ENV_FILE"
  fi
  chmod 0600 "$ENV_FILE"
  chmod 0755 "$PROJECT_ROOT/sql/postgresql/003_create_runtime_role.sh"
}

validate_compose() {
  rendered="$(mktemp /tmp/huahai-compose.XXXXXX.json)"
  trap 'rm -f -- "${rendered:-}"' EXIT
  docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" config --format json > "$rendered"
  python3 - "$rendered" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as stream:
    compose = json.load(stream)

services = compose.get("services") or {}
expected = {
    "postgres": {("127.0.0.1", 5432, "5432", "tcp")},
    "tdengine": {
        ("127.0.0.1", 6030, "6030", "tcp"),
        ("127.0.0.1", 6041, "6041", "tcp"),
    },
}

for service_name, expected_ports in expected.items():
    service = services.get(service_name)
    if not service:
        raise SystemExit(f"missing compose service: {service_name}")
    image = str(service.get("image") or "")
    if not image or image.endswith(":latest"):
        raise SystemExit(f"service {service_name} does not use a fixed image")
    if service.get("platform") != "linux/amd64":
        raise SystemExit(f"service {service_name} is not pinned to linux/amd64")
    actual_ports = {
        (
            str(item.get("host_ip") or ""),
            int(item.get("target")),
            str(item.get("published")),
            str(item.get("protocol") or "tcp"),
        )
        for item in (service.get("ports") or [])
    }
    if actual_ports != expected_ports:
        raise SystemExit(
            f"unsafe or unexpected ports for {service_name}: {sorted(actual_ports)!r}"
        )
PY
}

ensure_fixed_images_available() {
  local image
  local architecture
  local -a missing_images=()

  mapfile -t compose_images < <(
    docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" config --images |
      LC_ALL=C sort -u
  )
  ((${#compose_images[@]} > 0)) || die "compose declares no images"

  for image in "${compose_images[@]}"; do
    [[ "$image" != *:latest ]] || die "floating image is forbidden: $image"
    if ! docker image inspect "$image" >/dev/null 2>&1; then
      missing_images+=("$image")
      continue
    fi
    architecture="$(docker image inspect "$image" --format '{{.Architecture}}')"
    if [[ "$architecture" != "$EXPECTED_IMAGE_ARCH" ]]; then
      missing_images+=("$image (architecture=$architecture)")
    fi
  done

  if ((${#missing_images[@]} == 0)); then
    printf 'All fixed database images are already present locally; registry pull skipped.\n'
    return
  fi

  [[ "$ALLOW_IMAGE_PULL" == "1" ]] ||
    die "fixed images are missing and registry pull is disabled: ${missing_images[*]}"
  docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" pull

  mapfile -t compose_images < <(
    docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" config --images |
      LC_ALL=C sort -u
  )
  for image in "${compose_images[@]}"; do
    docker image inspect "$image" >/dev/null 2>&1 ||
      die "image is still missing after pull: $image"
    architecture="$(docker image inspect "$image" --format '{{.Architecture}}')"
    [[ "$architecture" == "$EXPECTED_IMAGE_ARCH" ]] ||
      die "image has wrong architecture after pull: $image ($architecture)"
  done
}

start_databases() {
  ensure_fixed_images_available
  docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" up -d --pull never

  deadline=$((SECONDS + HEALTH_TIMEOUT_SECONDS))
  while ((SECONDS < deadline)); do
    postgres_id="$(docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" ps -q postgres)"
    tdengine_id="$(docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" ps -q tdengine)"
    postgres_health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$postgres_id" 2>/dev/null || true)"
    tdengine_health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$tdengine_id" 2>/dev/null || true)"
    [[ "$postgres_health" == "unhealthy" ]] && die "PostgreSQL became unhealthy"
    [[ "$tdengine_health" == "unhealthy" ]] && die "TDengine became unhealthy"
    if [[ "$postgres_health" == "healthy" && "$tdengine_health" == "healthy" ]]; then
      break
    fi
    sleep 5
  done

  [[ "${postgres_health:-}" == "healthy" ]] || die "PostgreSQL health timeout"
  [[ "${tdengine_health:-}" == "healthy" ]] || die "TDengine health timeout"
}

verify_runtime_boundary() {
  docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" ps
  ss -lnt | grep -Eq '127\.0\.0\.1:5432[[:space:]]' || die "PostgreSQL loopback listener missing"
  ss -lnt | grep -Eq '127\.0\.0\.1:6030[[:space:]]' || die "TDengine native loopback listener missing"
  ss -lnt | grep -Eq '127\.0\.0\.1:6041[[:space:]]' || die "TDengine REST loopback listener missing"
  if ss -lnt | grep -Eq '(^|[[:space:]])(0\.0\.0\.0|\[::\]):(5432|6030|6041)[[:space:]]'; then
    die "a database port is wildcard-bound"
  fi
  printf 'HUAI_DATABASES_READY\n'
}

require_root
verify_host
install_docker
prepare_directories_and_secrets
validate_compose
start_databases
verify_runtime_boundary
