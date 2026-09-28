"""Compatibility exports for the installable shared demonstration engine."""
from huahai_iot_admin.disease_demo_domain import (
    Reading,
    evaluate_aquaculture_rules,
    evaluate_aquaculture_signals,
    evaluate_plant_rules,
    evaluate_plant_signals,
)

__all__ = [
    "Reading",
    "evaluate_aquaculture_rules",
    "evaluate_aquaculture_signals",
    "evaluate_plant_rules",
    "evaluate_plant_signals",
]
