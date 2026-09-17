"""Persistent sliding-window admission quota; denial is not a terminal rejection."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    retry_after: float
    reason_code: str


class PostgresMQTTRateLimiter:
    def __init__(self, connection_factory, *, channel_configuration=False):
        self._factory = connection_factory
        if type(channel_configuration) is not bool:
            raise ValueError("channel_configuration must be boolean")
        self._function = (
            "iot.mqtt_check_channel_rate_limit" if channel_configuration else "iot.mqtt_check_rate_limit"
        )

    def check(self, topic: str) -> RateLimitDecision:
        if not isinstance(topic, str) or not re.fullmatch(
            r"huahai/v1/devices/[A-Za-z0-9_-]{1,128}/telemetry", topic
        ):
            return RateLimitDecision(False, 0.0, "INVALID_TOPIC")
        connection = self._factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"SELECT * FROM {self._function}(%s)", (topic,))
                allowed, retry_after, reason = cursor.fetchone()
            connection.commit()
            return RateLimitDecision(allowed, float(retry_after), reason)
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
