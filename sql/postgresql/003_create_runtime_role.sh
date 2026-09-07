#!/bin/bash
set -Eeuo pipefail
umask 077
set +x

password_file=/run/secrets/postgres_runtime_password
[[ -r "$password_file" ]] || {
  printf 'runtime password secret is not readable\n' >&2
  exit 1
}
runtime_password="$(tr -d '\r\n' < "$password_file")"
[[ "$runtime_password" =~ ^[A-Za-z0-9!_-]{32,128}$ ]] || {
  printf 'runtime password does not match the required safe character policy\n' >&2
  exit 1
}

psql --set=ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
DO \$\$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_runtime') THEN
    CREATE ROLE huahai_runtime LOGIN INHERIT;
  END IF;
END
\$\$;
ALTER ROLE huahai_runtime PASSWORD '$runtime_password';
GRANT huahai_ingest, huahai_worker, huahai_api TO huahai_runtime;
SQL

unset runtime_password
