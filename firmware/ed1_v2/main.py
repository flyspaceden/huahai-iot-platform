"""Stable ED1 V2 root launcher for selecting an already-installed app slot.

This file belongs outside application release manifests.  It never receives
or executes template text, never flashes vendor firmware, and never touches
the V1 configuration/queue paths.  A candidate is selected only after the
app-slot state has passed its two-record durability checks.  Trial health and
cloud confirmation remain explicit caller actions; no watchdog claim is made.
"""

import json
import sys

try:
    from app_slots import AppSlots, AppSlotsError
except ImportError:
    AppSlots = None
    AppSlotsError = ValueError


DEFAULT_APP_ROOT = "/ed1"
LAUNCHER_VERSION = "1.0.0"
CREDENTIAL_RUNTIME_SCHEMA = "HH-CREDENTIAL-ROOT-v1"
DEFAULT_HARDWARE = "ED1-V1"
DEFAULT_VENDOR_FIRMWARE = "1.0.0"
DEFAULT_CONFIG_SCHEMA = "HH-CONFIG-v1"
RESTART_WAIT_SECONDS = 60
# 只有这几种停在命令行：人有意关着，或缺的东西只能由人接上 USB 补。其余的都重启再试。
STOP_STATES = (
    "RECOVERY_UPLOAD_DISABLED",
    "RECOVERY_PRIVATE_DEVICE_CONFIG_REQUIRED",
    "RECOVERY_HARDWARE_UNSUPPORTED",
)


class _NoDownload:
    def fetch(self, path):
        raise AppSlotsError("ROOT_LAUNCHER_DOES_NOT_DOWNLOAD")


def _manager(
    root,
    hardware=DEFAULT_HARDWARE,
    vendor_firmware=DEFAULT_VENDOR_FIRMWARE,
    config_schema=DEFAULT_CONFIG_SCHEMA,
    launcher_version=LAUNCHER_VERSION,
    manual_operator_profile=False,
    node_id=None,
):
    if AppSlots is None:
        raise AppSlotsError("APP_SLOT_RUNTIME_UNAVAILABLE")
    return AppSlots(
        root,
        _NoDownload(),
        hardware=hardware,
        vendor_firmware=vendor_firmware,
        config_schema=config_schema,
        launcher_version=launcher_version,
        manual_operator_profile=manual_operator_profile,
        node_id=node_id,
    )


def select_slot(
    root=DEFAULT_APP_ROOT,
    hardware=DEFAULT_HARDWARE,
    vendor_firmware=DEFAULT_VENDOR_FIRMWARE,
    config_schema=DEFAULT_CONFIG_SCHEMA,
    launcher_version=LAUNCHER_VERSION,
    manual_operator_profile=False,
):
    """Return the validated state and selected app path without importing it."""
    manager = _manager(
        root,
        hardware,
        vendor_firmware,
        config_schema,
        launcher_version,
        manual_operator_profile,
    )
    state = manager.state()
    slot = state["pending_slot"] or state["active_slot"]
    if slot is None:
        return {"slot": None, "path": None, "state": state}
    return {"slot": slot, "path": root.rstrip("/") + "/apps/" + slot, "state": state}


def _load_private_config(config=None):
    if config is None:
        try:
            import device_config as config
        except ImportError:
            raise AppSlotsError("PRIVATE_DEVICE_CONFIG_REQUIRED") from None
    validator = getattr(config, "validate", None)
    if not callable(validator):
        raise AppSlotsError("PRIVATE_DEVICE_CONFIG_INVALID")
    try:
        validator()
    except Exception:
        raise AppSlotsError("PRIVATE_DEVICE_CONFIG_INVALID") from None
    return _committed_credentials(config)


def _committed_credentials(config, store=None):
    """Keep a committed identity available across application-slot rollback."""
    if getattr(config, "CREDENTIAL_MIGRATION_ENABLED", False) is not True:
        return config
    try:
        if store is None:
            import binascii
            import hashlib

            support = getattr(config, "SUPPORT_PATH", "/ed1/support")
            if support not in sys.path:
                sys.path.insert(0, support)
            from credential_store import CredentialStore, device_uid

            uid = binascii.hexlify(device_uid(getattr(config, "HARDWARE", DEFAULT_HARDWARE))).decode()
            hardware = binascii.hexlify(hashlib.sha256(uid.encode()).digest()).decode()
            store = CredentialStore(config, getattr(config, "APP_ROOT", "/ed1") + "/state/identity", hardware)
        config.CREDENTIAL_ROOT_SCHEMA = CREDENTIAL_RUNTIME_SCHEMA
        if store.status().get("committed") is True:
            profile = store.profile()
            config.MQTT_USERNAME = profile["username"]
            config.MQTT_CLIENT_ID = profile["client_id"]
            config.MQTT_PASSWORD = profile["password"]
            config.MQTT_CREDENTIAL_VERSION = profile["credential_version"]
        return config
    except Exception as error:
        reason = getattr(error, "reason_code", None)
        # 取不到本机编号不是凭据损坏，原样报出来。
        if reason not in ("DEVICE_UID_UNAVAILABLE", "HARDWARE_UNSUPPORTED"):
            reason = "CREDENTIAL_STATE_UNAVAILABLE"
        raise AppSlotsError(reason) from None


def _read_manifest(path):
    try:
        with open(path, "rb") as stream:
            raw = stream.read(16 * 1024 + 1)
    except OSError:
        return None, None
    if len(raw) > 16 * 1024:
        raise AppSlotsError("BUNDLE_MANIFEST_TOO_LARGE")
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except Exception:
        raise AppSlotsError("BUNDLE_MANIFEST_INVALID") from None
    return manifest, raw


def _clear_slot_module_cache():
    """Prevent a prior V1/other-slot module from shadowing the selected slot."""
    # These names are fixed files from the manifest allowlist.  Clearing them
    # is intentional at the one application-selection boundary; no arbitrary
    # module name from a manifest or configuration is ever imported.
    for name in (
        "application",
        "config_store",
        "mqtt_outbox",
        "scheduler",
        "control_runtime",
        "network_runtime",
        "credential_store",
        "template_codec",
        "board_ed2",
        "multi_bus",
        "segment_outbox",
        "camera_store",
        "camera_dahua",
        "camera_hw",
        "camera_uplink",
        "camera_worker",
        "camera_ptz",
        "net_link",
        "net_switch",
    ):
        sys.modules.pop(name, None)


def _device_reboot(runtime):
    """Return the injected/device reset hook, if the board exposes one."""
    callback = getattr(runtime, "reboot", None)
    if callable(callback):
        return callback
    try:
        import machine

        callback = getattr(machine, "reset", None)
    except Exception:
        callback = None
    return callback if callable(callback) else None


def _wait(seconds):
    """等着重启。按 Ctrl-C 会停在命令行，不再重启：装机网页和 Thonny 就是这样进来的。"""
    if seconds:
        import time

        print("RESTART_IN_SECONDS", seconds)
        for _ in range(seconds):
            time.sleep(1)


def trial_health(manager, local_healthy, cloud_confirmed):
    """Promote after local health; expose cloud confirmation separately.

    Internet availability is not an application-health prerequisite.  A
    candidate that loads and runs its local scheduler/storage checks must not
    roll back merely because MQTT is down.  ``cloud_confirmed`` is retained as
    an input for callers that persist/report that separate acceptance fact; it
    never gates the local HEALTHY transition.
    """
    if local_healthy is not True:
        return manager.trial_failure("LOCAL_HEALTH_FAILED")
    # Deliberately do not require cloud_confirmed here.  The stable launcher
    # may record that fact in a separate field once real MQTT/STORED evidence
    # arrives, but AppSlots.mark_healthy() represents local health only.
    return manager.mark_healthy()


def run(
    root=DEFAULT_APP_ROOT, runtime=None, config=None, clock=None, uart=None, iterations=None, sleep_ms=100,
    retry_wait=0,
):
    """Select a controlled candidate; optional runtime starts known app entrypoint.

    The normal manual-install path calls this after copying a private
    ``device_config.py`` and reviewed root files.  No network/download occurs
    in the selector itself.
    """
    try:
        config = _load_private_config(config)
    except AppSlotsError as error:
        return "RECOVERY_" + error.reason_code
    if getattr(config, "UPLOAD_ENABLED", None) is not True:
        return "RECOVERY_UPLOAD_DISABLED"
    if root == DEFAULT_APP_ROOT:
        root = getattr(config, "APP_ROOT", root)
    manager = _manager(
        root,
        getattr(config, "HARDWARE", DEFAULT_HARDWARE),
        getattr(config, "VENDOR_FIRMWARE", DEFAULT_VENDOR_FIRMWARE),
        getattr(config, "CONFIG_SCHEMA", DEFAULT_CONFIG_SCHEMA),
        getattr(config, "LAUNCHER_VERSION", LAUNCHER_VERSION),
        getattr(config, "MANUAL_OPERATOR_PROFILE", False),
    )
    state = manager.state()
    if state["active_slot"] is None and state["pending_slot"] is None:
        # Only a pristine state (generation zero) may consume the manually
        # copied candidate bundle.  After a failed first trial the durable
        # EMPTY state is recovery state, not permission to retry the same
        # candidate forever on every cold boot.
        if state["status"] != "EMPTY" or state["generation"] != 0:
            return "RECOVERY_NO_VALID_APPLICATION_SLOT"
        manifest_path = getattr(config, "APP_BUNDLE_MANIFEST_PATH", root.rstrip("/") + "/manifest.json")
        source_dir = getattr(config, "APP_BUNDLE_SOURCE_DIR", root.rstrip("/") + "/apps/candidate")
        manifest, manifest_raw = _read_manifest(manifest_path)
        if manifest is None:
            return "RECOVERY_BUNDLE_BOOTSTRAP_REQUIRED"
        manager.bootstrap(source_dir, manifest, manifest_raw)
        state = manager.state()
    slot = state["pending_slot"] or state["active_slot"]
    if slot is None:
        return "RECOVERY_NO_VALID_APPLICATION_SLOT"
    if state["pending_slot"] is not None:
        # trial_boot may immediately revert an exhausted candidate.  Always
        # use its returned durable state; importing the old pending path after
        # a rollback would execute the very candidate we just rejected.
        state = manager.trial_boot()
        if state["pending_slot"] is None:
            if state["active_slot"] is None:
                return "RECOVERY_NO_VALID_APPLICATION_SLOT"
            slot = state["active_slot"]
    selected = {"slot": slot, "path": root.rstrip("/") + "/apps/" + slot, "state": state}
    # Only a fixed module name from a manifest-validated slot is loaded.  The
    # package validator excludes main/boot/factory/credential/queue files.
    support_path = getattr(config, "SUPPORT_PATH", root.rstrip("/") + "/support")
    if support_path not in sys.path:
        sys.path.insert(0, support_path)
    supplied_runtime = runtime

    def start_application(path):
        """Load one fixed slot and hand it the already validated boundaries."""
        while path in sys.path:
            sys.path.remove(path)
        sys.path.insert(0, path)
        _clear_slot_module_cache()
        import application as app_module

        starter = getattr(app_module, "run", None)
        if not callable(starter):
            raise AppSlotsError("APPLICATION_ENTRYPOINT_MISSING")
        nonlocal runtime
        if runtime is None:
            runtime_builder = getattr(app_module, "_build_runtime", None)
            if not callable(runtime_builder):
                raise AppSlotsError("RUNTIME_ADAPTER_INVALID")
            runtime = runtime_builder(config)
        return starter(
            runtime=runtime,
            root=root,
            config=config,
            clock=clock,
            uart=uart,
            iterations=(getattr(config, "TEST_ITERATIONS", None) if iterations is None else iterations),
            sleep_ms=sleep_ms,
            download_transport=getattr(runtime, "download_transport", None),
            app_slots=manager,
            reboot_callback=_device_reboot(runtime),
        )

    verifier = getattr(manager, "verify_slot", None)
    try:
        if callable(verifier):
            version_field = "pending_version" if state.get("pending_slot") is not None else "active_version"
            hash_field = (
                "pending_package_sha256" if state.get("pending_slot") is not None else "active_package_sha256"
            )
            verifier(slot, state.get(version_field), state.get(hash_field))
        return start_application(selected["path"])
    except Exception as startup_error:
        failure_state = None
        try:  # noqa: SIM105 - trial-failure persistence must not mask startup fault
            failure_state = manager.state()
            if failure_state.get("pending_slot") is not None and failure_state.get("status") == "TRIAL_BOOT":
                failure_state = manager.trial_failure("APPLICATION_START_FAILED")
        except Exception:
            failure_state = None
        if failure_state is not None and failure_state.get("status") == "TRIAL_READY":
            # A candidate that failed before reaching the local health window
            # must not strand the launcher in a traceback/REPL.  The durable
            # attempt marker is already written; reset to let the bounded
            # trial counter decide whether to retry or roll back.
            # 隔一会儿再试：几秒内连着三次会因为一时的故障冤枉新版本。
            _wait(retry_wait)
            reset = _device_reboot(runtime)
            if callable(reset):
                try:  # noqa: SIM105 - vendor runtime need not provide contextlib
                    reset()
                except Exception:
                    pass
            return "RECOVERY_TRIAL_REBOOT_REQUIRED"
        if (
            failure_state is not None
            and failure_state.get("status") == "ROLLED_BACK"
            and failure_state.get("active_slot") != selected["slot"]
        ):
            # Reboot only after the durable rollback record is complete.  A
            # host/test runtime may not expose reset, so reload the known old
            # slot exactly once as a bounded fallback; never bootstrap again.
            reset = _device_reboot(runtime)
            if callable(reset):
                try:  # noqa: SIM105 - vendor runtime need not provide contextlib
                    reset()
                except Exception:
                    pass
            old_slot = failure_state.get("active_slot")
            if old_slot in ("A", "B") and old_slot != selected.get("slot"):
                try:
                    if callable(verifier):
                        verifier(
                            old_slot,
                            failure_state.get("active_version"),
                            failure_state.get("active_package_sha256"),
                        )
                    # Never carry a runtime object constructed by the failed
                    # candidate into the recovered application. Test/operator
                    # injected runtimes are independent and may be reused.
                    runtime = supplied_runtime
                    return start_application(root.rstrip("/") + "/apps/" + old_slot)
                except Exception:
                    raise startup_error from None
            return "RECOVERY_NO_VALID_APPLICATION_SLOT"
        raise startup_error


def supervise():
    """盒子边上没有人：出错后等一分钟重启，不停在命令行。"""
    try:
        result = run(retry_wait=RESTART_WAIT_SECONDS)
        print(result)
        if type(result) is not str or not result.startswith("RECOVERY_") or result in STOP_STATES:
            return
    except Exception as error:
        getattr(sys, "print_exception", print)(error)
    _wait(RESTART_WAIT_SECONDS)
    import machine

    machine.reset()


if __name__ == "__main__":
    supervise()
