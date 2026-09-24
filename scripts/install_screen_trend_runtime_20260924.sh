#!/bin/bash
# Apply only the four reviewed admin-service files after screens/002 is present.
set -euo pipefail
umask 077

STAGE=/data/releases/huahai-screen-trend-runtime-20260924-retry1
RUNTIME=/opt/huahai-iot-platform/src/huahai_iot_admin
BACKUP=/data/backups/huahai-screen-trend-runtime-002-20260924-retry1
LOCK=/run/huahai-aquaculture-release.lock
FILES=(screens.py screens_channels.py screens_repository.py postgres_repository.py)
BEFORE=(
  331b0b24017c1f246b653dd6e9783f5f29f7085f7ac53e2d79b998eece51ee0b
  4f6781f1f725a06b6b3f5eb836b283308220a8771ed7b29d4cb978ee0865efb8
  51142d5297c802d7be98e830ac18913d4979680ddb9f85f5dfa740b440891c54
  ee3c7e49ad79afba2d1e70d962e743af11637a8379266004de288a8f77b156a9
)
AFTER=(
  f99d861c1b92d3eac8fe8455136703def82b4ce924385841b7a0fa06edb5629a
  641193b9884f9d03e13f1901ab651e708256e5e9df319f493159f912beb0f442
  c28f1d42a0e7c12a5ef793ca426b3840756c97303bbfc781b4324dc0eb86adaa
  42e07c76877d61b3c72ff6d97bb51ddb99763db8a794b37873e0ab3522636ec5
)

test "$#" -eq 1
test "$1" = --check || test "$1" = --apply
test "$(id -u)" -eq 0
test -d "$STAGE" && test ! -L "$STAGE"
test "$(stat -c '%u:%a' "$STAGE")" = 0:700
test ! -e "$BACKUP"
test "$(find "$STAGE" -type f | wc -l | tr -d ' ')" = 5
test "$(find "$STAGE" -type l | wc -l | tr -d ' ')" = 0

sha() { sha256sum "$1" | cut -d' ' -f1; }
wait_ready() {
  for attempt in {1..60}; do
    if curl --fail --silent --output /dev/null --max-time 2 http://127.0.0.1:8081/readyz; then
      return 0
    fi
    sleep 1
  done
  return 1
}
for i in "${!FILES[@]}"; do
  name=${FILES[$i]}
  candidate="$STAGE/src/$name"
  target="$RUNTIME/$name"
  test -f "$candidate" && test ! -L "$candidate"
  test "$(stat -c '%u:%a:%h' "$candidate")" = 0:600:1
  test "$(sha "$candidate")" = "${AFTER[$i]}"
  test -f "$target" && test ! -L "$target"
  test "$(stat -c '%u:%h' "$target")" = 0:1
  test "$(sha "$target")" = "${BEFORE[$i]}"
done
test "$(systemctl is-active huahai-iot-admin.service)" = active
test "$(docker exec -i huahai-iot-postgres-1 sh -eu -c 'export PGPASSWORD="$(tr -d "\r\n" </run/secrets/postgres_superuser_password)"; exec psql -X -v ON_ERROR_STOP=1 -U huahai_owner -d huahai_iot -At' <<'SQL'
SELECT to_regprocedure('admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer)') IS NOT NULL AND has_function_privilege('huahai_admin_login','admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer)','EXECUTE');
SQL
)" = t

if test "$1" = --check; then
  printf 'status=DRY_RUN_READY files=4\n'
  exit 0
fi

test -f "$LOCK" && test ! -L "$LOCK"
exec 9<>"$LOCK"
flock -n 9
# Repeat the preflight under the release lock.
for i in "${!FILES[@]}"; do
  test "$(sha "$RUNTIME/${FILES[$i]}")" = "${BEFORE[$i]}"
done
test ! -e "$BACKUP"
mkdir -m 700 "$BACKUP"
updated=()
rollback() {
  status=ROLLED_BACK
  trap - ERR
  set +e
  for name in "${updated[@]}"; do
    target="$RUNTIME/$name"
    temp="$RUNTIME/.$name.trend-restore"
    cp -p "$BACKUP/$name" "$temp" && mv -f "$temp" "$target" || status=REQUIRES_ATTENTION
  done
  if test "${#updated[@]}" -gt 0; then
    systemctl restart huahai-iot-admin.service || status=REQUIRES_ATTENTION
    test "$(systemctl is-active huahai-iot-admin.service)" = active || status=REQUIRES_ATTENTION
    wait_ready || status=REQUIRES_ATTENTION
  fi
  printf 'status=%s backup=%s\n' "$status" "$BACKUP"
  exit 1
}
trap rollback ERR
for name in "${FILES[@]}"; do
  cp -p "$RUNTIME/$name" "$BACKUP/$name"
done
for i in "${!FILES[@]}"; do
  name=${FILES[$i]}
  target="$RUNTIME/$name"
  temp="$RUNTIME/.$name.trend-new"
  mode=$(stat -c '%a' "$target")
  group=$(stat -c '%g' "$target")
  install -m "$mode" -o 0 -g "$group" "$STAGE/src/$name" "$temp"
  mv -f "$temp" "$target"
  updated+=("$name")
done
systemctl restart huahai-iot-admin.service
test "$(systemctl is-active huahai-iot-admin.service)" = active
wait_ready
for i in "${!FILES[@]}"; do
  test "$(sha "$RUNTIME/${FILES[$i]}")" = "${AFTER[$i]}"
done
trap - ERR
printf 'status=APPLIED files=4 backup=%s\n' "$BACKUP"
systemctl is-active huahai-iot-admin.service
