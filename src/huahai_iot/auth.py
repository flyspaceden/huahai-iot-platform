"""Minimal file-backed demo admin guard; not a production identity system."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import Header, HTTPException

from .config import Settings


@dataclass(frozen=True, slots=True)
class Principal:
    subject: str


class DemoAdminGuard:
    def __init__(self, settings: Settings) -> None:
        self._enabled = settings.enable_control_api
        self._subject = settings.admin_subject
        self._token: str | None = None
        if self._enabled:
            token_path = Path(settings.admin_token_file or "")
            try:
                token = token_path.read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise RuntimeError("unable to read HUAI_ADMIN_TOKEN_FILE") from exc
            if token_path.stat().st_mode & 0o077:
                raise RuntimeError("admin token file must not be group/world accessible")
            if len(token) < 32:
                raise RuntimeError("admin token must contain at least 32 characters")
            self._token = token

    def require(
        self,
        x_huai_admin_token: Annotated[
            str | None,
            Header(alias="X-Huai-Admin-Token"),
        ] = None,
    ) -> Principal:
        if not self._enabled:
            raise HTTPException(
                status_code=403,
                detail="control API is disabled; set a file-backed demo admin token explicitly",
            )
        if not x_huai_admin_token or not hmac.compare_digest(
            x_huai_admin_token, self._token or ""
        ):
            raise HTTPException(status_code=401, detail="invalid admin token")
        return Principal(self._subject)


class TestIngestGuard:
    """Protect the public HTTP test writer with a separate file token."""

    def __init__(self, settings: Settings) -> None:
        self._enabled = settings.allow_test_source
        self._token: str | None = None
        if self._enabled and settings.test_ingest_token_file:
            token_path = Path(settings.test_ingest_token_file)
            try:
                token = token_path.read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise RuntimeError("unable to read HUAI_TEST_INGEST_TOKEN_FILE") from exc
            if token_path.stat().st_mode & 0o077:
                raise RuntimeError("test ingest token file must not be group/world accessible")
            if len(token) < 32:
                raise RuntimeError("test ingest token must contain at least 32 characters")
            self._token = token

    def require(
        self,
        x_huai_test_token: Annotated[
            str | None,
            Header(alias="X-Huai-Test-Token"),
        ] = None,
    ) -> None:
        if not self._enabled or self._token is None:
            raise HTTPException(status_code=403, detail="test ingestion is disabled")
        if not x_huai_test_token or not hmac.compare_digest(
            x_huai_test_token, self._token
        ):
            raise HTTPException(status_code=401, detail="invalid test ingest token")


__all__ = ["DemoAdminGuard", "Principal", "TestIngestGuard"]
