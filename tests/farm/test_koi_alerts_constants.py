"""锦鲤默认预警线：Python 常量（koi_alerts.KOI_DEFAULT_LINES）与迁移 042 锦鲤分支的 10 行逐一相同。"""

import re
from decimal import Decimal
from pathlib import Path

from huahai_iot_farm.koi_alerts import KOI_DEFAULT_LINES, KOI_DEFAULT_METRICS

SQL = Path(__file__).resolve().parents[2] / "sql/baseline/next/042_koi_alert_defaults_and_summary.sql"
ROW = re.compile(r"\((\d{5}),\s*([^,]+?)::numeric,\s*([^,]+?)::numeric,\s*(\d+)\)")


def _number(text):
    return None if text.strip() == "NULL" else Decimal(text.strip())


def test_constants_match_042_koi_branch():
    text = SQL.read_text()
    start = text.index("IF farm.company_business_type() = 'KOI' THEN")
    branch = text[start:text.index("END IF;", start)]
    rows = {int(code): (_number(low), _number(high), int(minutes))
            for code, low, high, minutes in ROW.findall(branch)}
    assert len(rows) == 10
    assert rows == KOI_DEFAULT_LINES
    assert KOI_DEFAULT_METRICS == tuple(rows)
