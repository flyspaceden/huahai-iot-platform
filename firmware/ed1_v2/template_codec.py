"""Pure, data-only Modbus RTU template codec for ED1 V2.

The input dictionaries intentionally mirror the host-side ``ReadBlock`` and
``Output`` models.  A template is a description of a read transaction and a
fixed set of decoders; it contains no instruction text.  This module has no
device, network, or persistent-state dependencies, so it can run on the ED1
MicroPython image and on CPython unit tests.

``outputs`` may be the complete template output list.  Decoding a block selects
only outputs whose ``block_id`` matches that block.  The host-side Template
validator remains responsible for validating references between every block
and output; this small device-side codec validates the block and every output
shape it receives before decoding.
"""

import math
import struct


class TemplateCodecError(ValueError):
    """A rejected template, request, or Modbus response."""

    def __init__(self, reason_code):
        self.reason_code = reason_code
        # Avoid absent ValueError.__init__ in the vendor MicroPython build.


class TemplateValidationError(TemplateCodecError):
    """The supplied primitive template cannot be safely interpreted."""


class ModbusFrameError(TemplateCodecError):
    """The supplied response is not a valid response for the request."""


# Short aliases make the boundary convenient for firmware callers while
# retaining the more explicit names for host-side callers and tests.
CodecError = TemplateCodecError
FrameError = ModbusFrameError
TemplateError = TemplateValidationError
SensorError = ModbusFrameError


_BLOCK_KEYS = frozenset(("block_id", "function", "start", "count"))
_OUTPUT_REQUIRED_KEYS = frozenset((
    "channel_key", "metric_code", "unit", "block_id", "register_offset",
    "data_type", "byte_order",
))
_OUTPUT_OPTIONAL_KEYS = frozenset(("scale", "offset", "reject_negative"))
_OUTPUT_KEYS = _OUTPUT_REQUIRED_KEYS | _OUTPUT_OPTIONAL_KEYS

_DATA_WIDTH = {
    "u16": 2,
    "s16": 2,
    "u32": 4,
    "s32": 4,
    "f32": 4,
}

# Each tuple is the index in the wire bytes for canonical A, B, C, D.  The
# canonical order is always big-endian for the selected integer/float width.
_BYTE_ORDER_INDEX = {
    "AB": (0, 1),
    "BA": (1, 0),
    "ABCD": (0, 1, 2, 3),
    "BADC": (1, 0, 3, 2),
    "CDAB": (2, 3, 0, 1),
    "DCBA": (3, 2, 1, 0),
}


def _validation(reason):
    raise TemplateValidationError(reason)


def _frame(reason):
    raise ModbusFrameError(reason)


def _strict_int(value, reason, lower=None, upper=None):
    # ``bool`` is an ``int`` subclass on both CPython and MicroPython.  A
    # boolean in an address/count/function field is always a schema error.
    if type(value) is not int:
        _validation(reason)
    if lower is not None and value < lower:
        _validation(reason)
    if upper is not None and value > upper:
        _validation(reason)
    return value


def _identifier(value, reason):
    if type(value) is not str or not 1 <= len(value) <= 64:
        _validation(reason)
    first = value[0]
    if not (("A" <= first <= "Z") or ("a" <= first <= "z") or
            ("0" <= first <= "9")):
        _validation(reason)
    for char in value[1:]:
        if not (("A" <= char <= "Z") or ("a" <= char <= "z") or
                ("0" <= char <= "9") or char in "_.:-"):
            _validation(reason)
    return value


def _finite_number(value, reason):
    # Keep the accepted scalar set deliberately small.  In particular, bool,
    # strings, decimal objects, and nested structures cannot reach arithmetic.
    if type(value) not in (int, float) or not _is_finite(value):
        _validation(reason)
    return value


def _is_finite(value):
    # Very large Python integers can raise OverflowError when converted by
    # math.isfinite; treat those as non-finite rather than leaking an
    # implementation exception from template validation.
    try:
        return math.isfinite(value)
    except AttributeError:
        # ``isfinite`` is present in current ED1 MicroPython, but retain a
        # tiny fallback for older vendor images.
        try:
            return value == value and value != float("inf") and value != float("-inf")
        except (TypeError, ValueError, OverflowError):
            return False
    except (TypeError, ValueError, OverflowError):
        return False


def _bytes_like(value, error, reason, maximum=None, invalid_reason=None):
    if type(value) is bytes:
        if maximum is not None and len(value) > maximum:
            error(reason)
        return value
    if type(value) is bytearray:
        if maximum is not None and len(value) > maximum:
            error(reason)
        return bytes(value)
    error(invalid_reason if invalid_reason is not None else reason)


def _validate_address(address):
    if type(address) is not int or not 1 <= address <= 247:
        _validation("INVALID_MODBUS_ADDRESS")
    return address


def validate_block(block):
    """Validate and return a primitive ``ReadBlock`` dictionary unchanged.

    Required fields and ranges match ``sensor_configuration.ReadBlock``.  No
    copy or mutation is needed by the codec; callers may safely reuse their
    immutable decoded manifest after this function returns.
    """
    if type(block) is not dict:
        _validation("INVALID_READ_BLOCK")
    if set(block.keys()) != _BLOCK_KEYS:
        _validation("UNKNOWN_READ_BLOCK_KEY")
    _identifier(block["block_id"], "INVALID_BLOCK_ID")
    function = _strict_int(block["function"], "INVALID_MODBUS_FUNCTION")
    if function not in (3, 4):
        _validation("UNSUPPORTED_MODBUS_FUNCTION")
    start = _strict_int(block["start"], "INVALID_REGISTER_START", 0, 65535)
    count = _strict_int(block["count"], "INVALID_REGISTER_COUNT", 1, 125)
    if start + count > 65536:
        _validation("REGISTER_RANGE_OVERFLOW")
    return block


def validate_output(output, block=None):
    """Validate one primitive ``Output`` dictionary.

    ``block`` is optional.  When present, the output's byte span is checked
    against that block's register count; an output for another block is still
    valid because callers may pass a complete template output list.
    """
    if type(output) is not dict:
        _validation("INVALID_OUTPUT")
    keys = set(output.keys())
    if not keys >= _OUTPUT_REQUIRED_KEYS or not keys <= _OUTPUT_KEYS:
        _validation("UNKNOWN_OUTPUT_KEY")
    _identifier(output["channel_key"], "INVALID_CHANNEL_KEY")
    _strict_int(output["metric_code"], "INVALID_METRIC_CODE", 40000, 49999)
    if type(output["unit"]) is not str or not output["unit"]:
        _validation("INVALID_OUTPUT_UNIT")
    _identifier(output["block_id"], "INVALID_OUTPUT_BLOCK_ID")
    register_offset = _strict_int(
        output["register_offset"], "INVALID_REGISTER_OFFSET", 0, 124)
    data_type = output["data_type"]
    if type(data_type) is not str or data_type not in _DATA_WIDTH:
        _validation("UNSUPPORTED_DATA_TYPE")
    byte_order = output["byte_order"]
    if type(byte_order) is not str or byte_order not in _BYTE_ORDER_INDEX:
        _validation("UNSUPPORTED_BYTE_ORDER")
    if len(byte_order) != _DATA_WIDTH[data_type]:
        _validation("BYTE_ORDER_WIDTH_MISMATCH")
    scale = output.get("scale", 1.0)
    offset = output.get("offset", 0.0)
    _finite_number(scale, "INVALID_SCALE")
    _finite_number(offset, "INVALID_OFFSET")
    if scale == 0:
        _validation("ZERO_SCALE_FORBIDDEN")
    reject_negative = output.get("reject_negative", False)
    if type(reject_negative) is not bool:
        _validation("INVALID_REJECT_NEGATIVE")
    if block is not None:
        validate_block(block)
        if output["block_id"] == block["block_id"]:
            width_registers = 1 if _DATA_WIDTH[data_type] == 2 else 2
            if register_offset + width_registers > block["count"]:
                _validation("CHANNEL_OUTSIDE_READ_BLOCK")
    return output


def validate_outputs(outputs, block=None):
    """Validate a list/tuple of primitive output dictionaries.

    Duplicate channel keys are rejected as they would make the result map
    ambiguous.  A complete Template must contain at least one output, as in
    the host-side model.
    """
    if type(outputs) not in (list, tuple) or not 1 <= len(outputs) <= 64:
        _validation("INVALID_OUTPUT_COUNT")
    seen = set()
    for output in outputs:
        validate_output(output, block)
        channel_key = output["channel_key"]
        if channel_key in seen:
            _validation("DUPLICATE_CHANNEL_KEY")
        seen.add(channel_key)
    return outputs


def crc16(data):
    """Return the Modbus RTU CRC16 in wire order (low byte, high byte)."""
    data = _bytes_like(data, _validation, "INVALID_CRC_INPUT")
    value = 0xFFFF
    for byte in data:
        value ^= byte
        for _ in range(8):
            if value & 1:
                value = (value >> 1) ^ 0xA001
            else:
                value >>= 1
    return bytes((value & 0xFF, (value >> 8) & 0xFF))


def build_read_request(address, block):
    """Build a read-only Modbus RTU request for a validated block.

    The function accepts either ``(address, block)`` or ``(block, address)``
    for positional convenience; keyword calls should use the explicit names.
    Only function 03/04 is possible, and register count is capped at 125.
    """
    # Supporting the block-first form keeps this helper easy to use from a
    # scheduler that already has the block in hand, without widening the data
    # accepted by validation.
    if type(address) is dict and type(block) is int:
        address, block = block, address
    _validate_address(address)
    validate_block(block)
    body = bytes((
        address,
        block["function"],
        (block["start"] >> 8) & 0xFF,
        block["start"] & 0xFF,
        (block["count"] >> 8) & 0xFF,
        block["count"] & 0xFF,
    ))
    return body + crc16(body)


# Names used by the V1 driver and by likely firmware callers.  These aliases
# do not create a second implementation or any stateful behavior.
build_request = build_read_request
read_request = build_read_request


def _canonical_bytes(wire, byte_order):
    indexes = _BYTE_ORDER_INDEX[byte_order]
    canonical = bytearray(len(indexes))
    for position in range(len(indexes)):
        canonical[position] = wire[indexes[position]]
    return bytes(canonical)


def _decode_raw(canonical, data_type):
    if data_type == "u16":
        return (canonical[0] << 8) | canonical[1]
    if data_type == "s16":
        value = (canonical[0] << 8) | canonical[1]
        # Explicit two's-complement sign extension.  Do not reinterpret a
        # negative register as a large positive measurement.
        return value - 0x10000 if value & 0x8000 else value
    if data_type == "u32":
        return ((canonical[0] << 24) | (canonical[1] << 16) |
                (canonical[2] << 8) | canonical[3])
    if data_type == "s32":
        value = ((canonical[0] << 24) | (canonical[1] << 16) |
                 (canonical[2] << 8) | canonical[3])
        # Explicit four-byte two's-complement sign extension.
        return value - 0x100000000 if value & 0x80000000 else value
    # _DATA_WIDTH and validation guarantee four bytes here.  struct is present
    # in the ED1 MicroPython runtime and gives IEEE-754 binary32 semantics.
    return struct.unpack(">f", canonical)[0]


def _decode_register_bytes(block, outputs, register_bytes):
    validate_block(block)
    validate_outputs(outputs, block)
    register_bytes = _bytes_like(
        register_bytes,
        _frame,
        "REGISTER_BYTES_LENGTH_MISMATCH",
        maximum=250,
        invalid_reason="INVALID_REGISTER_BYTES",
    )
    if len(register_bytes) != block["count"] * 2:
        _frame("REGISTER_BYTES_LENGTH_MISMATCH")
    result = {}
    block_id = block["block_id"]
    for output in outputs:
        if output["block_id"] != block_id:
            continue
        width = _DATA_WIDTH[output["data_type"]]
        start = output["register_offset"] * 2
        wire = register_bytes[start:start + width]
        # validate_output(block=...) already established this bound, but keep
        # a local guard so this function remains safe if validation changes.
        if len(wire) != width:
            _frame("CHANNEL_BYTES_OUTSIDE_BLOCK")
        canonical = _canonical_bytes(wire, output["byte_order"])
        raw = _decode_raw(canonical, output["data_type"])
        if not _is_finite(raw):
            _frame("RAW_VALUE_NOT_FINITE")
        # Keep host-side preview and device-side values stable at the same
        # precision.  This removes binary-float noise such as 282 * 0.1 while
        # preserving more precision than the platform's registered metrics.
        value = round(raw * output.get("scale", 1.0) + output.get("offset", 0.0), 12)
        if not _is_finite(value):
            _frame("DECODED_VALUE_NOT_FINITE")
        if output.get("reject_negative", False) and value < 0:
            _frame("NEGATIVE_VALUE_REJECTED")
        result[output["channel_key"]] = value
    return result


def decode_register_bytes(block, outputs, register_bytes):
    """Decode the data portion of one validated read block.

    ``register_bytes`` must be exactly ``block['count'] * 2`` bytes.  This is
    useful after a caller has already validated a Modbus frame, and it is also
    the smallest pure function for offline template previews.
    """
    return _decode_register_bytes(block, outputs, register_bytes)


def decode_block(block, outputs, register_bytes):
    """Compatibility name for :func:`decode_register_bytes`."""
    return decode_register_bytes(block, outputs, register_bytes)


def decode_response(frame, address=1, block=None, outputs=None):
    """Validate and decode one complete Modbus RTU response.

    Canonical call form is ``decode_response(frame, address, block, outputs)``.
    ``decode_response(frame, block, outputs)`` is also accepted and uses
    address 1, which is convenient for the known ED1 soil frames.
    """
    # Positional convenience for ``(frame, block, outputs)``.  An address is
    # always an exact integer, while a block is an exact dictionary, so this is
    # unambiguous and still fails closed for malformed input.
    if type(address) is dict:
        if type(outputs) is int:
            # Also accept ``(frame, block, outputs, address)``.
            block, outputs, address = address, block, outputs
        elif outputs is None:
            block, outputs, address = address, block, 1
        else:
            _frame("AMBIGUOUS_RESPONSE_ARGUMENTS")
    _validate_address(address)
    validate_block(block)
    validate_outputs(outputs, block)
    # Check the maximum possible RTU response before converting a bytearray to
    # bytes.  A 125-register read is 255 bytes including address/PDU/CRC;
    # larger input is never a valid response and must not force an allocation.
    frame = _bytes_like(
        frame,
        _frame,
        "MODBUS_FRAME_TOO_LARGE",
        maximum=255,
        invalid_reason="INVALID_MODBUS_FRAME",
    )
    if len(frame) < 5:
        _frame("MODBUS_FRAME_TOO_SHORT")
    if crc16(frame[:-2]) != frame[-2:]:
        _frame("MODBUS_CRC_MISMATCH")
    if frame[0] != address:
        _frame("MODBUS_ADDRESS_MISMATCH")
    function = block["function"]
    if frame[1] == (function | 0x80):
        if len(frame) != 5:
            _frame("MODBUS_EXCEPTION_LENGTH_INVALID")
        _frame("MODBUS_EXCEPTION_" + str(frame[2]))
    if frame[1] != function:
        _frame("MODBUS_FUNCTION_MISMATCH")
    expected_data_length = block["count"] * 2
    if frame[2] != expected_data_length:
        _frame("MODBUS_BYTE_COUNT_MISMATCH")
    if len(frame) != expected_data_length + 5:
        _frame("MODBUS_FRAME_LENGTH_MISMATCH")
    return _decode_register_bytes(block, outputs, frame[3:-2])


__all__ = (
    "CodecError", "FrameError", "ModbusFrameError", "SensorError",
    "TemplateCodecError", "TemplateError", "TemplateValidationError",
    "build_read_request", "build_request", "crc16", "decode_block",
    "decode_register_bytes", "decode_response", "read_request",
    "validate_block", "validate_output", "validate_outputs",
)
