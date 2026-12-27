#!/usr/bin/env bash
# 用线上结构（sql/baseline）在本机 Docker 起一个专用 PG16 测试库，并写好测试需要的 .local/farm-dev DSN。
# 只连本机容器，不接触任何服务器。用法：scripts/dev/live_test_db.sh [up|down|reset]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
NAME="${HUAI_TEST_PG_NAME:-huahai-live-test-pg16}"
PORT="${HUAI_TEST_PG_PORT:-55801}"
DB=huahai_farm_local_20261015          # 测试代码断言的库名
BASE="$ROOT/sql/baseline"
DEV="$ROOT/.local/farm-dev"
PWFILE="$DEV/test-pg-password"

psql_db() { docker exec -i "$NAME" psql -U postgres -v ON_ERROR_STOP=1 -q "$@"; }

up() {
  mkdir -p "$DEV"; chmod 700 "$DEV"
  [ -f "$PWFILE" ] || { python3 -c 'import secrets;print(secrets.token_hex(16),end="")' > "$PWFILE"; chmod 600 "$PWFILE"; }
  PW="$(cat "$PWFILE")"
  docker run -d --name "$NAME" -e POSTGRES_PASSWORD="$PW" -p "127.0.0.1:$PORT:5432" \
    -v "$NAME:/var/lib/postgresql/data" postgres:16.15-bookworm >/dev/null
  until docker exec "$NAME" pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done
  {
    echo "CREATE DATABASE $DB;"
    grep -oE 'huahai_[a-z0-9_]+' "$BASE/live_schema_before_20261114.sql" | sort -u | while read -r r; do
      case "$r" in
        huahai_farm_runtime|huahai_admin_login|huahai_api|huahai_runtime) echo "CREATE ROLE $r LOGIN PASSWORD '$PW';" ;;
        *) echo "CREATE ROLE $r NOLOGIN;" ;;
      esac
    done
  } | psql_db
  psql_db < "$BASE/live_roles_20261114.sql"
  psql_db -d "$DB" < "$BASE/live_schema_before_20261114.sql"
  for s in 175_iam_directory_query 176_company_management_directory 177_global_user_directory \
           178_join_request_applicant_status 030_iam_role_scope_maintenance 180_user_command_results \
           179_managed_people_and_join_queries; do
    psql_db -d "$DB" < "$BASE/user_system_20261115/$s.sql"
  done
  for f in "$BASE"/next/*.sql; do
    [ -e "$f" ] || continue
    # 024 只给线上已有的 90 条历史契约换指纹；空库没有这些记录，会报 “024 requires contract90” 停下。后面的迁移不依赖它。
    case "$f" in */024_history_contract_reapprove.sql) continue ;; esac
    psql_db -d "$DB" < "$f"
  done
  # 采集/塘图等“审计库”用例要求库名以 huahai_farm_audit_ 开头：从同一基线克隆一份。
  AUDIT=huahai_farm_audit_live
  echo "CREATE DATABASE $AUDIT TEMPLATE $DB;" | psql_db
  printf 'host=127.0.0.1 port=%s dbname=%s user=postgres password=%s' "$PORT" "$AUDIT" "$PW" > "$DEV/audit-owner-dsn"
  printf 'host=127.0.0.1 port=%s dbname=%s user=huahai_farm_runtime password=%s' "$PORT" "$AUDIT" "$PW" > "$DEV/audit-runtime-dsn"
  chmod 600 "$DEV/audit-owner-dsn" "$DEV/audit-runtime-dsn"
  printf 'host=127.0.0.1 port=%s dbname=%s user=postgres password=%s' "$PORT" "$DB" "$PW" > "$DEV/owner-dsn"
  printf 'host=127.0.0.1 port=%s dbname=%s user=huahai_farm_runtime password=%s' "$PORT" "$DB" "$PW" > "$DEV/runtime-dsn"
  chmod 600 "$DEV/owner-dsn" "$DEV/runtime-dsn"
  echo "测试库就绪：127.0.0.1:$PORT/$DB（审计库 $AUDIT）"
  echo "审计库用例：HUAI_FARM_REHEARSAL_OWNER_DSN_FILE=$DEV/audit-owner-dsn HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE=$DEV/audit-runtime-dsn HUAI_FARM_REHEARSAL_PORT=$PORT"
}

down() { docker rm -f "$NAME" >/dev/null 2>&1 || true; docker volume rm "$NAME" >/dev/null 2>&1 || true; }

case "${1:-up}" in
  up) up ;;
  down) down ;;
  reset) down; up ;;
  *) echo "用法：$0 [up|down|reset]"; exit 2 ;;
esac
