"""Small, strict Modbus RTU transport for the documented HC devices.

There are no write retries, broadcasts, automatic scans or automatic resets.
PySerial is imported only when an actual serial connection is requested.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Callable

import wire063


class ModbusError(Exception):
    def __init__(self, message: str, *, command_may_have_executed: bool = False):
        super().__init__(message)
        self.command_may_have_executed = command_may_have_executed


class ProtocolError(ModbusError):
    pass


class NoResponse(ModbusError):
    """No reply bytes arrived. Partial replies remain communication errors."""


class ReadBudgetError(ModbusError):
    """A bounded FC03 was withheld. No bytes of this request went on the wire."""


class LineNotQuiet(ProtocolError):
    """The previous response could not be isolated before the next request."""


class DeviceException(ModbusError):
    def __init__(self, code: int):
        super().__init__(f"The device reported Modbus exception 0x{code:02X}.")
        self.code = code


def _integer(value: int, lower: int, upper: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lower <= value <= upper:
        raise ValueError(f"{name} must be an integer from {lower} to {upper}.")
    return value


def validate_address(address: int) -> int:
    _integer(address, 1, 247, "Device address")
    if address == 127:
        raise ValueError("The manufacturer documents broadcast semantics for 0x7F (127). This address is not permitted in this interface.")
    return address


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc


def frame(payload: bytes) -> bytes:
    """Append the CRC once, low byte first."""
    return payload + crc16(payload).to_bytes(2, "little")


def read_request(address: int, register: int, count: int = 1) -> bytes:
    validate_address(address)
    _integer(register, 0, 65535, "Register")
    _integer(count, 1, 125, "Register count")
    if register + count > 65536:
        raise ValueError("The read range exceeds the register limit.")
    return frame(bytes((address, 3)) + register.to_bytes(2, "big") + count.to_bytes(2, "big"))


def write_request(address: int, register: int, value: int) -> bytes:
    validate_address(address)
    _integer(register, 0, 65535, "Register")
    _integer(value, 0, 65535, "Register value")
    return frame(bytes((address, 6)) + register.to_bytes(2, "big") + value.to_bytes(2, "big"))


def decode_response(request: bytes, response: bytes) -> list[int]:
    if len(request) != 8 or request[1] not in (3, 6):
        raise ValueError("Only FC03 and FC06 requests are supported.")
    if len(response) < 5:
        raise ProtocolError("The response frame is incomplete.")
    if frame(response[:-2]) != response:
        raise ProtocolError("The response CRC is invalid.")
    if response[0] != request[0]:
        raise ProtocolError("The response address does not match the requested device.")
    if response[1] == request[1] | 0x80:
        if len(response) != 5:
            raise ProtocolError("The exception response length is invalid.")
        raise DeviceException(response[2])
    if response[1] != request[1]:
        raise ProtocolError("The response function code does not match.")
    if request[1] == 6:
        if response != request:
            raise ProtocolError("The write response register or value does not match the request.")
        return []
    count = int.from_bytes(request[4:6], "big")
    if response[2] != 2 * count or len(response) != 5 + 2 * count:
        raise ProtocolError("The read response data length does not match the request.")
    return [int.from_bytes(response[i:i+2], "big") for i in range(3, 3+2*count, 2)]


_locks: dict[str, threading.RLock] = {}
_lock_registry = threading.Lock()
# Keyed by the same per-port lock held throughout __enter__ to __exit__.
# A STOP identity check opens a new handle after the failed stroke closes.
# The old handle's delayed USB packet can still reach this new handle.
_unsettled = {}
_reports = threading.local()
_NOT_QUIET = "Delayed or unexpected serial data. Request not sent."
_NO_BUDGET = "Read window too short for a complete reply. Query not sent."


def minimum_read_seconds(baudrate: int, count: int) -> float:
    """Minimum useful FC03 window from TX, excluding pre-request RTU silence.

    8N1: 8 bytes out, 5 + 2*count back, plus a 16 ms host/adapter allowance.
    A planning floor only. Do not replace the configured timeout with it.
    """
    return (13 + 2 * count) * 10 / baudrate + .016


def take_isolation():
    """Consume the last inter-frame report on this worker, including across STOP."""
    report = getattr(_reports, "last", None)
    _reports.last = None
    return dict(report) if report is not None else None


def _flag_late_faults(detail, previous, fragment, drained):
    """A delayed fault can veto release. No data here can prove success."""
    raw = fragment + bytes(drained)
    for i, address in enumerate(raw):
        if address != previous[0]:
            continue
        if i + 5 <= len(raw) and raw[i+1] == 0x83 and not crc16(raw[i:i+5]):
            detail.update(exceptionSeen=True, exceptionRaw=raw[i+2])
        # A delayed identity may arrive even after the discriminator's
        # request. A valid five-word identity shape can still flag an alarm.
        if (i + 15 <= len(raw) and raw[i+1:i+3] == b"\x03\x0a"
                and (previous[2:6] == b"\x00\x1b\x00\x05"
                     or raw[i+3:i+5] == bytes((0, address)))
                and not crc16(raw[i:i+15])):
            alarm = int.from_bytes(raw[i+11:i+13], "big")
            if alarm:
                detail.update(alarmSeen=True, alarmRaw=alarm)


def _port_lock(port: str) -> threading.RLock:
    # COM3 / com3 share a lock; POSIX device aliases resolve to the same path.
    key = port.upper() if port.upper().startswith("COM") else os.path.realpath(port)
    with _lock_registry:
        return _locks.setdefault(key, threading.RLock())


def _serial_factory(**kwargs):
    try:
        import serial
    except ImportError as exc:
        raise ModbusError("Serial communication requires pyserial. Install requirements-hardware.txt first.") from exc
    return serial.Serial(**kwargs)


class RTUClient:
    """One serialized session; every transaction has a bounded timeout.

    Opening a session does not write any device register. Session-level locking
    also prevents interleaved messages when pump and valve share one USB adapter.
    A caller must not infer mechanical completion from a valid FC06 echo.
    """
    def __init__(self, port: str, address: int, baudrate: int = 9600,
                 timeout: float = 0.75, serial_factory: Callable | None = None):
        if not isinstance(port, str) or not port.strip() or len(port) > 256:
            raise ValueError("Select a valid serial port.")
        validate_address(address)
        _integer(baudrate, 1200, 115200, "Baud rate")
        if baudrate not in (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200):
            raise ValueError("This baud rate is not supported.")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0.05 <= timeout <= 5:
            raise ValueError("The communication timeout must be between 0.05 and 5 seconds.")
        self.port, self.address, self.baudrate = port.strip(), address, baudrate
        self.timeout = float(timeout)
        self._factory = serial_factory or _serial_factory
        self._lock = _port_lock(self.port)
        self._serial = None
        self._write_attempted = False
        self.reject_pending = False
        self.bound_query = False
        self.tx_bytes = self.rx_bytes = 0
        self.isolation = None
        self._fenced = False
        self._received = None

    def __enter__(self):
        self._lock.acquire()
        try:
            self._fenced = False
            self._session = object()
            self._serial = self._factory(port=self.port, baudrate=self.baudrate,
                                         bytesize=8, parity="N", stopbits=1,
                                         timeout=self.timeout, write_timeout=self.timeout)
        except Exception as exc:
            self._lock.release()
            if isinstance(exc, ModbusError):
                raise
            raise ModbusError(f"Could not open {self.port}: {exc}") from exc
        return self

    def __exit__(self, exc_type, exc, traceback):
        close_error = None
        try:
            if self._serial is not None:
                self._serial.close()
        except Exception as error:
            close_error = error
        finally:
            self._serial = None
            self._lock.release()
        # Preserve the original transaction error instead of hiding its
        # command_may_have_executed flag behind a second close failure.
        if close_error is not None and isinstance(exc,ModbusError):
            exc.close_failed = True
        if close_error is not None and exc_type is None:
            raise ModbusError(f"Could not close the serial port: {close_error}",
                              command_may_have_executed=self._write_attempted) from close_error

    def _read_exact(self, size: int, deadline: float, *, first_bytes: bool = False, capture=None) -> bytes:
        data = bytearray()
        while len(data) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # The write itself can consume a short FC03 window. Only
                # an observed empty receive queue with zero captured bytes
                # qualifies as silence. A queued or partial frame never does.
                if (self.bound_query and first_bytes and not data and
                        getattr(self._serial, "in_waiting", None) == 0):
                    raise NoResponse("The device response timed out or its frame is incomplete.")
                err=ModbusError("The device response timed out or its frame is incomplete.")
                if self.bound_query and first_bytes and not data:
                    err.queued_after_timeout=True
                raise err
            self._serial.timeout = remaining
            block = self._serial.read(size - len(data))
            if not block:
                if first_bytes and not data:
                    # An empty read and a delayed, already queued frame are
                    # not silence. Only a clean receive queue may be retried.
                    if self.bound_query and getattr(self._serial, "in_waiting", None) != 0:
                        raise ProtocolError("Unexpected pending data after a timed-out read.")
                    raise NoResponse("The device response timed out or its frame is incomplete.")
                raise ModbusError("The device response timed out or its frame is incomplete.")
            self.rx_bytes += len(block)
            data.extend(block)
            if self._received is not None:
                self._received.extend(block)
            # Only bytes returned by this read. Never fetch or flush extra
            # data for diagnostics, even on broken, partial or late frames.
            if capture is not None:
                capture[2].extend(block)
        return bytes(data)

    def require_quiet(self):
        """Fail closed on queued bytes during an exclusive stroke. Never flush them."""
        if self.reject_pending or self._fenced:
            try:
                waiting = self._serial.in_waiting
            except Exception as exc:
                raise ModbusError("Could not check the serial receive queue.") from exc
            if waiting != 0:
                if self.isolation is not None:
                    self.isolation.update(quiet=False, pendingBytes=waiting)
                    if not self.reject_pending:
                        raise LineNotQuiet(_NOT_QUIET)
                raise ProtocolError("Extra data followed the expected frame. An address conflict may be present.")

    def quarantine(self, already=b""):
        """On the SAME handle, bound a late response without flushing RX.
        Return at most one candidate for validation by the calling owner.
        A fragment, extra bytes or late exception must veto continuation.
        """
        port=self._serial
        original=getattr(port,"timeout",self.timeout)
        spare=bytearray(already)
        try:
            time.sleep(.080)
            waiting=port.in_waiting
            if type(waiting) is not int or not 0 <= waiting <= 255-len(spare):
                raise LineNotQuiet(_NOT_QUIET)
            port.timeout=0
            while waiting:
                data=port.read(waiting)
                if not 0<len(data)<=waiting:
                    raise LineNotQuiet(_NOT_QUIET)
                spare.extend(data)
                waiting-=len(data)
            time.sleep(.020)
            if port.in_waiting != 0:
                raise LineNotQuiet(_NOT_QUIET)
            return bytes(spare)
        finally:
            port.timeout=original

    def _settle(self, request, gap):
        """Separate a failed FC03 from a fresh query without reusing any RX.

        On a live handle retain *every* pending byte and fail closed. Only the
        independent, newly opened STOP verification may quarantine residual
        bytes before its different-sized FC03. A quiet boundary is mandatory,
        and the STOP identity and echo still have to pass their normal checks.
        """
        marker = _unsettled.get(self._lock)
        if marker is None:
            return False
        failed_at, session, previous, reason, fragment = marker
        start = time.monotonic()
        if not 0 <= start - failed_at < .750:
            _unsettled.pop(self._lock, None)
            return False
        detail = self.isolation = dict(port=self.port, failedRequestHex=previous.hex(" ").upper(),
                                       previousError=reason, quiet=False, pendingBytes=0,
                                       alarmSeen=False, exceptionSeen=False)
        _reports.last = detail
        self._fenced = True
        drained = bytearray()
        try:
            if self.reject_pending:
                self.require_quiet()
            # FC03 does not echo the register. On a live stroke the existing
            # recovery uses a different response size as an extra barrier.
            if (session is self._session and request[1] == 3
                    and request[4:6] == previous[4:6]):
                raise LineNotQuiet(_NOT_QUIET)
            stop_id = (session is not self._session and not self.reject_pending
                       and request[1:6] == b"\x03\x00\x1b\x00\x03"
                       and previous[4:6] != request[4:6])
            # A valve check on the other adapter can already have absorbed
            # this time. Do not restart the full hold for a reopened port.
            time.sleep(max(gap, .020 - (start - failed_at)))
            for attempt in range(3):
                waiting = self._serial.in_waiting
                detail["pendingBytes"] = waiting
                if type(waiting) is int and waiting == 0:
                    detail["quiet"] = True
                    return True
                if self.reject_pending:
                    raise ProtocolError("Extra data followed the expected frame. An address conflict may be present.")
                if (not stop_id or attempt == 2 or type(waiting) is not int
                        or not 0 < waiting <= 255-len(drained)):
                    raise LineNotQuiet(_NOT_QUIET)
                # At most one RTU frame in total. Do not append these bytes
                # to either transaction, or evaluate them as motion evidence.
                previous_timeout = getattr(self._serial, "timeout", self.timeout)
                try:
                    self._serial.timeout = 0
                    while waiting:
                        if time.monotonic() - start > .060:
                            raise LineNotQuiet(_NOT_QUIET)
                        block = self._serial.read(waiting)
                        if not 0 < len(block) <= waiting:
                            raise LineNotQuiet(_NOT_QUIET)
                        drained.extend(block)
                        waiting -= len(block)
                finally:
                    self._serial.timeout = previous_timeout
                time.sleep(max(.016, gap))
        finally:
            _flag_late_faults(detail, previous, fragment, drained)
            detail.update(drainedHex=drained.hex(" ").upper(),
                          elapsedMs=round((time.monotonic() - start)*1000, 3))

    def exchange(self, request: bytes, *, before_send=None) -> list[int]:
        if self._serial is None:
            raise ModbusError("The serial port is not open.")
        if len(request) != 8 or request[0] != self.address or request[1] not in (3, 6) or frame(request[:-2]) != request:
            raise ValueError("The RTU request is invalid.")
        self.tx_bytes = self.rx_bytes = 0
        self.isolation = None
        is_write = request[1] == 6
        bounded = False
        attempted = False
        checking = False
        capture = sent = None
        result = "ok"
        try:
            # A new session discards pre-existing bytes. Within a live stroke
            # no delayed data, including a late alarm, may be discarded.
            gap = max(0.002, 3.5 * 11 / self.baudrate)
            isolated = self._settle(request, gap)
            if not isolated:
                if not self.reject_pending and not self._fenced:
                    self._serial.reset_input_buffer()
                else:
                    self.require_quiet()
                time.sleep(gap)
            self.require_quiet()
            if before_send is not None:
                checking = True
                before_send()
                checking = False
            # A bounded FC03 includes the time spent transmitting the
            # query. A delayed USB write cannot begin a new reply window.
            # A stroke session is read-only after its last target write.
            # Tighten the driver's write bound only if needed, and keep
            # it for subsequent reads instead of reconfiguring per poll.
            bounded = self.bound_query and not is_write
            if bounded:
                floor = minimum_read_seconds(self.baudrate, int.from_bytes(request[4:6], "big"))
                if not self.timeout >= floor:
                    raise ReadBudgetError(_NO_BUDGET)
                start = time.monotonic()
                deadline = start + self.timeout
                latest_send = start + (self.timeout - floor)
                wire_bound = getattr(self._serial, "write_timeout", self.timeout)
                if wire_bound is None or wire_bound > self.timeout:
                    self._serial.write_timeout = self.timeout
                # Guard callbacks and port reconfiguration can take time.
                self.require_quiet()
                if time.monotonic() > latest_send:
                    raise ReadBudgetError(_NO_BUDGET)
            elif isolated or self._fenced:
                self.require_quiet()
            try:
                capture = wire063.begin()
            except Exception:
                capture = None
                wire063.missed()
            # A scheduler stall during diagnostics must not put an impossible
            # request on the wire, or create a fictitious wireTrace entry.
            if isolated or (is_write and self._fenced):
                self.require_quiet()
            if bounded and time.monotonic() > latest_send:
                raise ReadBudgetError(_NO_BUDGET)
            if isolated:
                _unsettled.pop(self._lock, None)
            self._received = bytearray() if bounded else None
            attempted = True
            self._write_attempted = self._write_attempted or is_write
            sent = self._serial.write(request)
            self.tx_bytes = sent if type(sent) is int else None
            if sent != len(request):
                raise ModbusError("The serial write was incomplete. The command was not completed or retried.")
            if not bounded:
                deadline = time.monotonic() + self.timeout
            prefix = self._read_exact(3, deadline, first_bytes=True, capture=capture)
            if prefix[0] != self.address:
                failure = ProtocolError("A response from another device was received. Check the addresses and wiring.")
                failure.unmatched_prefix = bytes(prefix)
                raise failure
            if prefix[1] == request[1] | 0x80:
                expected = 5
            elif prefix[1] == request[1] == 3:
                if prefix[2] != int.from_bytes(request[4:6], "big") * 2:
                    raise ProtocolError("The response data length does not match.")
                expected = 5 + prefix[2]
            elif prefix[1] == request[1] == 6:
                expected = 8
            else:
                raise ProtocolError("The response function code does not match.")
            response = prefix + self._read_exact(expected-3, deadline, capture=capture)
            # Some USB stacks return the final bytes after their timeout.
            # A late frame is neither silence nor a valid in-window sample.
            if (bounded or self._fenced) and time.monotonic() >= deadline:
                err = ModbusError("The device response timed out or its frame is incomplete.")
                if bounded:
                    # Never return a tardy frame as a valid new observation.
                    err.late_frame = response
                raise err
            if getattr(self._serial, "in_waiting", 0):
                raise ProtocolError("Extra data followed the expected frame. An address conflict may be present.")
            return decode_response(request, response)
        except Exception as exc:
            result = type(exc).__name__
            if isinstance(exc, ProtocolError) and exc.args == ("The response CRC is invalid.",):
                result = "CrcMismatch"
            if attempted and bounded and not isinstance(exc, DeviceException):
                _unsettled[self._lock] = (time.monotonic(), self._session, bytes(request), result,
                                          bytes(self._received))
            if checking:
                # Caller interlocks run before serial.write. Retain cancellation,
                # identity, deadline and storage failures without reclassifying
                # them as serial errors or suggesting a write was attempted.
                raise
            if isinstance(exc, ModbusError):
                if is_write and attempted and not isinstance(exc, DeviceException):
                    exc.command_may_have_executed = True
                raise
            raise ModbusError(f"Serial transaction failed: {exc}",
                              command_may_have_executed=is_write and attempted) from exc
        finally:
            if attempted and capture is not None:
                try:
                    wire063.end(capture, self.port, request, sent, result)
                except Exception:
                    # A logging error cannot replace a communication failure.
                    wire063.missed()

    def read_registers(self, register: int, count: int = 1) -> list[int]:
        return self.exchange(read_request(self.address, register, count))

    def write_register(self, register: int, value: int) -> None:
        self.exchange(write_request(self.address, register, value))
