"""Separate permission to collect from measurement fitness for decisions.

Only server-side metadata may select calibration state. Device identity,
topic ACL, payload validation, scope and revocation checks remain mandatory.
This module does not authorize a device or enable control operations.
"""
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from .protocol import ProtocolMessage, Quality, SourceType


class CalibrationState(StrEnum):
    CURRENT = 'CURRENT'
    MISSING = 'MISSING'
    EXPIRED = 'EXPIRED'
    UNVERIFIED = 'UNVERIFIED'


@dataclass(frozen=True)
class MeasurementAdmission:
    message: ProtocolMessage
    calibration_state: CalibrationState
    calibration_version: str | None
    control_eligible: bool


def admit_measurement(message: ProtocolMessage, *, version: str | None,
                      due_at: datetime | None, verified: bool,
                      now: datetime, allow_uncalibrated: bool = False) -> MeasurementAdmission:
    """Uncalibrated DEVICE facts may be retained, never upgraded to GOOD.

    CURRENT means a supplied nonrevoked, in-force calibration row was verified
    by the metadata adapter, not that this function checked a report itself.
    Control remains disabled here even for calibrated facts: its independent
    operational approval must never be inferred from ingestion success.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('timezone-aware server time required')
    if verified is not True and verified is not False:
        raise ValueError('verified must be a server boolean')
    if not version:
        state = CalibrationState.MISSING
    elif not verified or due_at is None:
        state = CalibrationState.UNVERIFIED
    elif due_at.tzinfo is None or due_at.utcoffset() is None:
        raise ValueError('timezone-aware calibration expiry required')
    elif due_at <= now:
        state = CalibrationState.EXPIRED
    else:
        state = CalibrationState.CURRENT
    if state != CalibrationState.CURRENT:
        if allow_uncalibrated is not True or message.source_type != SourceType.DEVICE:
            raise ValueError('CALIBRATION_REQUIRED')
        if message.quality == Quality.GOOD:
            message = replace(message, quality=Quality.SUSPECT)
        version = None  # Never fabricate a valid calibration binding.
    return MeasurementAdmission(message, state, version, False)
