#!/usr/bin/env bash
# 后台启动核对：用后台服务同一账号、同一口令文件，对指定的库跑一遍 validate_contract。只读，不输出口令。
# 用法（物联网主机 root）：check_admin_startup.sh 库名 [代码目录，默认线上 release]
# 通过退出 0；不通过退出 1 并打印原因。改了 admin_rpc 的迁移，演练和线上执行后、重启后台前都要过这一关。
set -euo pipefail
startup_check() {
  local pid; pid=$(systemctl show huahai-iot-admin -p MainPID --value)
  local py; py=$(tr '\0' '\n' < /proc/$pid/cmdline | head -1); local u; u=$(ps -o user= -p $pid | tr -d ' ')
  local d p; d=$(tr '\0' '\n' < /proc/$pid/environ | sed -n 's/^HUAI_ADMIN_POSTGRES_DSN_FILE=//p'); p=$(tr '\0' '\n' < /proc/$pid/environ | sed -n 's/^HUAI_ADMIN_POSTGRES_PASSWORD_FILE=//p')
  ( cd "$2" && runuser -u "$u" -- env PYTHONPATH="$2/src" HUAI_ADMIN_POSTGRES_DSN_FILE="$d" HUAI_ADMIN_POSTGRES_PASSWORD_FILE="$p" CHECK_DB="$1" "$py" -B - <<'PY'
import os, pathlib, psycopg
from huahai_iot_admin.production import PostgresTdengineAdminRepository
info = psycopg.conninfo.conninfo_to_dict(pathlib.Path(os.environ["HUAI_ADMIN_POSTGRES_DSN_FILE"]).read_text().strip())
info["dbname"] = os.environ["CHECK_DB"]
pw = pathlib.Path(os.environ["HUAI_ADMIN_POSTGRES_PASSWORD_FILE"]).read_text().rstrip("\r\n")
repo = PostgresTdengineAdminRepository(tdengine_query=object(), connect_factory=lambda: psycopg.connect(**info, password=pw), totp_decryptor=lambda *a, **k: None)
with repo._connect() as c: name, who = c.execute("SELECT current_database(), current_user").fetchone()
try:
    out = repo.validate_contract(); print(f"启动核对通过 库={name} 账号={who} 项数={len(out)}")
except RuntimeError as e:
    print(f"启动核对不通过 库={name} 原因={e}"); raise SystemExit(1)
PY
  )
}
[ $# -ge 1 ] || { echo "用法：$0 库名 [代码目录]"; exit 2; }
startup_check "$1" "${2:-$(systemctl show huahai-iot-admin -p WorkingDirectory --value)}"
