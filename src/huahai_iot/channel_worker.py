"""Separate supervised v2 TDengine worker; existing v1 worker stays unchanged."""

import logging
import signal
import threading

from .config import Settings, _env_bool
from .mqtt_v2_storage import ChannelMQTTStore, ChannelTDWriter, process_channel_once
from .runtime import postgres_connection_factory, read_secret_file


def main():
    if not _env_bool("HUAI_SENSOR_CONFIG_ENABLED", False):
        raise RuntimeError("channel worker requires explicit feature enablement")
    settings = Settings.from_env()
    if settings.storage_backend != "database" or not settings.tdengine_url:
        raise RuntimeError("channel worker requires explicit PostgreSQL and TDengine settings")
    factory = postgres_connection_factory(settings.postgres_dsn or "", settings.postgres_password_file)
    # This worker never admits MQTT packets. Ingress uses a separate identity.
    store = ChannelMQTTStore(factory, authorize_offer=lambda *_: False)
    writer = ChannelTDWriter(
        settings.tdengine_url,
        database=settings.tdengine_database,
        auth=(
            settings.tdengine_username,
            read_secret_file(settings.tdengine_password_file, label="TDengine password"),
        ),
    )
    stopping = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopping.set())
    while not stopping.is_set():
        try:
            if not process_channel_once(store, writer):
                stopping.wait(1)
        except Exception:
            logging.getLogger(__name__).error(
                "Channel worker retry pending; inspect database and writer health"
            )
            stopping.wait(5)


if __name__ == "__main__":
    main()
