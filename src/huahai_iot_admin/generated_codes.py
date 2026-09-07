"""Stable public identifiers for new management records, not device credentials."""

from .security import canonical_json_hash


def generated_code(*, actor_id: str, route: str, field: str, idempotency_key: str, prefix: str) -> str:
    """Derive a 192-bit suffix from a validated idempotent creation identity.

    Do not include request content: changed content under the same key must still
    reach the repository's existing conflict check. No randomness or timestamp
    enters request hashes, and existing explicitly supplied codes are untouched.
    Database unique constraints remain the final collision/concurrency guard.
    These predictable identifiers confer no authorization.
    """
    digest = canonical_json_hash(
        {
            "namespace": "huahai-admin-generated-code-v1",
            "actor": actor_id,
            "route": route,
            "field": field,
            "key": idempotency_key,
        }
    )
    return f"{prefix}-{digest[:48]}"
