"""Runnable V2 controller composition with injected board boundaries.

The controller composes the pure control/runtime, durable config store,
single-bus scheduler, and v2 outbox primitives.  Hardware, TLS/MQTT, HTTPS
download, and scheduler configuration application remain injected interfaces;
this module never guesses a vendor UART or socket implementation.

Important ordering guarantees:

* acquisition is attempted before network work, so reconnects cannot starve a
  healthy sensor;
* untrusted wall-clock readings are never queued for upload;
* a desired configuration is validated and applied in memory before its raw
  bytes are durably committed, and an apply failure/fault sends no APPLIED ACK;
* telemetry leaves the queue only after a matching application-level STORED
  receipt, never merely after MQTT publish/PUBACK.
"""

import binascii
import json
import os
import sys

try:
    from app_slots import ack_message, hello_message, portable_json, release_ack_message
except ImportError:
    ack_message = None
    hello_message = None
    release_ack_message = None
    portable_json = None

try:
    from control_runtime import (
        ControlReleaseOffer,
        parse_desired_message,
        parse_release_offer,
        sha256_payload,
        strict_snapshot_validate,
        verify_control_envelope,
        verify_control_manifest,
        verify_release_offer,
    )
except ImportError:
    ControlReleaseOffer = None
    parse_desired_message = None
    parse_release_offer = None
    sha256_payload = None
    strict_snapshot_validate = None
    verify_control_envelope = None
    verify_control_manifest = None
    verify_release_offer = None


CONTROL_TOPIC_PREFIX = "huahai/control/v1/devices/"
MAX_CONTROL_MESSAGE_BYTES = 4096
MAX_CAPABILITY_BYTES = 4096
MAX_COUNTER = (1 << 63) - 1
MIN_UNIX_MS = 946684800000
MAX_UNIX_MS = 4102444800000
PREPARE_INTERVAL_MS = 30000
HELLO_INTERVAL_MS = 30000
PUBLISH_INTERVAL_MS = 1000
PUBLISH_BUDGET_MS = 1000
REPORT_INTERVAL_MS = 30000
TRIAL_HEALTH_WINDOW_MS = 30000
MAX_RETRY_DELAY_MS = 60000
MAX_REPORT_CHANNELS = 64
MAX_REPORT_CHANNELS_PER_FRAME = 16


class ApplicationError(ValueError):
    """Stable local controller reason; no credential or payload detail."""

    def __init__(self, reason_code):
        self.reason_code = reason_code
        # The ED1 MicroPython ValueError type has no callable __init__.
        # Exception.__new__ has already retained the constructor argument.


def _v2_module(name, required_attribute):
    """Load a V2 top-level module, evicting an incompatible V1 cache entry.

    The ED1 bundle intentionally uses top-level imports (MicroPython has no
    package installer).  Host test suites and a stable launcher can therefore
    encounter a previously cached V1 module with the same name.  V2 modules
    expose a contract-specific attribute that V1 does not; evicting only an
    incompatible entry keeps the import path deterministic without relying on
    CPython's importlib machinery.
    """
    cached = sys.modules.get(name)
    if cached is not None and not hasattr(cached, required_attribute) and name in sys.modules:
        del sys.modules[name]
    # Prefer the sibling directory of this reviewed application.  This is
    # needed when an older V1 test inserted its firmware directory at index 0
    # after this module was loaded; simply evicting sys.modules would otherwise
    # import that V1 file again.
    module_file = globals().get("__file__")
    if type(module_file) is str and "/" in module_file:
        module_dir = module_file.rsplit("/", 1)[0]
        try:
            while module_dir in sys.path:
                sys.path.remove(module_dir)
            sys.path.insert(0, module_dir)
        except (AttributeError, ValueError):
            pass
    try:
        module = __import__(name)
    except Exception:
        _error("V2_MODULE_UNAVAILABLE")
    if not hasattr(module, required_attribute):
        _error("V2_MODULE_INCOMPATIBLE")
    return module


def _refresh_control_runtime():
    """Refresh control-runtime globals after a V1/V2 module-cache collision."""
    global ControlReleaseOffer
    global parse_desired_message, parse_release_offer, sha256_payload
    global strict_snapshot_validate, verify_control_envelope
    global verify_control_manifest, verify_release_offer
    module = _v2_module("control_runtime", "strict_snapshot_validate")
    ControlReleaseOffer = getattr(module, "ControlReleaseOffer", None)
    parse_desired_message = getattr(module, "parse_desired_message", None)
    parse_release_offer = getattr(module, "parse_release_offer", None)
    sha256_payload = getattr(module, "sha256_payload", None)
    strict_snapshot_validate = getattr(module, "strict_snapshot_validate", None)
    verify_control_envelope = getattr(module, "verify_control_envelope", None)
    verify_control_manifest = getattr(module, "verify_control_manifest", None)
    verify_release_offer = getattr(module, "verify_release_offer", None)


def _error(reason):
    raise ApplicationError(reason)


def _identifier(value, reason, maximum=128):
    if type(value) is not str or not 1 <= len(value) <= maximum:
        _error(reason)
    first = value[0]
    if not (("A" <= first <= "Z") or ("a" <= first <= "z") or ("0" <= first <= "9")):
        _error(reason)
    for char in value[1:]:
        if not (("A" <= char <= "Z") or ("a" <= char <= "z") or ("0" <= char <= "9") or char in "_.:-"):
            _error(reason)
    return value


def _counter(value, reason, minimum=0, maximum=MAX_COUNTER):
    if type(value) is not int or not minimum <= value <= maximum:
        _error(reason)
    return value


def _topic(node, channel):
    _identifier(node, "INVALID_NODE_ID")
    if channel not in ("hello", "desired", "ack", "reported", "diagnostic"):
        _error("INVALID_CONTROL_CHANNEL")
    return (CONTROL_TOPIC_PREFIX + node + "/" + channel).encode("ascii")


def _json_bytes(value, maximum=MAX_CONTROL_MESSAGE_BYTES):
    try:
        raw = _portable_json(value).encode("utf-8")
    except Exception:
        _error("INVALID_CONTROL_JSON")
    if len(raw) > maximum:
        _error("CONTROL_MESSAGE_TOO_LARGE")
    return raw


def _portable_json(value):
    try:
        return portable_json(value)
    except Exception:
        _error("INVALID_CONTROL_JSON")


def _report_channels(value):
    """Validate status-only channel reports supplied by the scheduler seam.

    A report has no numeric value field.  Probe failures therefore remain a
    status/error code and cannot be converted into a fake zero by this layer.
    """
    if type(value) not in (list, tuple) or not 0 <= len(value) <= MAX_REPORT_CHANNELS:
        _error("INVALID_REPORT_CHANNELS")
    checked = []
    seen = set()
    for item in value:
        if type(item) is not dict:
            _error("INVALID_REPORT_CHANNEL")
        keys = set(item.keys())
        required = {"channel_id", "status"}
        allowed = required | {"error_code", "last_read_at_ms"}
        if not required <= keys or not keys <= allowed:
            _error("INVALID_REPORT_CHANNEL_FIELDS")
        channel_id = _identifier(item["channel_id"], "INVALID_REPORT_CHANNEL_ID")
        if channel_id in seen:
            _error("DUPLICATE_REPORT_CHANNEL_ID")
        seen.add(channel_id)
        status = item["status"]
        if type(status) is not str or status not in ("OK", "TIMEOUT", "READ_ERROR", "DISABLED"):
            _error("INVALID_REPORT_CHANNEL_STATUS")
        channel = {"channel_id": channel_id, "status": status}
        if "error_code" in item:
            error_code = item["error_code"]
            if (
                type(error_code) is not str
                or not 1 <= len(error_code) <= 64
                or not error_code.isascii()
                or not (("A" <= error_code[0] <= "Z") or ("0" <= error_code[0] <= "9"))
            ):
                _error("INVALID_REPORT_ERROR_CODE")
            for char in error_code:
                if not (("A" <= char <= "Z") or ("0" <= char <= "9") or char in "_.:-"):
                    _error("INVALID_REPORT_ERROR_CODE")
            channel["error_code"] = error_code
        if "last_read_at_ms" in item:
            last_read_at_ms = item["last_read_at_ms"]
            _counter(last_read_at_ms, "INVALID_REPORT_LAST_READ_AT", MIN_UNIX_MS, MAX_UNIX_MS)
            channel["last_read_at_ms"] = last_read_at_ms
        checked.append(channel)
    return checked


def utc_ms(clock):
    """Return verified UTC milliseconds, or raise without inventing a time."""
    try:
        epoch = clock.gmtime(0)[0]
        raw = clock.time()
    except Exception:
        _error("CLOCK_UNAVAILABLE")
    if epoch not in (1970, 2000) or type(raw) is not int:
        _error("CLOCK_UNVERIFIED")
    value = raw + (946684800 if epoch == 2000 else 0)
    value *= 1000
    if not MIN_UNIX_MS <= value <= MAX_UNIX_MS:
        _error("CLOCK_OUT_OF_RANGE")
    return value


def _random_token(factory, reason):
    try:
        value = factory()
    except Exception:
        _error(reason)
    return _identifier(value, reason, 128)


class _ReleaseContext:
    """Minimal verified release identity retained across a reboot."""

    __slots__ = ("epoch", "seq", "version", "package_sha256")

    def __init__(self, epoch, seq, version, package_sha256):
        self.epoch, self.seq = epoch, seq
        self.version, self.package_sha256 = version, package_sha256


class Application:
    """Compose the V2 device loops around explicit injected boundaries."""

    def __init__(
        self,
        node_id,
        clock,
        runtime,
        scheduler,
        outbox,
        config_store,
        control_key,
        config_apply,
        config_restore=None,
        download_transport=None,
        capabilities=None,
        control_epoch=1,
        app_slots=None,
        command_min_seq=None,
        command_seq_accept=None,
        release_ack_callback=None,
        command_store=None,
        release_store=None,
        boot_nonce=None,
        boot_id=None,
        nonce_factory=None,
        boot_id_factory=None,
        prepare_interval_ms=PREPARE_INTERVAL_MS,
        hello_interval_ms=HELLO_INTERVAL_MS,
        publish_interval_ms=PUBLISH_INTERVAL_MS,
        publish_limit=8,
        publish_budget_ms=PUBLISH_BUDGET_MS,
        app_version="2.0.0",
        report_channels=None,
        report_interval_ms=REPORT_INTERVAL_MS,
        report_seq=0,
        reboot_callback=None,
        onboarding=None,
    ):
        _identifier(node_id, "INVALID_NODE_ID")
        if not callable(getattr(clock, "ticks_ms", None)):
            _error("CLOCK_INTERFACE_INVALID")
        if not callable(getattr(scheduler, "step", None)):
            _error("SCHEDULER_INTERFACE_INVALID")
        if not callable(getattr(outbox, "enqueue_event", None)):
            _error("OUTBOX_INTERFACE_INVALID")
        if not callable(getattr(config_store, "load", None)) or not callable(
            getattr(config_store, "commit", None)
        ):
            _error("CONFIG_STORE_INTERFACE_INVALID")
        if type(control_key) is not bytes or len(control_key) < 32:
            _error("CONTROL_KEY_INVALID")
        if not callable(config_apply):
            _error("CONFIG_APPLY_INTERFACE_INVALID")
        if download_transport is not None and not callable(getattr(download_transport, "fetch", None)):
            _error("DOWNLOAD_TRANSPORT_INVALID")
        if app_slots is not None and not callable(getattr(app_slots, "install", None)):
            _error("APP_SLOT_INTERFACE_INVALID")
        if command_min_seq is not None and not callable(command_min_seq):
            _error("COMMAND_SEQUENCE_INTERFACE_INVALID")
        if command_seq_accept is not None and not callable(command_seq_accept):
            _error("COMMAND_SEQUENCE_INTERFACE_INVALID")
        if release_ack_callback is not None and not callable(release_ack_callback):
            _error("RELEASE_ACK_INTERFACE_INVALID")
        if reboot_callback is not None and not callable(reboot_callback):
            _error("REBOOT_INTERFACE_INVALID")
        if command_store is not None and not callable(getattr(command_store, "load", None)):
            _error("COMMAND_STORE_INTERFACE_INVALID")
        if report_channels is not None and not callable(report_channels):
            _error("REPORT_CHANNEL_INTERFACE_INVALID")
        self.node_id = node_id
        self.clock = clock
        self.runtime = runtime
        self.scheduler = scheduler
        self.outbox = outbox
        self.config_store = config_store
        self.control_key = control_key
        self.config_apply = config_apply
        self.config_restore = config_restore
        self.download_transport = download_transport
        self.app_slots = app_slots
        self.command_store = command_store
        self.release_store = release_store
        self.command_min_seq = command_min_seq
        self.command_seq_accept = command_seq_accept
        self.release_ack_callback = release_ack_callback or self._queue_release_ack
        self.reboot_callback = reboot_callback
        self.report_channels = report_channels
        self.capabilities = {} if capabilities is None else dict(capabilities)
        _json_bytes(self.capabilities, MAX_CAPABILITY_BYTES)
        self.control_epoch = _counter(control_epoch, "INVALID_CONTROL_EPOCH", 1)
        self.nonce_factory = nonce_factory or self._default_nonce
        self.boot_id_factory = boot_id_factory or self._default_boot_id
        self.boot_nonce = (
            _identifier(boot_nonce, "INVALID_BOOT_NONCE")
            if boot_nonce is not None
            else _random_token(self.nonce_factory, "INVALID_BOOT_NONCE")
        )
        self.boot_id = (
            _identifier(boot_id, "INVALID_BOOT_ID")
            if boot_id is not None
            else _random_token(self.boot_id_factory, "INVALID_BOOT_ID")
        )
        self.prepare_interval_ms = _counter(prepare_interval_ms, "INVALID_PREPARE_INTERVAL", 1, 3600000)
        self.hello_interval_ms = _counter(hello_interval_ms, "INVALID_HELLO_INTERVAL", 1, 3600000)
        self.publish_interval_ms = _counter(publish_interval_ms, "INVALID_PUBLISH_INTERVAL", 1, 3600000)
        self.publish_budget_ms = _counter(publish_budget_ms, "INVALID_PUBLISH_BUDGET", 1, 10000)
        self.report_interval_ms = _counter(report_interval_ms, "INVALID_REPORT_INTERVAL", 1, 3600000)
        self.publish_limit = _counter(publish_limit, "INVALID_PUBLISH_LIMIT", 1, 1000)
        self.app_version = _identifier(app_version, "INVALID_APP_VERSION", 64)
        self.app_package_sha256 = None
        self._derive_slot_identity()
        self.onboarding = onboarding
        self.capabilities["app_version"] = self.app_version
        self.capabilities["diagnostic_read_v1"] = callable(getattr(self.scheduler, "diagnostic_read", None))
        self.capabilities["address_change_v1"] = callable(getattr(self.scheduler, "address_change", None))
        self.capabilities["address_change_v2"] = self.capabilities["address_change_v1"]
        self.capabilities["address_change_hk_th_v1"] = self.capabilities["address_change_v1"]
        if self.app_package_sha256 is not None:
            self.capabilities["app_package_sha256"] = self.app_package_sha256
        _json_bytes(self.capabilities, MAX_CAPABILITY_BYTES)
        self.report_seq = _counter(report_seq, "INVALID_REPORT_SEQUENCE", 0, MAX_COUNTER)
        self.report_cursor = 0
        self.next_ack_seq = 1
        self._ack_cache = {}
        self._release_ack_queue = []
        self._diagnostic_results = []
        self._session_nonce_ready = False
        self._reboot_requested = False
        self._pending_config_epoch = None
        self._trial_release = self._load_trial_release()
        self._recovered_release = self._trial_release
        self._release_wire_ready = False
        self._current_boot_message_ids = []
        self._cloud_evidence_seen = False
        self._trial_health_started_ms = None
        self._trial_health_reported = False
        self._last_channel_read_ms = {}
        self.client = None
        self.clock_trusted = False
        initial_now = self.clock.ticks_ms()
        self.prepare_due_ms = initial_now
        self.hello_due_ms = initial_now
        self.publish_due_ms = initial_now
        self.report_due_ms = initial_now
        self.retry_due_ms = initial_now
        self.upload_pause_until_ms = initial_now
        self.retry_delay_ms = 1000
        self.current = self.config_store.load()
        if self.current is not None:
            self.control_epoch = self.current["epoch"]
        self.current_snapshot = None
        self.last_error = None
        self.last_address_request_id = None
        self.last_address_status = None
        self.last_address_error = None
        self._network_change_requested = False

    def _default_nonce(self):
        return binascii.hexlify(os.urandom(16)).decode("ascii")

    def _default_boot_id(self):
        return binascii.hexlify(os.urandom(16)).decode("ascii")

    def _derive_slot_identity(self):
        """Bind reported/hello version metadata to the selected slot state."""
        if self.app_slots is None:
            return
        try:
            state = self.app_slots.state()
        except Exception:
            _error("APP_SLOT_STATE_INVALID")
        version = state.get("pending_version") or state.get("active_version")
        package_hash = state.get("pending_package_sha256") or state.get("active_package_sha256")
        if version is not None:
            self.app_version = _identifier(version, "INVALID_APP_VERSION", 64)
        if package_hash is not None:
            if (
                type(package_hash) is not str
                or len(package_hash) != 64
                or any(char not in "0123456789abcdef" for char in package_hash)
            ):
                _error("INVALID_APP_PACKAGE_HASH")
            self.app_package_sha256 = package_hash

    def _load_trial_release(self):
        """Recover release identity written before a rebooted TRIAL_BOOT."""
        if self.app_slots is None:
            return None
        try:
            state = self.app_slots.state()
        except Exception:
            _error("CONTROL_SEQUENCE_STATE_INVALID")
        status = state.get("status")
        if status not in ("TRIAL_BOOT", "HEALTHY", "ROLLED_BACK"):
            return None
        bodies = []
        for source in (self.release_store, self.command_store):
            if source is None:
                continue
            try:
                body = _validate_sequence_record(source.load())
            except Exception:
                if source == self.command_store:
                    _error("CONTROL_SEQUENCE_STATE_INVALID")
                continue
            if body is not None and body.get("kind") == "APP_RELEASE":
                bodies.append(body)
        bodies.sort(key=lambda body: (body["epoch"], body["seq"]), reverse=True)
        prefix = "pending_" if status == "TRIAL_BOOT" else "active_"
        for body in bodies:
            matches = (
                (
                    state.get("active_slot") is not None
                    and body["payload_sha256"] != state.get("active_package_sha256")
                )
                if status == "ROLLED_BACK"
                else (
                    body["version"] == state.get(prefix + "version")
                    and body["payload_sha256"] == state.get(prefix + "package_sha256")
                )
            )
            if matches:
                return _ReleaseContext(body["epoch"], body["seq"], body["version"], body["payload_sha256"])
        # An unmatched/stale APP intent is not evidence that the current
        # healthy slot is broken.  It is intentionally ignored.
        return None

    def _persist_release_identity(self, epoch, seq, version, package_sha256):
        """Best-effort per-kind recovery hint written after slot staging."""
        if self.release_store is None:
            return
        try:
            # ConfigStore's monotonic conflict is the duplicate/idempotency
            # guard; an already-recorded identity therefore needs no read.
            self.release_store.commit(
                _json_bytes(_sequence_body(epoch, seq, "APP_RELEASE", package_sha256, version)),
                epoch,
                seq,
            )
        except Exception:
            # The global shared command record was accepted before staging, so
            # it remains the fallback if power is lost between these writes.
            return

    def _ack_sequence(self, key):
        previous = self._ack_cache.get(key)
        if previous is not None:
            return previous[0]
        if self.next_ack_seq > MAX_COUNTER:
            _error("ACK_SEQUENCE_EXHAUSTED")
        sequence = self.next_ack_seq
        self.next_ack_seq += 1
        if len(self._ack_cache) >= 128:
            self._ack_cache.clear()
        self._ack_cache[key] = (sequence, None)
        return sequence

    def _queue_release_ack(self, offer, state, status, error_code=None, cloud_confirmation=None):
        """Queue one release ACK; network publication is flushed cooperatively."""
        if offer is None:
            return
        if state is None:
            state = {}
        destination_slot = state.get("pending_slot") or state.get("active_slot") or "A"
        local_health = (
            "HEALTHY"
            if status == "HEALTHY"
            else (
                "FAILED"
                if status
                in ("DOWNLOAD_FAILED", "VERIFY_FAILED", "BOOT_FAILED", "ROLLED_BACK", "RECOVERY_REQUIRED")
                else "UNKNOWN"
            )
        )
        key = (
            "APP_RELEASE",
            offer.epoch,
            offer.seq,
            offer.version,
            offer.package_sha256,
            destination_slot,
            status,
            local_health,
            error_code,
            cloud_confirmation,
        )
        if any(item[0] == key for item in self._release_ack_queue):
            return
        self._release_ack_queue.append(
            (key, offer, destination_slot, status, local_health, error_code, cloud_confirmation)
        )

    def _notify_release_ack(self, offer, state, status, error_code=None, cloud_confirmation=None):
        callback = self.release_ack_callback
        if callback is None:
            return
        if callback == self._queue_release_ack:
            callback(offer, state, status, error_code, cloud_confirmation)
            return
        if cloud_confirmation is None:
            callback(offer, state, status, error_code)
            return
        try:
            callback(offer, state, status, error_code, cloud_confirmation)
        except TypeError:
            # Preserve older injected callback seams; production's default
            # queue above always retains the cloud flag.
            callback(offer, state, status, error_code)

    def _flush_release_acks(self):
        if self.client is None or not self._session_nonce_ready:
            return
        while self._release_ack_queue:
            key, offer, destination_slot, status, local_health, error_code, cloud_confirmation = (
                self._release_ack_queue[0]
            )
            ack_seq = self._ack_sequence(key)
            raw = _json_bytes(
                release_ack_message(
                    self.node_id,
                    offer.epoch,
                    offer.seq,
                    ack_seq,
                    self.boot_nonce,
                    self.boot_id,
                    offer.version,
                    offer.package_sha256,
                    destination_slot,
                    status,
                    local_health,
                    cloud_confirmation,
                    error_code,
                )
            )
            self._publish(_topic(self.node_id, "ack"), raw)
            self._release_ack_queue.pop(0)

    def _perform_reboot_if_requested(self):
        """Flush the durable pending ACK before invoking the reset boundary."""
        if not self._reboot_requested:
            return None
        self._reboot_requested = False
        if self.reboot_callback is None:
            # A board without a reset hook remains safely staged.  The marker
            # makes the operator/runtime integration requirement explicit and
            # never pretends that a candidate was booted.
            self.last_error = "REBOOT_REQUIRED"
            return "REBOOT_PENDING"
        try:
            self.reboot_callback()
        except Exception:
            self.last_error = "REBOOT_FAILED"
            return "REBOOT_FAILED"
        return "REBOOT_REQUESTED"

    def _maybe_mark_local_healthy(self, scheduler_ok, now):
        """Promote only after a bounded local scheduler/storage window."""
        if self.app_slots is None or self._trial_health_reported:
            return
        try:
            state = self.app_slots.state()
            if state.get("status") != "TRIAL_BOOT":
                self._trial_health_reported = True
                return
            if not scheduler_ok:
                self.app_slots.trial_failure("LOCAL_HEALTH_FAILED")
                self._trial_health_reported = True
                self.last_error = "LOCAL_HEALTH_FAILED"
                self._reboot_requested = True
                return
            if self._trial_health_started_ms is None:
                self._trial_health_started_ms = now
                return
            if self._diff(now, self._trial_health_started_ms) < TRIAL_HEALTH_WINDOW_MS:
                return
            items = getattr(self.outbox, "items", None)
            if type(items) not in (list, tuple) or getattr(self.outbox, "failed", False):
                self.last_error = "LOCAL_STORAGE_UNAVAILABLE"
                return
            healthy = self.app_slots.mark_healthy(state.get("pending_slot"))
        except Exception:
            self.last_error = "LOCAL_HEALTH_PERSIST_FAILED"
            return
        self._trial_health_reported = True
        if self._release_wire_ready and self._trial_release is not None:
            self._notify_release_ack(
                self._trial_release,
                healthy,
                "HEALTHY",
                cloud_confirmation=(True if self._cloud_evidence_seen else None),
            )

    def _maybe_queue_cloud_confirmation(self):
        if (
            not self._cloud_evidence_seen
            or not self._release_wire_ready
            or self._trial_release is None
            or self.app_slots is None
        ):
            return
        try:
            state = self.app_slots.state()
            if state.get("status") != "HEALTHY":
                return
            self._notify_release_ack(
                self._trial_release,
                state,
                "HEALTHY",
                cloud_confirmation=True,
            )
        except Exception:
            self.last_error = "CLOUD_CONFIRMATION_QUEUE_FAILED"

    def _now(self):
        value = self.clock.ticks_ms()
        if type(value) is not int:
            _error("CLOCK_VALUE_INVALID")
        return value

    def _diff(self, current, previous):
        ticks_diff = getattr(self.clock, "ticks_diff", None)
        value = ticks_diff(current, previous) if callable(ticks_diff) else current - previous
        if type(value) is not int:
            _error("CLOCK_DIFF_INVALID")
        return value

    def _deadline(self, now, delay_ms):
        ticks_add = getattr(self.clock, "ticks_add", None)
        value = ticks_add(now, delay_ms) if callable(ticks_add) else now + delay_ms
        if type(value) is not int:
            _error("CLOCK_DEADLINE_INVALID")
        return value

    def _upload_paused(self, now):
        return self._diff(now, self.upload_pause_until_ms) < 0

    def _prepare(self, now):
        if self._diff(now, self.prepare_due_ms) < 0:
            return
        self.prepare_due_ms = self._deadline(now, self.prepare_interval_ms)
        if getattr(self.runtime, "tls_verified", False) is not True:
            self.clock_trusted = False
            self.last_error = "TLS_ADAPTER_UNVERIFIED"
            return
        try:
            prepared = self.runtime.prepare() is True
        except OSError:
            prepared = False
        if not prepared:
            self.clock_trusted = False
            self.last_error = "NETWORK_OR_CLOCK_UNAVAILABLE"
            return
        try:
            utc_ms(self.clock)
        except ApplicationError:
            self.clock_trusted = False
            self.last_error = "CLOCK_UNVERIFIED"
            return
        self.clock_trusted = True

    def _enqueue_scheduler_events(self, now, events):
        if not events:
            return ["NO_SENSOR_EVENTS"]
        if not self.clock_trusted:
            return ["LOCAL_ONLY_CLOCK_UNVERIFIED"]
        try:
            observed_at_ms = utc_ms(self.clock)
        except ApplicationError:
            self.clock_trusted = False
            return ["LOCAL_ONLY_CLOCK_UNVERIFIED"]
        result = []
        for event in events:
            channel_id = event.get("channel_id") if type(event) is dict else None
            if type(channel_id) is str:
                self._last_channel_read_ms[channel_id] = observed_at_ms
            try:
                message_id = self.outbox.enqueue_event(event, observed_at_ms=observed_at_ms)
                if type(message_id) is str:
                    self._current_boot_message_ids.append(message_id)
                    if len(self._current_boot_message_ids) > 1000:
                        self._current_boot_message_ids.pop(0)
                result.append("OBSERVATION_QUEUED")
            except Exception as error:
                if getattr(error, "reason_code", None) == "QUEUE_FULL":
                    result.append("QUEUE_FULL_COLLECTION_PAUSED")
                else:
                    raise
        return result

    def _new_session_nonce(self):
        nonce = _random_token(self.nonce_factory, "INVALID_BOOT_NONCE")
        self.boot_nonce = nonce
        # A reconnect creates a fresh control nonce, but it is still the same
        # boot identity.  Keep ACK sequence monotonic for the boot so the
        # server's (boot_id, ack_seq) journal cannot see a conflicting reuse.
        self._ack_cache = {}
        self._session_nonce_ready = True
        return nonce

    def _reported(self):
        if self.current is None:
            return None, None
        revision = None
        try:
            body = json.loads(self.current["payload"].decode("utf-8"))
            if type(body) is dict and type(body.get("revision")) is int and body["revision"] >= 1:
                revision = body["revision"]
        except Exception:
            revision = None
        return revision, self.current["sha256"]

    def _publish(self, topic, value):
        if self.client is None:
            _error("MQTT_NOT_CONNECTED")
        raw = value if type(value) is bytes else _json_bytes(value)
        if len(raw) > MAX_CONTROL_MESSAGE_BYTES:
            _error("CONTROL_MESSAGE_TOO_LARGE")
        self.client.publish(topic, raw, retain=False, qos=1)

    def _publish_hello(self, now):
        revision, digest = self._reported()
        identity_store = getattr(self.runtime, "credential_store", None)
        if identity_store is not None:
            self.capabilities["credential_migration"] = "HH-CREDENTIAL-MIGRATION-v1"
            self.capabilities["credential_root"] = getattr(
                getattr(self.runtime, "config", None), "CREDENTIAL_ROOT_SCHEMA", "UNAVAILABLE"
            )
            proof = identity_store.proof(self.boot_id, utc_ms(self.clock))
            if proof is not None:
                self._publish(identity_store.topic("proof"), proof)
        if self.last_address_request_id is not None:
            self.capabilities["last_address_request_id"] = self.last_address_request_id
            self.capabilities["last_address_status"] = self.last_address_status
        if self.last_address_error is not None:
            self.capabilities["last_address_error"] = self._safe_report_error(self.last_address_error)
        network_store = getattr(self.runtime, "network_settings", None)
        if network_store is not None:
            self.capabilities.update(network_settings_v1=True, network_mode=self.runtime.network_mode, network_change_busy=network_store.state["pending"] is not None or network_store.state["result"] is not None)
        self.capabilities["local_health"] = (
            "HEALTHY"
            if self.app_slots is not None and self.app_slots.state().get("status") == "HEALTHY"
            else "UNKNOWN"
        )
        if self.onboarding is not None and self.app_package_sha256 is not None:
            from control_runtime import _hmac_sha256
            observed = utc_ms(self.clock)
            parts = ["HH-GATEWAY-ONBOARDING-v1", self.onboarding["session_id"],
                     self.onboarding["install_nonce"], self.node_id, str(self.control_epoch),
                     self.boot_id, self.boot_nonce, self.app_version, self.app_package_sha256,
                     str(self.capabilities["max_devices"]), str(self.capabilities["max_channels"]),
                     str(observed), self.capabilities["local_health"]]
            signature = binascii.hexlify(_hmac_sha256(self.control_key, "\n".join(parts).encode())).decode()
            self.capabilities["onboarding_proof"] = {"session_id": self.onboarding["session_id"],
                "install_nonce": self.onboarding["install_nonce"], "observed_at_ms": observed,
                "signature": signature}
        hello = hello_message(
            self.node_id,
            self.control_epoch,
            self.boot_nonce,
            self.boot_id,
            revision,
            digest,
            self.capabilities,
        )
        self._publish(_topic(self.node_id, "hello"), hello)
        self.hello_due_ms = self._deadline(now, self.hello_interval_ms)

    def _channel_snapshot(self):
        """Read status-only channel evidence from the injected report seam."""
        provider = self.report_channels
        if provider is None:
            return self._default_channel_snapshot()
        try:
            try:
                value = provider()
            except TypeError:
                # A scheduler adapter may prefer to receive the scheduler;
                # this remains an explicit seam rather than dynamic import or
                # executable template content.
                value = provider(self.scheduler)
        except Exception:
            self.last_error = "REPORT_CHANNELS_UNAVAILABLE"
            return None
        if type(value) is dict and set(value.keys()) == {"channels"}:
            value = value["channels"]
        try:
            return _report_channels(value)
        except ApplicationError:
            self.last_error = "REPORT_CHANNELS_INVALID"
            return None

    def _safe_report_error(self, value):
        if type(value) is not str or not 1 <= len(value) <= 64:
            return "READ_ERROR"
        if not (("A" <= value[0] <= "Z") or ("0" <= value[0] <= "9")):
            return "READ_ERROR"
        for char in value:
            if not (("A" <= char <= "Z") or ("0" <= char <= "9") or char in "_.:-"):
                return "READ_ERROR"
        return value

    def _default_channel_snapshot(self):
        """Derive status-only evidence from the scheduler's real state maps."""
        try:
            devices = self.scheduler.devices
            states = self.scheduler.state()
            result = []
            for device in devices:
                state = states[device["asset_id"]]
                error = self._safe_report_error(state.get("last_error"))
                for channel in device["channels"]:
                    channel_id = channel["channel_id"]
                    if device.get("enabled", True) is not True or channel.get("enabled", True) is not True:
                        item = {"channel_id": channel_id, "status": "DISABLED"}
                    elif state.get("healthy") is True and state.get("last_error") is None:
                        item = {"channel_id": channel_id, "status": "OK"}
                    else:
                        status = "TIMEOUT" if "TIMEOUT" in error else "READ_ERROR"
                        item = {"channel_id": channel_id, "status": status, "error_code": error}
                    if channel_id in self._last_channel_read_ms and item["status"] != "DISABLED":
                        item["last_read_at_ms"] = self._last_channel_read_ms[channel_id]
                    result.append(item)
            return _report_channels(result)
        except (KeyError, TypeError, AttributeError):
            self.last_error = "REPORT_SCHEDULER_STATE_UNAVAILABLE"
            return None
        except ApplicationError:
            self.last_error = "REPORT_SCHEDULER_STATE_INVALID"
            return None

    def _report_revision(self):
        revision, _digest = self._reported()
        return 0 if revision is None else revision

    def _report_payload(self, channels):
        if self.report_seq >= MAX_COUNTER:
            _error("REPORT_SEQUENCE_EXHAUSTED")
        sequence = self.report_seq + 1
        queue_pending = getattr(self.outbox, "items", ())
        if type(queue_pending) not in (list, tuple):
            _error("REPORT_QUEUE_STATE_INVALID")
        queue_pending = len(queue_pending)
        if queue_pending > 1000000:
            _error("REPORT_QUEUE_STATE_INVALID")
        return {
            "schema": "HH-DEVICE-REPORT-v1",
            "node": self.node_id,
            "epoch": self.control_epoch,
            "nonce": self.boot_nonce,
            "boot_id": self.boot_id,
            "report_seq": sequence,
            "config_revision": self._report_revision(),
            "app_version": self.app_version,
            "queue_pending": queue_pending,
            "clock_valid": self.clock_trusted,
            "channels": channels,
        }

    def _publish_reported(self, now):
        """Publish one bounded rolling channel-status batch, if supplied."""
        if self._diff(now, self.report_due_ms) < 0:
            return False
        channels = self._channel_snapshot()
        if channels is None:
            # No provider/error evidence is not converted into empty success
            # readings.  Retry the status seam on the next bounded interval.
            self.report_due_ms = self._deadline(now, self.report_interval_ms)
            return False
        if self.report_cursor >= len(channels):
            self.report_cursor = 0
        end = min(self.report_cursor + MAX_REPORT_CHANNELS_PER_FRAME, len(channels))
        batch = channels[self.report_cursor : end]
        payload = self._report_payload(batch)
        raw = _json_bytes(payload, MAX_CONTROL_MESSAGE_BYTES)
        self._publish(_topic(self.node_id, "reported"), raw)
        self.report_seq = payload["report_seq"]
        self.report_cursor = 0 if end >= len(channels) else end
        self.report_due_ms = self._deadline(now, self.report_interval_ms)
        return True

    def _publish_ack(self, manifest, status, error_code=None):
        key = (
            "CONFIG",
            manifest.epoch,
            manifest.seq,
            manifest.revision,
            manifest.payload_sha256,
            status,
            error_code,
        )
        ack_seq = self._ack_sequence(key)
        message = ack_message(
            self.node_id,
            manifest.epoch,
            manifest.seq,
            ack_seq,
            self.boot_nonce,
            self.boot_id,
            manifest.revision,
            manifest.payload_sha256,
            status,
            error_code,
        )
        self._publish(_topic(self.node_id, "ack"), message)

    def _handle_receipt(self, raw):
        try:

            def unique_pairs(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        _error("DUPLICATE_RECEIPT_KEY")
                    result[key] = value
                return result

            try:
                body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
            except TypeError:
                # Older ED1 json ports may omit object_pairs_hook; the exact
                # field/status checks below still fail closed for its result.
                body = json.loads(raw.decode("utf-8"))
        except ApplicationError:
            return
        except Exception:
            return
        if type(body) is not dict:
            return
        if body.get("status") != "RETRY":
            stored = self.outbox.receipt(
                ("huahai/v1/devices/" + self.node_id + "/receipts").encode("ascii"), raw
            )
            message_id = body.get("message_id")
            if stored and body.get("status") == "STORED" and message_id in self._current_boot_message_ids:
                self._current_boot_message_ids.remove(message_id)
                self._cloud_evidence_seen = True
                self._maybe_queue_cloud_confirmation()
            return
        required = {"status", "scope", "node_id", "reason_code", "retry_after_seconds", "retry_until"}
        if set(body.keys()) not in (required, required | {"trace_id"}):
            return
        if (
            body.get("scope") != "NODE"
            or body.get("node_id") != self.node_id
            or body.get("reason_code") != "RATE_LIMIT"
            or type(body.get("retry_after_seconds")) is not int
            or not 1 <= body["retry_after_seconds"] <= 3600
            or type(body.get("retry_until")) is not int
            or not 0 <= body["retry_until"] <= MAX_COUNTER
        ):
            return
        if "trace_id" in body:
            try:
                _identifier(body["trace_id"], "INVALID_RECEIPT_TRACE_ID", 128)
            except ApplicationError:
                return
        now = self._now()
        deadline = self._deadline(now, body["retry_after_seconds"] * 1000)
        if self._diff(deadline, self.upload_pause_until_ms) > 0:
            self.upload_pause_until_ms = deadline

    def _sequence_accept(self, verified, kind, payload_sha256, version=None):
        """Invoke the shared replay callback with backwards-compatible arity."""
        if self.command_seq_accept is None:
            return True
        callback = self.command_seq_accept
        try:
            return callback(verified.epoch, verified.seq, kind, payload_sha256, version) is True
        except TypeError:
            try:
                return callback(verified.epoch, verified.seq, kind, payload_sha256) is True
            except TypeError:
                return callback(verified.epoch, verified.seq) is True

    def _on_message(self, topic, raw):
        if type(topic) is not bytes or type(raw) is not bytes or len(raw) > MAX_CONTROL_MESSAGE_BYTES:
            return
        if topic == _topic(self.node_id, "desired"):
            self._handle_desired(raw)
        elif topic == ("huahai/v1/devices/" + self.node_id + "/receipts").encode("ascii"):
            self._handle_receipt(raw)
        else:
            identity_store = getattr(self.runtime, "credential_store", None)
            if identity_store is not None and identity_store.selected_pending and topic == identity_store.topic("result"):
                identity_store.result(raw)

    def _fetch_download(self, path, grant, reason):
        try:
            try:
                return self.download_transport.fetch(path, grant)
            except TypeError:
                return self.download_transport.fetch(path)
        except Exception:
            _error(reason)

    def _download(self, manifest, grant):
        if self.download_transport is None:
            _error("DOWNLOAD_TRANSPORT_UNAVAILABLE")
        payload = self._fetch_download(manifest.download_path, grant, "CONFIG_DOWNLOAD_FAILED")
        if type(payload) is not bytes:
            _error("CONFIG_DOWNLOAD_TYPE_INVALID")
        if sha256_payload is None or sha256_payload(payload) != manifest.payload_sha256:
            _error("PAYLOAD_HASH_MISMATCH")
        if strict_snapshot_validate is None:
            _error("CONTROL_RUNTIME_UNAVAILABLE")
        strict_snapshot_validate(payload, self.node_id)
        return payload

    def _command_floor(self):
        if self.command_min_seq is not None:
            value = self.command_min_seq()
            return _counter(value, "INVALID_COMMAND_MIN_SEQ")
        current = self.config_store.load()
        return 0 if current is None else current["seq"] + 1

    def stage_app_release(
        self,
        envelope,
        package_manifest,
        package_manifest_raw,
        target_slot=None,
        signed_payload=None,
        download_grant=None,
    ):
        """Verify and stage an APP_RELEASE without declaring it healthy.

        ``package_manifest`` is the separately controlled file manifest.  The
        signed control envelope carries its hash/purpose/sequence; staging is
        delegated to ``AppSlots`` and the slot remains TRIAL_READY until the
        stable launcher records a real reboot/trial boot.  Local health and
        cloud confirmation are separate later facts.
        """
        identity_store = getattr(self.runtime, "credential_store", None)
        if identity_store is not None:
            identity = identity_store.status()
            if identity.get("request_id") and identity.get("committed") is not True:
                _error("IDENTITY_MIGRATION_PENDING")
        network_store = getattr(self.runtime, "network_settings", None)
        if network_store is not None and (network_store.state["pending"] is not None or network_store.state["result"] is not None):
            _error("NETWORK_CHANGE_BUSY")
        if self.app_slots is None or verify_control_envelope is None or verify_release_offer is None:
            _error("APP_SLOT_RUNTIME_UNAVAILABLE")
        current = self.config_store.load()
        expected_epoch = self.control_epoch if current is None else current["epoch"]
        release_offer = None
        if isinstance(envelope, ControlReleaseOffer):
            release_offer = envelope
        elif type(envelope) is dict and envelope.get("kind") == "APP_RELEASE":
            if parse_release_offer is None:
                _error("CONTROL_RUNTIME_UNAVAILABLE")
            release_offer = parse_release_offer(_json_bytes(envelope), self.node_id)
        if release_offer is not None:
            if package_manifest.get("version") != release_offer.version:
                _error("RELEASE_VERSION_MISMATCH")
            if sha256_payload(package_manifest_raw) != release_offer.package_sha256:
                _error("PACKAGE_MANIFEST_HASH_MISMATCH")
            verified = verify_release_offer(
                release_offer,
                self.control_key,
                self.node_id,
                expected_epoch,
                self.boot_nonce,
                self._command_floor(),
                payload=package_manifest_raw if signed_payload is None else signed_payload,
                expected_version=release_offer.version,
            )
        else:
            verified = verify_control_envelope(
                envelope,
                self.control_key,
                self.node_id,
                expected_epoch,
                self.boot_nonce,
                self._command_floor(),
                "APP_RELEASE",
                signed_payload,
            )
        if not self._sequence_accept(
            verified,
            "APP_RELEASE",
            release_offer.package_sha256 if release_offer is not None else verified.payload_sha256,
            release_offer.version if release_offer is not None else None,
        ):
            _error("COMMAND_SEQUENCE_REJECTED")
        state = self.app_slots.install(
            package_manifest,
            target_slot=target_slot,
            manifest_raw=package_manifest_raw,
            download_grant=download_grant,
        )
        self.control_epoch = verified.epoch
        if release_offer is not None:
            self._persist_release_identity(
                verified.epoch,
                verified.seq,
                release_offer.version,
                release_offer.package_sha256,
            )
        return state

    def _handle_recovered_release_offer(self, offer):
        """Acknowledge a persisted release only through its fresh offer.

        The offer from the previous MQTT session is not replayable with the
        new session nonce.  The server therefore sends a newly signed offer
        for the same package after hello; this path verifies and advances that
        offer's shared sequence but never downloads or reinstalls the package.
        """
        context = self._recovered_release
        if context is None or self.app_slots is None:
            return False
        if offer.version != context.version or offer.package_sha256 != context.package_sha256:
            return False
        state = self.app_slots.state()
        status = state.get("status")
        if status not in ("TRIAL_BOOT", "HEALTHY", "ROLLED_BACK"):
            return False
        current = self.config_store.load()
        expected_epoch = self.control_epoch if current is None else current["epoch"]
        verified = verify_release_offer(
            offer,
            self.control_key,
            self.node_id,
            expected_epoch,
            self.boot_nonce,
            self._command_floor(),
            expected_version=offer.version,
        )
        if not self._sequence_accept(verified, "APP_RELEASE", offer.package_sha256, offer.version):
            _error("COMMAND_SEQUENCE_REJECTED")
        self.control_epoch = verified.epoch
        self._trial_release = _ReleaseContext(offer.epoch, offer.seq, offer.version, offer.package_sha256)
        self._release_wire_ready = True
        self._notify_release_ack(
            offer,
            state,
            status,
            cloud_confirmation=(True if status == "HEALTHY" and self._cloud_evidence_seen else None),
        )
        self._recovered_release = None
        return True

    def _handle_desired(self, raw):
        if parse_desired_message is None or verify_control_manifest is None:
            self.last_error = "CONTROL_RUNTIME_UNAVAILABLE"
            return
        manifest = None
        try:
            untrusted = json.loads(raw)
            if untrusted.get("schema") == "HH-NETWORK-CONFIRMED-v1":
                network_store = getattr(self.runtime, "network_settings", None)
                if network_store is not None:
                    network_store.confirm(raw, self.node_id, self.boot_nonce, self.control_key)
                    self.hello_due_ms = self._now()
                return
            desired = parse_desired_message(raw, expected_node=self.node_id)
            if "network" in desired:
                self._handle_network(desired["network"], desired["payload"])
                return
            if "address" in desired:
                self._handle_diagnostic(desired["address"], desired["payload"], True)
                return
            if "diagnostic" in desired:
                self._handle_diagnostic(desired["diagnostic"], desired["payload"])
                return
            if "release" in desired:
                self._handle_release_offer(desired["release"], desired["download_grant"])
                return
            manifest = desired["manifest"]
            grant = desired["download_grant"]
            current = self.config_store.load()
            expected_epoch = self.control_epoch if current is None else current["epoch"]
            command_floor = self._command_floor()
            if manifest.epoch < expected_epoch:
                raise ApplicationError("STALE_CONFIG_EPOCH")
            if current is not None and manifest.epoch == current["epoch"]:
                if manifest.seq < current["seq"]:
                    raise ApplicationError("STALE_CONFIG_SEQUENCE")
                if manifest.seq == current["seq"]:
                    if manifest.payload_sha256 != current["sha256"]:
                        raise ApplicationError("SEQUENCE_PAYLOAD_CONFLICT")
                    if (
                        _json_snapshot_body(current["payload"], self.node_id).get("revision")
                        != manifest.revision
                    ):
                        raise ApplicationError("CONFIG_REVISION_MISMATCH")
                    verify_control_manifest(
                        manifest,
                        self.control_key,
                        self.node_id,
                        current["epoch"],
                        self.boot_nonce,
                        current["seq"],
                        expected_revision=manifest.revision,
                    )
                    if not self._sequence_accept(manifest, "CONFIG", manifest.payload_sha256):
                        raise ApplicationError("COMMAND_SEQUENCE_REJECTED")
                    self.current = current
                    self._publish_ack(manifest, "APPLIED")
                    return
            if manifest.seq < command_floor:
                raise ApplicationError("STALE_CONFIG_SEQUENCE")
            verify_control_manifest(
                manifest,
                self.control_key,
                self.node_id,
                manifest.epoch,
                self.boot_nonce,
                command_floor,
                expected_revision=manifest.revision,
            )
            payload = self._download(manifest, grant)
            snapshot = strict_snapshot_validate(payload, self.node_id)
            if snapshot.get("revision") != manifest.revision:
                raise ApplicationError("CONFIG_REVISION_MISMATCH")
            previous = current
            self._pending_config_epoch = manifest.epoch
            try:
                applied = self.config_apply(snapshot)
            finally:
                self._pending_config_epoch = None
            if applied is not True:
                raise ApplicationError("CONFIG_APPLY_REJECTED")
            try:
                sequence_accepted = self._sequence_accept(manifest, "CONFIG", manifest.payload_sha256)
            except Exception:
                if callable(self.config_restore):
                    self.config_restore(previous)
                raise
            if not sequence_accepted:
                if callable(self.config_restore):
                    self.config_restore(previous)
                raise ApplicationError("COMMAND_SEQUENCE_REJECTED")
            try:
                self.current = self.config_store.commit(payload, manifest.epoch, manifest.seq)
            except Exception:
                if callable(self.config_restore):
                    self.config_restore(previous)
                raise
            self.control_epoch = manifest.epoch
            self.current_snapshot = snapshot
            self._publish_ack(manifest, "APPLIED")
        except Exception as error:
            reason = getattr(error, "reason_code", None)
            if type(reason) is not str or not reason:
                reason = "CONFIG_REJECTED"
            self.last_error = reason
            if manifest is not None and self.client is not None:
                try:  # noqa: SIM105 - ACK failure must not mask primary rejection
                    self._publish_ack(manifest, "REJECTED", reason)
                except Exception:
                    pass

    def _handle_network(self, envelope, payload):
        store = getattr(self.runtime, "network_settings", None)
        identities = getattr(self.runtime, "credential_store", None)
        if (store is None or not self.clock_trusted or self._reboot_requested or self._diagnostic_results
                or self.app_slots is None or self.app_slots.state().get("status") != "HEALTHY"
                or (identities is not None and identities.status().get("request_id") is not None and not identities.status().get("committed"))):
            _error("NETWORK_CHANGE_UNAVAILABLE")
        verify_control_envelope(envelope, self.control_key, self.node_id, self.control_epoch, self.boot_nonce, self._command_floor(), "NETWORK_CHANGE", payload)
        if not self._sequence_accept(envelope, "DIAGNOSTIC_READ", envelope.payload_sha256):
            _error("COMMAND_SEQUENCE_REJECTED")
        store.stage(envelope, payload, self._now(), utc_ms(self.clock), lambda now, delay: self._deadline(now, delay))
        self._network_change_requested = True

    def _network_tick(self, now):
        store = getattr(self.runtime, "network_settings", None)
        if store is None:
            return
        interface_due = getattr(self, "_network_interface_due_ms", None)
        if self._network_change_requested and interface_due is not None and self._diff(now, interface_due) < 0:
            return
        switch = self._network_change_requested
        expired = store.deadline is not None and self._diff(now, store.deadline) >= 0
        if expired or store.rollback_pending:
            try:
                store.finish(False)
            except Exception:
                self.last_error = "NETWORK_ROLLBACK_STORAGE_RETRY"
            profile = store.profile()
            config = getattr(self.runtime, "config", None)
            switch = switch or self.runtime.network_mode != profile["mode"] or getattr(config, "WIFI_SSID", "") != profile["ssid"] or getattr(config, "WIFI_PASSWORD", "") != profile["password"]
        if switch:
            self._disconnect()
            try:
                self.runtime.switch_profile(store.profile())
                self._network_change_requested = False
                self._network_interface_due_ms = None
                self.retry_due_ms = now
                self.retry_delay_ms = 1000
                self.prepare_due_ms = now
            except Exception:
                # Keep acquisition running; recovery uses the previous active
                # profile even if its persistence or interface reset failed.
                try:
                    store.finish(False)
                except Exception:
                    pass
                self.last_error = "NETWORK_INTERFACE_RETRY"
                self._network_change_requested = True
                self._network_interface_due_ms = self._deadline(now, 1000)

    def _flush_network_result(self):
        store = getattr(self.runtime, "network_settings", None)
        if store is not None:
            raw = store.result(self.node_id, self.boot_nonce, self.boot_id, self.control_key)
            if raw is not None:
                self._publish(_topic(self.node_id, "diagnostic"), raw)

    def _handle_diagnostic(self, envelope, payload, address_change=False):
        """Execute a single authenticated read between normal scheduler turns."""
        try:
            network_store = getattr(self.runtime, "network_settings", None)
            if network_store is not None and (network_store.state["pending"] is not None or network_store.state["result"] is not None):
                raise ApplicationError("NETWORK_CHANGE_BUSY")
            if not self.clock_trusted or verify_control_envelope is None:
                raise ApplicationError("CLOCK_UNVERIFIED")
            # _command_floor already returns the inclusive next legal sequence.
            # Raising it again rejects every other freshly signed command.
            floor = self._command_floor()
            if envelope.seq < floor:
                raise ApplicationError("DIAGNOSTIC_SEQUENCE_REPLAY")
            kind = "ADDRESS_CHANGE" if address_change else "DIAGNOSTIC_READ"
            verify_control_envelope(
                envelope, self.control_key, self.node_id, self.control_epoch,
                self.boot_nonce, floor, kind, payload,
            )
            request = json.loads(payload.decode("ascii"))
            expected = ({"request_id", "bus_id", "profile_id", "old_address", "new_address",
                         "expires_at_ms", "isolation_confirmed"} if address_change else
                        {"request_id", "bus_id", "address", "function", "start", "count", "expires_at_ms"})
            if type(request) is not dict or set(request) != expected:
                raise ApplicationError("DIAGNOSTIC_REQUEST_INVALID")
            request_id = _identifier(request["request_id"], "DIAGNOSTIC_REQUEST_INVALID", 64)
            bus_id = _identifier(request["bus_id"], "DIAGNOSTIC_REQUEST_INVALID", 64)
            if address_change:
                if request["profile_id"] not in (
                    "LD758C_ID_0064_V1", "LD764C_ID_0064_V1", "LD764C_ID_0064_V2",
                    "SOIL5_ID_07D0_V1", "HK_TH_ID_000A_V1",
                ):
                    raise ApplicationError("ADDRESS_PROFILE_UNSUPPORTED")
                old_address = _counter(request["old_address"], "ADDRESS_INVALID", 1, 247)
                new_address = _counter(request["new_address"], "ADDRESS_INVALID", 1, 247)
                if old_address == new_address or request["isolation_confirmed"] is not True:
                    raise ApplicationError("ADDRESS_ISOLATION_REQUIRED")
            else:
                address = _counter(request["address"], "DIAGNOSTIC_ADDRESS_INVALID", 1, 247)
                function = _counter(request["function"], "DIAGNOSTIC_FUNCTION_INVALID", 3, 4)
                if function not in (3, 4):
                    raise ApplicationError("DIAGNOSTIC_FUNCTION_INVALID")
                start = _counter(request["start"], "DIAGNOSTIC_START_INVALID", 0, 65535)
                count = _counter(request["count"], "DIAGNOSTIC_COUNT_INVALID", 1, 16)
                if start + count > 65536:
                    raise ApplicationError("DIAGNOSTIC_RANGE_INVALID")
            expires_at = _counter(request["expires_at_ms"], "DIAGNOSTIC_EXPIRY_INVALID")
            now = utc_ms(self.clock)
            if not now < expires_at <= now + 120000:
                raise ApplicationError("DIAGNOSTIC_EXPIRED")
            if not self._sequence_accept(envelope, kind, envelope.payload_sha256):
                raise ApplicationError("COMMAND_SEQUENCE_REJECTED")
        except Exception as error:
            reason = getattr(error, "reason_code", None) or "DIAGNOSTIC_REJECTED"
            self.last_error = reason
            if address_change:
                self.last_address_error = reason
            return
        if address_change:
            self.last_address_request_id = request_id
            self.last_address_status = "VERIFIED"
            self.last_address_error = None
            try:
                status, before, echo, after, probe, attempted, reason = self.scheduler.address_change(
                    bus_id, request["profile_id"], old_address, new_address,
                )
            except Exception as error:
                self.last_address_status = "EXECUTION_ERROR"
                self.last_address_error = getattr(error, "reason_code", None) or "ADDRESS_EXECUTION_ERROR"
                raise
            self.last_address_status = "RESULT_" + status
            self.last_address_error = reason
            result = {
                "schema": "HH-ADDRESS-RESULT-v1", "node": self.node_id,
                "epoch": envelope.epoch, "nonce": envelope.nonce, "boot_id": self.boot_id,
                "seq": envelope.seq, "request_id": request_id,
                "payload_sha256": envelope.payload_sha256, "observed_at_ms": utc_ms(self.clock),
                "status": status, "write_attempted": attempted, "error_code": reason,
                "before_hex": binascii.hexlify(before).decode("ascii") if before is not None else None,
                "write_echo_hex": binascii.hexlify(echo).decode("ascii") if echo is not None else None,
                "after_hex": binascii.hexlify(after).decode("ascii") if after is not None else None,
                "probe_hex": binascii.hexlify(probe).decode("ascii") if probe is not None else None,
            }
            self._diagnostic_results.append(_json_bytes(result))
            return
        raw_frame = None
        reason = None
        try:
            probe = self.scheduler.diagnostic_read(bus_id, address, function, start, count)
            if type(probe) is not dict or set(probe) != {"raw_frame_hex", "error_code"}:
                raise ApplicationError("DIAGNOSTIC_RESULT_INVALID")
            raw_frame = probe["raw_frame_hex"]
            reason = probe["error_code"]
            if type(raw_frame) is not str or len(raw_frame) > 74:
                raise ApplicationError("DIAGNOSTIC_RESULT_INVALID")
            status = "OK" if reason is None else "FAILED"
        except Exception as error:
            status = "FAILED"
            reason = getattr(error, "reason_code", None) or "DIAGNOSTIC_READ_FAILED"
            if type(reason) is not str or len(reason) > 64:
                reason = "DIAGNOSTIC_READ_FAILED"
        result = {
            "schema": "HH-DIAGNOSTIC-RESULT-v1", "node": self.node_id,
            "epoch": envelope.epoch, "nonce": envelope.nonce, "boot_id": self.boot_id,
            "seq": envelope.seq, "request_id": request_id,
            "payload_sha256": envelope.payload_sha256, "status": status,
            "raw_frame_hex": raw_frame, "error_code": reason,
            "observed_at_ms": utc_ms(self.clock),
        }
        self._diagnostic_results.append(_json_bytes(result))

    def _flush_diagnostic_results(self):
        if self.client is None:
            return
        while self._diagnostic_results:
            self._publish(_topic(self.node_id, "diagnostic"), self._diagnostic_results[0])
            self._diagnostic_results.pop(0)

    def _handle_release_offer(self, offer, grant):
        recovered_match = (
            self._recovered_release is not None
            and offer.version == self._recovered_release.version
            and offer.package_sha256 == self._recovered_release.package_sha256
        )
        if recovered_match:
            try:
                if self._handle_recovered_release_offer(offer):
                    return
            except Exception as error:
                self.last_error = getattr(error, "reason_code", None) or "APP_RELEASE_REJECTED"
                return
        if self.download_transport is None:
            _error("DOWNLOAD_TRANSPORT_UNAVAILABLE")
        try:
            package_raw = self._fetch_download(offer.manifest_path, grant, "PACKAGE_DOWNLOAD_FAILED")
            if type(package_raw) is not bytes:
                _error("PACKAGE_MANIFEST_TYPE_INVALID")
            if len(package_raw) > 16 * 1024:
                _error("PACKAGE_MANIFEST_TOO_LARGE")
            try:
                package_manifest = json.loads(package_raw.decode("utf-8"))
            except Exception:
                _error("PACKAGE_MANIFEST_INVALID")
            before_state = self.app_slots.state() if self.app_slots is not None else None
            state = self.stage_app_release(
                offer,
                package_manifest,
                package_raw,
                signed_payload=package_raw,
                download_grant=grant,
            )
            already_healthy = (
                before_state is not None
                and before_state.get("status") == "HEALTHY"
                and before_state.get("active_version") == offer.version
                and before_state.get("active_package_sha256") == offer.package_sha256
            )
            if already_healthy:
                self._trial_release = _ReleaseContext(
                    offer.epoch, offer.seq, offer.version, offer.package_sha256
                )
                self._release_wire_ready = True
                status = "HEALTHY"
            else:
                self._reboot_requested = True
                status = "REBOOT_PENDING"
            if self.release_ack_callback is not None:
                # Staging only makes the inactive slot ready.  The candidate
                # has not been selected or started yet; TRIAL_BOOT is emitted
                # by the stable launcher after the next startup selects it.
                self._notify_release_ack(
                    offer,
                    state,
                    status,
                    cloud_confirmation=(True if status == "HEALTHY" and self._cloud_evidence_seen else None),
                )
        except Exception as error:
            reason = getattr(error, "reason_code", None) or "APP_RELEASE_REJECTED"
            self.last_error = reason
            # A stale prior-session offer has no valid ACK identity under the
            # current nonce.  Wait for the server's fresh signed offer instead
            # of emitting an ACK that the server must reject.
            if recovered_match:
                return
            if self.release_ack_callback is not None:
                try:  # noqa: SIM105 - ACK failure must not mask release rejection
                    self._notify_release_ack(offer, None, "VERIFY_FAILED", reason)
                except Exception:
                    pass

    def _connect(self, now):
        if self._diff(now, self.retry_due_ms) < 0:
            return "NETWORK_BACKOFF"
        try:
            if getattr(self.runtime, "tls_verified", False) is not True:
                return "TLS_ADAPTER_UNVERIFIED"
            self.client = self.runtime.mqtt_factory()
            if not callable(getattr(self.client, "set_callback", None)):
                _error("MQTT_INTERFACE_INVALID")
            self._new_session_nonce()
            self.client.set_callback(self._on_message)
            self.client.connect()
            identity_store = getattr(self.runtime, "credential_store", None)
            if identity_store is not None and identity_store.use_previous:
                self.credential_retry_due_ms = self._deadline(now, 30000)
            if identity_store is not None and identity_store.selected_pending:
                self.client.subscribe(identity_store.topic("result"), qos=1)
            self.client.subscribe(_topic(self.node_id, "desired"), qos=1)
            self.client.subscribe(("huahai/v1/devices/" + self.node_id + "/receipts").encode("ascii"), qos=1)
            recovered = getattr(self.runtime, "transport_success", None)
            if callable(recovered):
                recovered()
            self.retry_delay_ms = 1000
            network_store = getattr(self.runtime, "network_settings", None)
            if network_store is not None and network_store.trial and not network_store.rollback_pending:
                if (self._network_change_requested or network_store.deadline is None
                        or self._diff(self._now(), network_store.deadline) >= 0
                        or self.runtime.network_mode != network_store.profile()["mode"]):
                    _error("NETWORK_TRIAL_EXPIRED")
                network_store.finish(True)
            self._publish_hello(now)
            self._flush_network_result()
            self._flush_release_acks()
            self._flush_diagnostic_results()
            self.publish_due_ms = now
            return "CONNECTED"
        except Exception as error:
            identity_store = getattr(self.runtime, "credential_store", None)
            if identity_store is not None:
                identity_store.connect_failed()
            failure = getattr(self.runtime, "transport_failure", None)
            if callable(failure):
                failure(error)
            self._disconnect()
            self.retry_due_ms = self._deadline(now, self.retry_delay_ms)
            self.retry_delay_ms = min(MAX_RETRY_DELAY_MS, self.retry_delay_ms * 2)
            self.last_error = getattr(error, "reason_code", None) or "NETWORK_RETRY"
            return "NETWORK_RETRY"

    def _disconnect(self):
        client, self.client = self.client, None
        if client is not None and callable(getattr(client, "disconnect", None)):
            try:  # noqa: SIM105 - disconnect cleanup must not mask reconnect handling
                client.disconnect()
            except Exception:
                pass

    def _network(self, now):
        if not self.clock_trusted:
            return "NETWORK_WAIT_CLOCK"
        if self.client is None:
            return self._connect(now)
        identity_store = getattr(self.runtime, "credential_store", None)
        if (identity_store is not None and identity_store.use_previous and
                self._diff(now, getattr(self, "credential_retry_due_ms", now)) >= 0
                and identity_store.retry_pending()):
            self._disconnect()
            return "NETWORK_RETRY"
        try:
            self.client.check_msg()
            self._flush_diagnostic_results()
            if self._diff(now, self.hello_due_ms) >= 0:
                self._publish_hello(now)
                self._flush_network_result()
            if self._diff(now, self.publish_due_ms) >= 0 and not self._upload_paused(now):
                self.outbox.publish_pending(
                    self.client,
                    limit=self.publish_limit,
                    clock=self.clock,
                    time_budget_ms=self.publish_budget_ms,
                )
                self.publish_due_ms = self._deadline(now, self.publish_interval_ms)
            self._flush_release_acks()
            reboot_marker = self._perform_reboot_if_requested()
            if reboot_marker is not None:
                return reboot_marker
            self._publish_reported(now)
            return "CONNECTED"
        except Exception:
            self._disconnect()
            self.retry_due_ms = self._deadline(now, self.retry_delay_ms)
            self.retry_delay_ms = min(MAX_RETRY_DELAY_MS, self.retry_delay_ms * 2)
            return "NETWORK_RETRY"

    def step(self, now_ms=None):
        """Run one bounded cooperative turn and return diagnostic markers."""
        now = self._now() if now_ms is None else _counter(now_ms, "INVALID_NOW_MS")
        markers = []
        # Refresh the bounded board/time prerequisite first.  This call is a
        # separately bounded adapter operation; MQTT reconnect/callback work
        # still happens only after the sensor schedule below.
        self._network_tick(now)
        self._prepare(now)
        # Acquisition precedes all MQTT work.  A reconnect or callback cannot
        # starve a healthy UART schedule.
        scheduler_ok = True
        try:
            sensor_events = self.scheduler.step(now)
            markers.extend(self._enqueue_scheduler_events(now, sensor_events))
        except Exception as error:
            scheduler_ok = False
            markers.append("SCHEDULER_FAILED")
            self.last_error = getattr(error, "reason_code", None) or type(error).__name__
        self._maybe_mark_local_healthy(
            scheduler_ok and "QUEUE_FULL_COLLECTION_PAUSED" not in markers,
            now,
        )
        if self._reboot_requested:
            reboot_marker = self._perform_reboot_if_requested()
            if reboot_marker is not None:
                markers.append(reboot_marker)
                return markers
        markers.append(self._network(now))
        return markers


def _build_runtime(config):
    """Build the single reviewed generic V2 network/TLS/HTTPS adapter."""
    try:
        module = _v2_module("network_runtime", "Runtime")
        return module.Runtime(config)
    except ApplicationError:
        raise
    except Exception:
        _error("RUNTIME_ADAPTER_INVALID")


_SUPPORTED_BAUDRATES = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200)


class _UnavailableDownload:
    def fetch(self, _path, _grant=None):
        _error("DOWNLOAD_TRANSPORT_UNAVAILABLE")


def _bus_settings(bus, reason_prefix="UART"):
    if type(bus) is not dict:
        _error(reason_prefix + "_CONFIG_INVALID")
    required = {"bus_id"}
    allowed = required | {"baudrate", "data_bits", "parity", "stop_bits"}
    if set(bus.keys()) - allowed or not required <= set(bus.keys()):
        _error(reason_prefix + "_CONFIG_INVALID")
    bus_id = _identifier(bus["bus_id"], "INVALID_BUS_ID", 64)
    baudrate = bus.get("baudrate", 9600)
    if type(baudrate) is not int or baudrate not in _SUPPORTED_BAUDRATES:
        _error("INVALID_UART_BAUDRATE")
    data_bits = bus.get("data_bits", 8)
    if type(data_bits) is not int or data_bits != 8:
        _error("INVALID_UART_DATA_BITS")
    parity = bus.get("parity", "N")
    if type(parity) is not str or parity not in ("N", "E", "O"):
        _error("INVALID_UART_PARITY")
    stop_bits = bus.get("stop_bits", 1)
    if type(stop_bits) is not int or stop_bits not in (1, 2):
        _error("INVALID_UART_STOP_BITS")
    return {
        "bus_id": bus_id,
        "baudrate": baudrate,
        "data_bits": data_bits,
        "parity": parity,
        "stop_bits": stop_bits,
    }


def _snapshot_bus_settings(body):
    buses = body.get("buses") if type(body) is dict else None
    if type(buses) is not list or len(buses) != 1:
        _error("MULTIPLE_BUSES_UNSUPPORTED")
    return _bus_settings(buses[0], "SNAPSHOT_BUS")


def _private_bus_settings(config):
    return _bus_settings(
        {
            "bus_id": getattr(config, "UART_BUS_ID", "rs485-1"),
            "baudrate": getattr(config, "UART_BAUDRATE", 9600),
            "data_bits": getattr(config, "UART_DATA_BITS", 8),
            "parity": getattr(config, "UART_PARITY", "N"),
            "stop_bits": getattr(config, "UART_STOP_BITS", 1),
        }
    )


def _configure_uart(uart, settings):
    initializer = getattr(uart, "init", None)
    if not callable(initializer):
        return
    parity = None if settings["parity"] == "N" else 0 if settings["parity"] == "E" else 1
    try:
        initializer(
            baudrate=settings["baudrate"],
            bits=settings["data_bits"],
            parity=parity,
            stop=settings["stop_bits"],
            timeout=20,
        )
    except Exception:
        _error("UART_CONFIGURATION_FAILED")


def _json_snapshot_body(payload, node_id):
    if strict_snapshot_validate is None:
        _error("CONTROL_RUNTIME_UNAVAILABLE")
    strict_snapshot_validate(payload, node_id)
    try:
        body = json.loads(payload.decode("utf-8"))
    except Exception:
        _error("STORED_CONFIGURATION_INVALID")
    if type(body) is not dict:
        _error("STORED_CONFIGURATION_INVALID")
    return body


def _sequence_body(epoch, seq, kind, payload_sha256, version=None):
    return {
        "schema": "HH-CONTROL-SEQUENCE-v1",
        "kind": kind,
        "epoch": epoch,
        "seq": seq,
        "payload_sha256": payload_sha256,
        "version": version,
    }


def _validate_sequence_record(record):
    if record is None:
        return None
    try:
        body = json.loads(record["payload"].decode("utf-8"))
    except Exception:
        _error("CONTROL_SEQUENCE_STATE_INVALID")
    expected = {"schema", "kind", "epoch", "seq", "payload_sha256", "version"}
    if type(body) is not dict or set(body.keys()) != expected:
        _error("CONTROL_SEQUENCE_STATE_INVALID")
    if body.get("schema") != "HH-CONTROL-SEQUENCE-v1":
        _error("CONTROL_SEQUENCE_STATE_INVALID")
    if body.get("kind") not in ("CONFIG", "APP_RELEASE", "DIAGNOSTIC_READ", "ADDRESS_CHANGE"):
        _error("CONTROL_SEQUENCE_STATE_INVALID")
    if body.get("epoch") != record.get("epoch") or body.get("seq") != record.get("seq"):
        _error("CONTROL_SEQUENCE_STATE_INVALID")
    _counter(body.get("epoch"), "INVALID_CONTROL_SEQUENCE_EPOCH")
    _counter(body.get("seq"), "INVALID_CONTROL_SEQUENCE")
    if type(body.get("payload_sha256")) is not str or len(body["payload_sha256"]) != 64:
        _error("CONTROL_SEQUENCE_STATE_INVALID")
    if any(char not in "0123456789abcdef" for char in body["payload_sha256"]):
        _error("CONTROL_SEQUENCE_STATE_INVALID")
    if body["kind"] == "APP_RELEASE":
        _identifier(body.get("version"), "INVALID_RELEASE_VERSION", 64)
    elif body.get("version") is not None:
        _error("CONTROL_SEQUENCE_STATE_INVALID")
    return body


def _state_path(root, value, reason):
    if type(value) is not str or not value or "\x00" in value:
        _error(reason)
    prefix = root.rstrip("/") + "/state/"
    if not value.startswith(prefix) or any(part == ".." for part in value.split("/")):
        _error(reason)
    return value


def run(
    runtime=None,
    root=None,
    config=None,
    clock=None,
    uart=None,
    iterations=None,
    sleep_ms=100,
    download_transport=None,
    app_slots=None,
    command_store=None,
    reboot_callback=None,
):
    """Start a known V2 profile, with a finite ``iterations`` hook for tests.

    The default path reads a private ``device_config`` module and constructs
    only known module names.  Board UART creation and the TLS/MQTT adapter are
    lazy and therefore remain replaceable by CPython test doubles.  A normal
    device run is intentionally unbounded; a test or commissioning script can
    pass ``iterations`` to prove startup without pretending to be a field
    acceptance run.
    """
    if iterations is not None:
        _counter(iterations, "INVALID_ITERATIONS", 1, 1000000)
    _counter(sleep_ms, "INVALID_LOOP_SLEEP", 0, 60000)
    if config is None:
        try:
            import device_config as config
        except ImportError:
            _error("PRIVATE_DEVICE_CONFIG_REQUIRED")
    validator = getattr(config, "validate", None)
    if not callable(validator):
        _error("PRIVATE_DEVICE_CONFIG_INVALID")
    try:
        validator()
    except Exception:
        _error("PRIVATE_DEVICE_CONFIG_INVALID")
    if getattr(config, "UPLOAD_ENABLED", None) is not True:
        _error("UPLOAD_DISABLED")

    # Resolve the V2 dependencies at the runtime boundary.  A host process
    # may have imported the V1 top-level ``mqtt_outbox`` first; accepting that
    # cached class would silently remove the V2 stream-id contract.
    try:
        _refresh_control_runtime()
        config_store_module = _v2_module("config_store", "ConfigStoreError")
        outbox_module = _v2_module("mqtt_outbox", "OutboxError")
        _v2_module("template_codec", "decode_response")
        scheduler_module = _v2_module("scheduler", "SerialScheduler")
        app_slots_module = _v2_module("app_slots", "AppSlotsError")
        ConfigStore = config_store_module.ConfigStore
        Outbox = outbox_module.Outbox
        SerialScheduler = scheduler_module.SerialScheduler
        derive_serial_timing = app_slots_module.derive_serial_timing
        AppSlots = app_slots_module.AppSlots
    except ApplicationError:
        raise
    except Exception:
        _error("V2_RUNTIME_MODULES_UNAVAILABLE")
    node_id = getattr(config, "NODE_ID", None)
    _identifier(node_id, "INVALID_NODE_ID")
    if root is None:
        root = getattr(config, "APP_ROOT", "/ed1")
    if runtime is None:
        try:
            runtime = _build_runtime(config)
        except Exception:
            _error("RUNTIME_ADAPTER_INVALID")
    if clock is None:
        clock = getattr(runtime, "clock", None)
        if clock is None:
            try:
                import time

                clock = time
            except Exception:
                _error("CLOCK_INTERFACE_INVALID")
    try:
        key_hex = config.CONTROL_KEY_HEX
        if type(key_hex) is not str or len(key_hex) != 64:
            raise ValueError
        control_key = binascii.unhexlify(key_hex)
    except Exception:
        _error("CONTROL_KEY_INVALID")
    if root is not None and type(root) is not str:
        _error("INVALID_APP_ROOT")
    state_path = _state_path(
        root,
        getattr(config, "CONFIG_STATE_DIR", root.rstrip("/") + "/state/config"),
        "CONFIG_STATE_PATH_INVALID",
    )
    queue_path = _state_path(
        root,
        getattr(config, "TELEMETRY_QUEUE_PATH", root.rstrip("/") + "/state/telemetry-v2-queue.json"),
        "TELEMETRY_QUEUE_PATH_INVALID",
    )
    store = ConfigStore(state_path)
    try:
        # ConfigStore.load() is intentionally read-only and therefore does not
        # create its parent.  Prepare the already-validated state directory so
        # the first real sensor event can durably enqueue without a missing
        # parent-directory failure.
        store._ensure_directory()
    except Exception:
        _error("CONFIG_STORE_UNAVAILABLE")
    current = store.load()
    devices = []
    config_revision = 1
    config_epoch = getattr(config, "CONTROL_EPOCH", 1)
    current_body = None
    if current is not None:
        try:
            current_body = _json_snapshot_body(current["payload"], node_id)
            devices = current_body["devices"]
            config_revision = current_body["revision"]
            config_epoch = current["epoch"]
        except Exception:
            _error("STORED_CONFIGURATION_INVALID")
    initial_bus = (
        _snapshot_bus_settings(current_body) if current_body is not None else _private_bus_settings(config)
    )
    if uart is None:
        try:
            from machine import UART

            uart = UART(2)
        except Exception:
            _error("UART_INTERFACE_INVALID")
    _configure_uart(uart, initial_bus)
    initial_timing = derive_serial_timing(devices, initial_bus)
    try:
        scheduler = SerialScheduler(
            uart,
            clock,
            devices,
            bus_id=initial_bus["bus_id"],
            config_revision=max(1, config_revision),
            config_epoch=config_epoch,
            timeout_ms=initial_timing[0],
            inter_frame_delay_ms=initial_timing[1],
        )
    except Exception:
        _error("SCHEDULER_CONFIGURATION_INVALID")
    scheduler_holder = {"value": scheduler}
    uart_settings_holder = {"value": initial_bus}
    default_bus_settings = dict(initial_bus)
    holder = {"app": None}

    def current_scheduler():
        return scheduler_holder["value"]

    def configure_snapshot(snapshot):
        new_uart = _snapshot_bus_settings(snapshot)
        new_timing = derive_serial_timing(snapshot["devices"], new_uart)
        old_uart = uart_settings_holder["value"]
        old_scheduler = current_scheduler()
        try:
            _configure_uart(uart, new_uart)
        except Exception:
            try:  # noqa: SIM105 - preserve the original UART fault
                _configure_uart(uart, old_uart)
            except Exception:
                pass
            raise
        try:
            scheduler_epoch = config_epoch
            if holder["app"] is not None:
                scheduler_epoch = (
                    getattr(holder["app"], "_pending_config_epoch", None) or holder["app"].control_epoch
                )
            candidate = SerialScheduler(
                uart,
                clock,
                snapshot["devices"],
                config_revision=snapshot["revision"],
                config_epoch=scheduler_epoch,
                timeout_ms=new_timing[0],
                retry_backoff_ms=old_scheduler.retry_backoff_ms,
                max_backoff_ms=old_scheduler.max_backoff_ms,
                poll_ms=old_scheduler.poll_ms,
                inter_frame_delay_ms=new_timing[1],
                bus_id=new_uart["bus_id"],
                request_builder=old_scheduler.request_builder,
                response_decoder=old_scheduler.response_decoder,
            )
        except Exception:
            try:  # noqa: SIM105 - preserve the original scheduler-construction failure
                _configure_uart(uart, old_uart)
            except Exception:
                pass
            raise
        scheduler_holder["value"] = candidate
        uart_settings_holder["value"] = new_uart
        if holder["app"] is not None:
            holder["app"].scheduler = candidate
        return True

    def apply_snapshot(snapshot):
        return configure_snapshot(snapshot)

    def restore_snapshot(previous):
        try:
            if previous is None:
                body = {
                    "buses": [
                        {
                            "bus_id": default_bus_settings["bus_id"],
                            "baudrate": default_bus_settings["baudrate"],
                            "data_bits": default_bus_settings["data_bits"],
                            "parity": default_bus_settings["parity"],
                            "stop_bits": default_bus_settings["stop_bits"],
                        }
                    ],
                    "devices": [],
                    "revision": 1,
                }
                configure_snapshot(body)
                return
            body = _json_snapshot_body(previous["payload"], node_id)
            configure_snapshot(body)
        except Exception:
            _error("SCHEDULER_RESTORE_FAILED")

    if command_store is None:
        command_store = ConfigStore(root.rstrip("/") + "/state/control-sequence")
    _validate_sequence_record(command_store.load())
    release_store = ConfigStore(root.rstrip("/") + "/state/app-command")

    def command_record():
        return _validate_sequence_record(command_store.load())

    def command_floor():
        latest_config = store.load()
        config_floor = 0 if latest_config is None else latest_config["seq"] + 1
        record = command_record()
        if record is None:
            return config_floor
        if record["kind"] == "CONFIG":
            if (
                latest_config is not None
                and latest_config["epoch"] == record["epoch"]
                and latest_config["seq"] == record["seq"]
                and latest_config["sha256"] == record["payload_sha256"]
            ):
                return max(config_floor, record["seq"] + 1)
            return max(config_floor, record["seq"])
        if record["kind"] in ("DIAGNOSTIC_READ", "ADDRESS_CHANGE"):
            return max(config_floor, record["seq"] + 1)
        if app_slots is not None:
            state = app_slots.state()
            if (
                state.get("active_version") == record.get("version")
                and state.get("active_package_sha256") == record["payload_sha256"]
            ):
                # A lost HEALTHY ACK must be replayable for the exact
                # already-active release.  The verifier's lower bound is
                # inclusive; newer commands still raise the floor above it.
                return max(config_floor, record["seq"])
            if (
                state.get("pending_version") == record.get("version")
                and state.get("pending_package_sha256") == record["payload_sha256"]
            ):
                return max(config_floor, record["seq"])
        return max(config_floor, record["seq"])

    def accept_command(epoch, seq, kind="CONFIG", payload_sha256=None, version=None):
        record = command_record()
        if record is not None:
            if epoch < record["epoch"] or (epoch == record["epoch"] and seq < record["seq"]):
                return False
            if epoch == record["epoch"] and seq == record["seq"]:
                return (
                    record["kind"] == kind
                    and record["payload_sha256"] == payload_sha256
                    and record.get("version") == version
                )
        payload = _json_bytes(_sequence_body(epoch, seq, kind, payload_sha256, version))
        command_store.commit(payload, epoch, seq)
        return True

    outbox = Outbox(queue_path, node_id)
    if app_slots is None:
        transport = download_transport or getattr(runtime, "download_transport", None)
        if transport is None:
            transport = _UnavailableDownload()
        # The reviewed HTTPS adapter advertises its owning Runtime; simple
        # injected/local transports intentionally keep the historical
        # relative-file test seam.  Only the fixed-origin adapter needs the
        # full server APP_RELEASE path below.
        slot_node_id = node_id if getattr(transport, "runtime", None) is not None else None
        app_slots = AppSlots(
            root,
            transport,
            hardware=getattr(config, "HARDWARE", "ED1-V1"),
            vendor_firmware=getattr(config, "VENDOR_FIRMWARE", None),
            config_schema=getattr(config, "CONFIG_SCHEMA", "HH-CONFIG-v1"),
            launcher_version=getattr(config, "LAUNCHER_VERSION", None),
            manual_operator_profile=getattr(config, "MANUAL_OPERATOR_PROFILE", False),
            node_id=slot_node_id,
        )
    if download_transport is None:
        download_transport = getattr(runtime, "download_transport", None)
    if download_transport is None:
        download_transport = getattr(app_slots, "transport", None)
    if download_transport is not None and callable(getattr(download_transport, "fetch", None)):
        # ``main.py`` creates the slot manager before selecting the runtime so
        # that the manager can record TRIAL_BOOT.  Bind the now-verified fixed
        # origin transport to that same manager before any future APP_RELEASE.
        app_slots.transport = download_transport
        if getattr(download_transport, "runtime", None) is not None:
            app_slots.node_id = node_id
    if reboot_callback is None:
        reboot_callback = getattr(runtime, "reboot", None)

    app = Application(
        node_id,
        clock,
        runtime,
        scheduler,
        outbox,
        store,
        control_key,
        apply_snapshot,
        config_restore=restore_snapshot,
        download_transport=download_transport,
        capabilities={"max_devices": 16, "max_channels": 64},
        onboarding=({"session_id": config.ONBOARDING_SESSION_ID,
                     "install_nonce": config.ONBOARDING_INSTALL_NONCE}
                    if getattr(config, "ONBOARDING_SESSION_ID", None) else None),
        control_epoch=config_epoch,
        # A boot identifier is fresh evidence, not a static private-config
        # label.  Direct Application callers may still inject one for tests.
        boot_id=None,
        app_version=getattr(config, "APP_VERSION", "2.0.0"),
        report_channels=getattr(config, "REPORT_CHANNELS_PROVIDER", None),
        app_slots=app_slots,
        command_min_seq=command_floor,
        command_seq_accept=accept_command,
        command_store=command_store,
        release_store=release_store,
        reboot_callback=reboot_callback,
    )
    holder["app"] = app
    count = 0
    last_markers = []
    while iterations is None or count < iterations:
        last_markers = app.step(clock.ticks_ms())
        count += 1
        if iterations is None and sleep_ms:
            clock.sleep_ms(sleep_ms)
    return {
        "application": app,
        "scheduler": current_scheduler(),
        "outbox": outbox,
        "app_slots": app_slots,
        "command_store": command_store,
        "markers": last_markers,
    }


__all__ = (
    "Application",
    "ApplicationError",
    "HELLO_INTERVAL_MS",
    "PREPARE_INTERVAL_MS",
    "PUBLISH_INTERVAL_MS",
    "PUBLISH_BUDGET_MS",
    "REPORT_INTERVAL_MS",
    "ack_message",
    "hello_message",
    "release_ack_message",
    "run",
    "utc_ms",
)
