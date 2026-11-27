"""农贸市场公开数据导出的部署样例：服务单元、内网只读站点、登记样例不含真实编号。"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FARM = ROOT / "deploy/farm"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def test_service_unit_runs_market_export_with_writable_public_dir():
    unit = (FARM / "huahai-farm-market-export.service.example").read_text(encoding="utf-8")
    assert "-m huahai_iot_farm.market_export" in unit and "--execute" in unit
    assert "--output-dir /var/lib/huahai-market-public/v1" in unit
    assert "ReadWritePaths=/var/lib/huahai-market-public" in unit and "ProtectSystem=strict" in unit
    assert "User=huahai-iot-admin" in unit
    unit_section = unit.split("[Service]")[0]
    assert "StartLimitIntervalSec=300" in unit_section and "StartLimitBurst=5" in unit_section


def test_nginx_vhost_is_intranet_only_and_serves_two_file_shapes():
    conf = (FARM / "nginx-market-live-vhost.conf.example").read_text(encoding="utf-8")
    # 独立端口：不与现有 18081 中继共用监听，免得 Host 不匹配时抢成默认站点
    assert "listen 172.17.228.115:18082;" in conf and ":18081;" not in conf
    assert conf.index("allow 172.17.228.114;") < conf.index("deny all;")
    assert "alias /var/lib/huahai-market-public/v1/$1.json;" in conf and "location / { return 404; }" in conf
    assert "proxy_pass" not in conf and "autoindex" not in conf


def test_examples_contain_no_real_identifiers():
    for name in ("farm-market-export.env.example", "market-public-register.sql.example"):
        text = (FARM / name).read_text(encoding="utf-8")
        assert UUID.search(text) is None
