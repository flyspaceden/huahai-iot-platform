"""新批次版本的显示用词；只读档案类型和数量单位，不推断业务事实。"""


def business_labels(report, units):
    if report.get("report_type") != "BATCH":
        return None
    kinds = {row.get("unit_type") for row in units}
    if kinds == {"POND"}:
        unit, plural, species, stock, supplement, harvest = "塘口", "各塘", "鱼种", "放养", "补苗", "捕捞"
        monitoring, subject, whole = "水质监测", "水质", "全塘"
    elif kinds in ({"COOP"}, {"BARN"}):
        unit = "鸡舍" if kinds == {"COOP"} else "畜舍"
        plural, species, stock, supplement, harvest = "各" + unit, "品种", "进栏", "补栏", "出栏"
        monitoring, subject, whole = "环境监测", "环境状况", "整舍"
    else:
        unit, plural, species = "养殖单元", "各养殖单元", "品种"
        stock, supplement, harvest = "放养／进栏", "补充放养／补栏", "捕捞／出栏"
        monitoring, subject, whole = "现场监测", "现场状况", "整个养殖单元"
    quantity = report.get("batch_quantity_unit")
    return {
        "unit": unit,
        "units": plural,
        "species": species,
        "stock": stock,
        "supplement": supplement,
        "harvest": harvest,
        "monitoring": monitoring,
        "monitoring_subject": subject,
        "whole_unit": whole,
        "count_unit": quantity.strip() if isinstance(quantity, str) and quantity.strip() else None,
    }


def production_action(field, default, labels):
    return (labels or {}).get(field.split("_", 1)[0], default)


def count_label(label, labels):
    unit = (labels or {}).get("count_unit")
    return label + ("（" + unit + "）" if unit else "")
