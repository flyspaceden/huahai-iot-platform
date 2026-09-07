"""Command-line entrypoint for serving and seeding the MVP."""

from __future__ import annotations

import argparse
import asyncio
import json
import os

import uvicorn

from .api import app as configured_app
from .config import Settings
from .protocol import SourceType
from .runtime import read_secret_file
from .simulator import seed_demo
from .tcp_server import TCPIngestServer


async def _serve(settings: Settings) -> None:
    app = configured_app
    service = app.state.platform
    if service.settings != settings:
        raise RuntimeError("effective CLI settings changed after application import")
    tcp_server: TCPIngestServer | None = None
    if settings.allow_test_source:
        tcp_server = TCPIngestServer(
            service,
            host=settings.tcp_host,
            port=settings.tcp_port,
            source_type=SourceType.TEST_GENERATOR,
        )
        await tcp_server.start()
    uvicorn_server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=settings.api_host,
            port=settings.api_port,
            log_level="info",
        )
    )
    try:
        await uvicorn_server.serve()
    finally:
        if tcp_server is not None:
            await tcp_server.close()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="huahai-iot")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("serve", help="run FastAPI and the v2.1 TCP server")
    seed = subparsers.add_parser("seed-demo", help="send test-tagged aquaculture data")
    seed.add_argument("--base-url", default="http://127.0.0.1:8080")
    seed.add_argument("--token-file")
    subparsers.add_parser("show-config", help="print non-secret effective configuration")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    if args.command == "serve":
        try:
            asyncio.run(_serve(Settings.from_env()))
        except KeyboardInterrupt:
            return
        return
    if args.command == "seed-demo":
        token_file = args.token_file or os.getenv("HUAI_TEST_INGEST_TOKEN_FILE")
        token = read_secret_file(token_file, label="test ingest token")
        print(
            json.dumps(
                seed_demo(args.base_url, token=token),
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    if args.command == "show-config":
        settings = Settings.from_env()
        print(
            json.dumps(
                {
                    "environment": settings.environment,
                    "api": f"{settings.api_host}:{settings.api_port}",
                    "tcp": f"{settings.tcp_host}:{settings.tcp_port}",
                    "storage_backend": settings.storage_backend,
                    "tdengine_database": settings.tdengine_database,
                    "allow_test_source": settings.allow_test_source,
                    "demo_generator_enabled": settings.demo_generator_enabled,
                    "demo_generator_profile": settings.demo_generator_profile,
                    "demo_generator_tick_seconds": settings.demo_generator_tick_seconds,
                    "control_api_enabled": settings.enable_control_api,
                    "postgres_configured": bool(settings.postgres_dsn),
                    "postgres_password_file_configured": bool(
                        settings.postgres_password_file
                    ),
                    "tdengine_configured": bool(settings.tdengine_url),
                    "tdengine_password_file_configured": bool(
                        settings.tdengine_password_file
                    ),
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
