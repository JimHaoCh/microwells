"""Finite-volume RS485 execution with explicit intermittent low-flow dosing.

Position readback is not a flow measurement. No dose replay, refill inside a dose,
or catch-up burst. Optional optical return only on a confirmed P8 waste stroke.
"""
from __future__ import annotations

from copy import deepcopy
from collections import deque
from contextlib import contextmanager, ExitStack, nullcontext
from datetime import datetime, timezone
import math
import re
import threading
import time
import uuid
import weakref

import hardware
import modbus
import service_guard
import telemetry063 as tm
import wire063
import endpoint066
import settled067
import poststop066
from manual034 import (Check, PENDING, PUMP_PENDING, TYPE_ONE, TIMEOUT, FIRST_POLL, POLL_INTERVAL, RECHECK_DELAY)
from modbus import RTUClient, NoResponse, read_request, write_request
from power_guard import PowerGuard
from run_record import RunRecord, encoded, validate_run_id

X1_PUMP = (128, 4, 512, 256, 0)
X1_INVALID = "Verify the X1 profile, original USB adapters and working port before starting."
IDENTITY_CHANGED = "The device identity changed. Check both devices."
PUMP_BUSY = "The pump is not stationary. Check its position and motion state."
VALVE_CHANGED = "Unexpected valve position or target. Further actions were cancelled."
VALVE_TIMEOUT = "Valve confirmation exceeded 8 seconds. No write was retried."
VERIFY_FIRST = "Device verification is required before writing."
PUMP_REVIEW = "Review the pending pump stroke in Manual tests."

ACTIVE = {"preflight", "running", "stopping"}
MONITOR_INTERVAL = 0.5
READ_TIMEOUT = "The device response timed out or its frame is incomplete."
# A second, read-only identity check must fit *inside* the old single
# transaction allowance. These limits are never added to a motion timeout.
READ_WINDOW = 0.75
ENDPOINT_ID_WINDOW = 0.20
# Idle time between complete readback rounds, never a serial timeout.
POLL_PAUSE = 0.060
ZERO_POLL_PAUSE = 0.015
ZERO_POLL_LIMIT = 4
# Cap observer tags, never the endpoint guard. Legacy tags are used only
# when the offline test harness replays a pre-0.7.8 controller version.
COMPARE_ROUNDS = 32
_LEGACY_AB = frozenset(("0.6.10","0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7"))
TRACE_LIMIT = 64
RECOVERY_NOTICE = "A previous hardware run was interrupted. Verify both devices before restarting."
STORAGE_ERROR = "The recovery record could not be updated. Check local storage."
WARNING = "Continuous delivery only. Confirm flow rates and line displacement before starting."
PRIME_WARNING = "Priming uses P8 only for discharge. Check P1 manually before infusion."
PRIME_COMPLETE = "Priming strokes completed. Check for air and prime P1 manually before infusion."
PRIME_ACKS = {"primeRouting", "primeZero", "primeWaste"}
PRIME_FIELDS = {"id", "type", "sourcePort", "wastePort", "volumeUl", "strokeUl", "flowUlMin"}


def _prime_notice(project, text):
    inlets = sorted(p["id"] for p in project["ports"] if p["role"] == "chip")
    return text.replace("P1", " / ".join(f"P{i}" for i in inlets) or "the chip inlet")


class ExecutionError(Exception):
    pass


class PositionExcursion(ExecutionError):
    """A decoded out-of-range pair with a complete adjacent speed/motion response."""


class ZeroMismatch(ExecutionError):
    """A well-formed check failed a required value."""


class Cancelled(ExecutionError):
    pass


def number(value, name, minimum=0, maximum=None, whole=False):
    try:
        valid = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f"{name} must be a finite number.")
    if value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f"{name} is outside the allowed range.")
    if whole and int(value) != value:
        raise ValueError(f"{name} must be a whole number. Hardware volume registers use whole µL; values are not rounded automatically.")
    return int(value) if whole else float(value)


def register_rate(value, name):
    rate = number(value, name, 60, 120)
    if rate not in (60, 120):
        raise ValueError(f"{name} must be 60 or 120 µL/min in this hardware release.")
    return rate


def validate_connection(config, wiring=None):
    if not isinstance(config, dict):
        raise ValueError("Specify a serial port for both devices.")
    for device in ("pump", "valve"):
        entry = config.get(device)
        if not isinstance(entry, dict) or not isinstance(entry.get("port"), str) or not entry["port"].strip():
            raise ValueError("Specify a serial port for both devices.")
        # Construction validates connection parameters without opening a port.
        RTUClient(entry["port"], entry.get("address"), entry.get("baudrate", 9600))
    pump, valve = config["pump"], config["valve"]
    same = pump["port"].strip().casefold() == valve["port"].strip().casefold()
    if wiring not in (None, "isolated", "shared"):
        raise ValueError("Select the current RS485 wiring arrangement first.")
    if same and (wiring == "isolated" or config.get("usbPairing") is not None):
        raise ValueError("Select two different serial ports for the USB adapters.")
    if wiring == "shared" and not same:
        raise ValueError("A shared bus requires the same serial port and baud rate, with different device addresses.")
    if same and (pump["address"] == valve["address"] or pump.get("baudrate", 9600) != valve.get("baudrate", 9600)):
        raise ValueError("Pump and valve on a shared bus must use different addresses and the same baud rate.")


def _validate_chip_rinse(step, ports, capacity):
    """A separate, fixed through-chip operation. Never reinterpret a bypass wash."""
    if set(step) != {"id", "type", "washPort", "chipPort", "volumeUl",
                     "aspirateFlowUlMin", "flowUlMin", "cycles"}:
        raise ValueError("Unexpected chip rinse fields.")
    for key, pid, role in (("washPort", 7, "wash"), ("chipPort", 1, "chip")):
        if type(step[key]) is not int or step[key] != pid or ports[pid]["role"] != role:
            raise ValueError("Chip rinsing requires wash P7 and chip P1.")
    amount = number(step["volumeUl"], "Chip rinse volume", 1, capacity, whole=True)
    cycles = number(step["cycles"], "Chip rinse cycles", 1, 100, whole=True)
    register_rate(step["aspirateFlowUlMin"], "Chip rinse aspiration rate")
    register_rate(step["flowUlMin"], "Chip rinse discharge rate")
    return amount, cycles


def _validate_prime(step, ports, capacity):
    def whole(value, minimum, maximum):
        return type(value) in (int, float) and minimum <= value <= maximum and value == int(value)

    if set(step) != PRIME_FIELDS:
        raise ValueError("The priming step has missing or unexpected fields.")
    if not step["id"].strip() or len(step["id"]) > 128:
        raise ValueError("A step ID is invalid or duplicated.")
    source = step["sourcePort"]
    if (not whole(source, 2, 7) or ports[source]["role"] not in ("reagent", "wash")
            or step["wastePort"] != 8 or ports[8]["role"] != "waste"):
        raise ValueError("Use a reagent or wash source at P2–P7 and waste at P8 for priming.")
    if not whole(step["strokeUl"], 1, capacity):
        raise ValueError("Priming stroke must be a positive whole number of µL within usable capacity.")
    stroke = int(step["strokeUl"])
    if not whole(step["volumeUl"], 1, 100 * stroke):
        raise ValueError("Priming total must be a positive whole number of µL within 100 strokes.")
    if step["flowUlMin"] not in (60, 120):
        raise ValueError("Priming rate must be 60 or 120 µL/min.")


def _prime_strokes(step):
    """Derive the exact stroke sequence from the validated totals on the server."""
    total, stroke = int(step["volumeUl"]), int(step["strokeUl"])
    return tuple(min(stroke, total - offset) for offset in range(0, total, stroke))


def _fits_text(text, limit):
    # HTML input maxlength and JS string lengths count UTF-16 code units.
    return isinstance(text, str) and len(text.encode("utf-16-le")) <= 2 * limit


def _validate_tubing(tubing):
    """Mirror the planner's geometry checks. Never derive a command from tubing."""
    ports = {str(pid) for pid in range(1, 9)}
    if (not isinstance(tubing, dict) or not isinstance(tubing.get("portsCm"), dict)
            or not tubing["portsCm"].keys() <= ports):
        raise ValueError("Tubing settings must include a port length map for P1–P8.")
    overrides = tubing.get("portsDiameterMm", {})
    if not isinstance(overrides, dict) or not overrides.keys() <= ports:
        raise ValueError("Tubing diameter overrides must use physical ports P1–P8.")
    range_error = "Tubing volume is outside the supported numeric range."

    def per_cm(diameter):
        invalid = "Tubing inner diameter must be a positive number in mm."
        try:
            radius = number(diameter, "Diameter") / 2
        except ValueError:
            raise ValueError(invalid) from None
        if diameter == 0:
            raise ValueError(invalid)
        result = math.pi * (radius * radius) * 10
        if not math.isfinite(result) or result <= 0:
            raise ValueError(range_error)
        return result

    def volume(length, ul_per_cm):
        if length is None:
            return 0.0  # Unknown lengths do not contribute to this range check.
        try:
            cm = number(length, "Length")
        except ValueError:
            raise ValueError("Tubing lengths must be nonnegative numbers in cm or blank.") from None
        result = cm * ul_per_cm
        if not math.isfinite(result) or (cm > 0 and result == 0):
            raise ValueError(range_error)
        return result

    default = per_cm(tubing.get("innerDiameterMm"))
    common_diameter = tubing.get("commonDiameterMm")
    common = volume(tubing.get("commonCm"), default if common_diameter is None else per_cm(common_diameter))
    # Include unused ports and overrides whose lengths have not been entered yet.
    by_port = {pid: per_cm(d) for pid, d in overrides.items() if d is not None}
    branches = [volume(cm, by_port.get(pid, default)) for pid, cm in tubing["portsCm"].items()]
    largest, second = sorted(branches + [0.0, 0.0], reverse=True)[:2]
    if not math.isfinite(largest + common + second):
        raise ValueError(range_error)


def _validate_inventory(inventory, ports, required):
    """Check only known balances for this job. Never mutate the saved estimates."""
    fields = {"name", "role", "availableUl", "reserveUl"}
    invalid = "Invalid inventory settings."
    if not isinstance(inventory, dict) or not inventory.keys() <= {str(pid) for pid in ports}:
        raise ValueError(invalid)
    for key, row in inventory.items():
        if (not isinstance(row, dict) or row.keys() != fields
                or not _fits_text(row["name"], 64) or not row["name"].strip()
                or row["role"] not in ("reagent", "wash", "waste")
                or (row["role"] == "waste" and row["reserveUl"] is not None)):
            raise ValueError(invalid)
        available, reserve = row["availableUl"], row["reserveUl"]
        for value in (available, reserve):
            if value is not None and (type(value) not in (int, float) or not 0 <= value <= 2**53 - 1):
                raise ValueError(invalid)
        pid = int(key)
        port = ports[pid]
        if row["name"] != port["name"] or row["role"] != port["role"]:
            continue  # A different fluid or container may now be connected.
        if available is None or not required[pid]:
            continue
        if available - (reserve or 0) < required[pid]:
            if port["role"] == "waste":
                raise ValueError(f"Insufficient waste capacity at P{pid}.")
            raise ValueError(f"Insufficient usable volume at P{pid}.")


def validate_project(project, acknowledgements, *, _usage=None):
    """Server-side validation; never accepts client-supplied hardware commands."""
    if not isinstance(project, dict) or project.get("format") != "microwell-workflow" or type(project.get("version")) is not int or project["version"] != 1:
        raise ValueError("This protocol format is not supported.")
    if "experiment" in project:
        experiment = project["experiment"]
        limits = {"id": 64, "chipId": 64, "operator": 64, "notes": 500}
        if (not isinstance(experiment, dict) or experiment.keys() != limits.keys()
                or any(not _fits_text(experiment[key], limit)
                       for key, limit in limits.items()) or not experiment["id"].strip()):
            raise ValueError("Invalid experiment details.")
    steps = project.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 500:
        raise ValueError("A protocol must contain 1–500 steps.")
    if any(isinstance(step, dict) and step.get("type") == "prime" for step in steps):
        if len(steps) != 1:
            raise ValueError("Run priming separately from the protocol.")
        if (not isinstance(acknowledgements, dict) or set(acknowledgements) != PRIME_ACKS
                or any(value is not True for value in acknowledgements.values())):
            raise ValueError("Confirm the priming route, pump zero position and waste outlet before starting.")
    elif (not isinstance(acknowledgements, dict) or not PRIME_ACKS.isdisjoint(acknowledgements)
          or any(acknowledgements.get(k) is not True for k in ("routing", "primed", "pulsed"))):
        raise ValueError("Confirm all three conditions: port routing and outlets, zero position and line priming, and direction, rate and line displacement.")
    config = project.get("hardware")
    if not isinstance(config, dict) or config.get("capacityUl") != 250:
        raise ValueError("Only this 250 µL device configuration is supported.")
    capacity = number(config.get("usableCapacityUl"), "Usable capacity", 0.000001, 250)
    endpoint066.tolerance(config)
    validate_connection(config)
    if "tubing" in config:
        _validate_tubing(config["tubing"])
    entries = project.get("ports")
    if not isinstance(entries, list) or len(entries) != 8:
        raise ValueError("All eight physical ports are required.")
    ports, names = {}, set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("The port data format is invalid.")
        pid = number(entry.get("id"), "Port ID", 1, 8, whole=True)
        if pid in ports or entry.get("role") not in ("reagent", "wash", "chip", "waste", "unused"):
            raise ValueError("A port ID is duplicated or its role is invalid.")
        name = entry.get("name")
        if not isinstance(name, str) or len(name) > 64:
            raise ValueError("Port names must be text with at most 64 characters.")
        if entry["role"] != "unused":
            import unicodedata
            key = unicodedata.normalize("NFKC", name.strip()).casefold()
            if not key or key in names:
                raise ValueError("Every active port must have a unique name.")
            names.add(key)
        ports[pid] = entry
    ids, expanded = set(), 0
    # Each port has a single validated role. Sources consume liquid, while
    # waste ports consume headroom only on direct discharges, never via chip.
    required = {pid: 0 for pid in ports}

    def ref(step, key, role):
        pid = number(step.get(key), key, 1, 8, whole=True)
        if ports[pid]["role"] != role:
            raise ValueError(f"The role of P{pid} does not match this step.")

    def volume(value, label, allow_zero=False):
        return number(value, label, 0 if allow_zero else 1, capacity, whole=True)

    for step in steps:
        if not isinstance(step, dict) or not isinstance(step.get("id"), str) or not step["id"] or step["id"] in ids:
            raise ValueError("A step ID is invalid or duplicated.")
        ids.add(step["id"])
        if step.get("type") == "prime":
            _validate_prime(step, ports, capacity)
            required[step["sourcePort"]] += int(step["volumeUl"])
            required[8] += int(step["volumeUl"])
            expanded += 4 * len(_prime_strokes(step))
        elif step.get("type") == "infuse":
            ref(step, "sourcePort", "reagent"); ref(step, "chipPort", "chip")
            dose = volume(step.get("volumeUl"), "Target volume")
            transition = volume(step.get("transitionUl"), "Line displacement", True)
            if dose + transition > capacity:
                raise ValueError("Target volume plus line displacement exceeds usable capacity. Refilling within a step is not supported.")
            if step.get("flowUlMin") not in (60, 120):
                raise ValueError("Select 60 or 120 µL/min for continuous delivery. Low-rate pulses are disabled.")
            register_rate(step.get("flowUlMin"), "Continuous delivery rate")
            number(step.get("pulseVolumeUl", 1), "Pulse volume", 1, 250, whole=True)
            register_rate(step.get("aspirateFlowUlMin"), "Aspiration rate")
            conditioning = volume(step.get("conditioningUl", 0), "Reagent conditioning volume", True)
            cycles = number(step.get("conditioningCycles", 0), "Reagent conditioning cycles", 0, 100, whole=True)
            if bool(conditioning) != bool(cycles):
                raise ValueError("Reagent conditioning volume and cycles must both be zero, or both be greater than zero.")
            if cycles:
                ref(step, "wastePort", "waste")
                required[step["wastePort"]] += conditioning * cycles
            required[step["sourcePort"]] += dose + transition + conditioning * cycles
            expanded += 4 + cycles * 4
        elif step.get("type") == "chip_rinse":
            amount, cycles = _validate_chip_rinse(step, ports, capacity)
            required[7] += amount * cycles
            expanded += 4 * cycles
        elif step.get("type") == "wash":
            ref(step, "washPort", "wash"); ref(step, "wastePort", "waste")
            wash = volume(step.get("volumeUl"), "Wash volume")
            cycles = number(step.get("cycles"), "Wash cycles", 1, 100, whole=True)
            register_rate(step.get("flowUlMin"), "Wash discharge rate")
            register_rate(step.get("aspirateFlowUlMin"), "Wash aspiration rate")
            required[step["washPort"]] += wash * cycles
            required[step["wastePort"]] += wash * cycles
            expanded += cycles * 4
        elif step.get("type") == "checkpoint":
            if (set(step) != {"id", "type", "label"} or not step["id"].strip() or not _fits_text(step["id"], 128)
                    or not _fits_text(step["label"], 120) or not step["label"].strip()):
                raise ValueError("Invalid manual checkpoint.")
            expanded += 1
        elif step.get("type") == "wait":
            number(step.get("durationSec"), "Wait duration in seconds", 0, 604800)
            expanded += 1
        else:
            raise ValueError("Unknown step type.")
    if expanded > 10000:
        raise ValueError("The expanded protocol contains too many actions.")
    if "inventory" in project:
        _validate_inventory(project["inventory"], ports, required)
    # Reject non-UTF8 or non-finite data before it reaches the control worker.
    encoded([project, acknowledgements])
    if _usage is not None:
        _usage.update(required)
    return deepcopy(project)


def _x1_profile(config, check=None, *, review=False):
    """The transient Check is issued by a fresh manual read, never from a file."""
    validate_connection(config, "isolated")
    pairing = config.get("usbPairing")
    if (config.get("pumpModel") != hardware.PUMP_MODEL or
            config.get("valveModel") != hardware.VALVE_MODEL or config.get("capacityUl") != 250 or
            not isinstance(pairing, dict) or set(pairing) != {"pump", "valve"}):
        raise ExecutionError(X1_INVALID)
    for device in ("pump", "valve"):
        endpoint, binding = config[device], pairing[device]
        if (not isinstance(binding, dict) or endpoint["address"] != 128 or
                endpoint.get("baudrate", 9600) != 9600 or
                not re.fullmatch(r"COM[1-9][0-9]{0,3}", endpoint["port"].strip().upper()) or
                not isinstance(binding.get("port"), str) or
                binding["port"].casefold() != endpoint["port"].strip().casefold() or
                binding.get("address") != 128 or binding.get("baudrate") != 9600):
            raise ExecutionError(X1_INVALID)
    if not review and (type(check) is not Check or check.valve != TYPE_ONE or
                       check.pump != X1_PUMP or check.binding != pairing or
                       type(check.position) is not int or not 1 <= check.position <= 8):
        raise ExecutionError(X1_INVALID)


def _stop_write_prevented(error):
    # A Modbus exception may be the response to a transmitted FC06. The
    # absence of execution does not prove that a STOP was never sent.
    return (not isinstance(error, modbus.DeviceException)
            and getattr(error, "command_may_have_executed", None) is False)


def _blocked_review(status, groups, port, speed):
    """Validate the two inspected reports before *manual* no-STOP release.

    All rows must belong to a later, independent observation. The desktop
    checks the seals, local workspace and operator consent and rechecks those
    in the final veto. These rows do not replace the Runner's own fresh reads.
    """
    tx = status.get("faultTransaction")
    if not (status.get("state") == "fault" and status.get("faultDevice") == "pump"
            and status.get("stopAttempted") is True and status.get("stopAcknowledged") is False
            and status.get("stopWritePrevented") is True and type(status.get("stopError")) is str
            and status["stopError"].strip() and "Modbus exception" not in status["stopError"]
            and "postStopReadback" not in status
            and "postStopPosition" not in status and status.get("valvePort") == port
            and not any(status.get(k) for k in ("storageError","powerWarning","postStopWarning",
                "positionAnomaly","primeCount","level2Blocked","autoP8HomeUnconfirmed"))
            and type(tx) is dict and tx.get("function") == 3 and "mayHaveExecuted" not in tx
            and tx.get("errorClass") in ("NoResponse","ProtocolError","LineNotQuiet","ModbusError","ReadBudgetError")
            and (tx.get("register"),tx.get("count")) in ((27,5),(29,1),(3,2),(7,2),(3,1),(4,1),(7,1),(8,1))
            and type(groups) is tuple and len(groups) == 2):
        return False
    expected = dict(pump=list(X1_PUMP),valve=list(TYPE_ONE),valvePort=port,valveTarget=port,
                    positionRaw=0,targetRaw=0,speedRaw=speed,motion=0)
    try:
        last = datetime.fromisoformat(status["stopResultAt"])
        if last.tzinfo is None:
            return False
        for group in groups:
            if type(group) is not list or len(group) != 6:
                return False
            for row in group:
                if (type(row) is not dict or row.keys() != expected.keys() | {"at"}
                        or encoded({k:row[k] for k in expected}) != encoded(expected)):
                    return False
                stamp = datetime.fromisoformat(row["at"])
                if stamp.tzinfo is None or stamp <= last:
                    return False
                last = stamp
        return last <= datetime.now(timezone.utc)
    except (ValueError, TypeError, OverflowError, KeyError):
        return False


def _retry_window(baudrate, register):
    """Reserve the actual FC03 sequence, including the gaps before TX.

    Silent ID -> valve ID/position, pump type, ID, position and motion.
    Silent pair -> pump ID + 4 singletons, valve ID and position.
    USB enumeration, cancellation checks and host scheduling need slack.
    A data miss may also require waiting for the line to settle. A valve
    poll overlaps that wait in the identity case. This is a reservation,
    never an extension or an estimate of how much liquid was delivered.
    """
    identity = register == 27
    widths = (5, 2, 1, 5, 2, 2) if identity else (5, 1, 1, 1, 1, 5, 2)
    gap = max(.002, 3.5 * 11 / baudrate)
    return (.025 if identity else .045) + sum(
        gap + modbus.minimum_read_seconds(baudrate, count) for count in widths)


class SerialDriver:
    def __init__(self, config, *, x1_check=None):
        self.config = deepcopy(config)
        self._usb_checked = None
        self._identity = {}
        self._ready = False
        self._review_only = False
        self._strict_readback = False
        self._clock = time.monotonic
        self._cancel = None
        self.readback_deadline = None
        self.valve_echo = None
        self.pump_motion = None
        self.pump_speed = None
        self._stroke_buses = {}
        self._owner = None
        self._limit = None
        self._identity_window = None
        self._reserve_retry = False
        self.isolated_alert = False
        self._comm_context = self._comm_gap = None
        self._fence_stop = False
        self._idle_stop_consumed = False
        self._split_pump = False
        self._ambiguous_single = False
        self._position_pair = None
        self._probe_data = False
        self._position_at = {}
        self.position_excursion = None
        self.trace = deque(maxlen=TRACE_LIMIT)
        self._origin = self._clock()
        self._x1 = x1_check is not None
        if self._x1:
            _x1_profile(self.config, x1_check)
            self._identity = {"pump": X1_PUMP, "valve": TYPE_ONE}

    def x1_review_only(self):
        """Recovery permits reads at P0 but cannot confer permission to write."""
        _x1_profile(self.config, review=True)
        self._x1 = self._review_only = True
        self._identity = {"pump": X1_PUMP, "valve": TYPE_ONE}

    def monitor(self, clock, check_cancel):
        self._clock = clock
        self._cancel = check_cancel
        self._origin = clock()

    @contextmanager
    def stroke_sessions(self):
        """A verified dual-adapter stroke owns both handles until it stops.

        No change for shared-bus installations. Close both before entering
        the independently verified STOP path, even if the wire disconnected.
        """
        if not self._x1:
            yield
            return
        if self._stroke_buses or not self._ready or self._review_only:
            raise ExecutionError(VERIFY_FIRST)
        self._check_pairing()
        with ExitStack() as stack:
            buses = {}
            for device in ("pump", "valve"):
                buses[device] = stack.enter_context(self._open(device))
                buses[device].reject_pending = True
            self._owner, self._stroke_buses = threading.get_ident(), buses
            try:
                yield
            finally:
                self._owner, self._stroke_buses = None, {}

    @contextmanager
    def read_window(self, deadline, identity_window=None, *, probe_data=False, reserve_retry=False):
        outer, cap = self._limit, self._identity_window
        self._limit = min(outer, deadline) if outer is not None else deadline
        saved_probe, self._probe_data = self._probe_data, probe_data
        saved_retry, self._reserve_retry = self._reserve_retry, reserve_retry
        self._identity_window = identity_window
        try:
            yield
            # Pairing and OS calls after the final byte also consume time.
            if self._clock() >= self._limit:
                raise ExecutionError(READ_TIMEOUT)
        finally:
            self._limit, self._identity_window = outer, cap
            self._probe_data = saved_probe
            self._reserve_retry = saved_retry

    def _trace(self, operation, started, **record):
        """No file I/O on the active motion path. Times use a monotonic clock."""
        self.trace.append(dict(operation=operation, offsetMs=round((started-self._origin)*1000, 3),
                               durationMs=round((self._clock()-started)*1000, 3), **record))

    def _exchange(self, bus, frame, before):
        started = self._clock()
        record = dict(port=bus.port, address=bus.address, function=frame[1],
                      register=int.from_bytes(frame[2:4], "big"))
        field = "count" if frame[1] == 3 else "requestedValue"
        record[field] = int.from_bytes(frame[4:6], "big")
        def guard():
            before()
            record["sendOffsetMs"] = round((self._clock()-self._origin)*1000, 3)
            record["timeoutMs"] = round(bus.timeout*1000, 3)
        try:
            result = bus.exchange(frame, before_send=guard)
            record["reply"] = result if frame[1] == 3 else "echo"
            return result
        except Exception as exc:
            record["errorClass"] = type(exc).__name__
            raise
        finally:
            isolation = getattr(bus, "isolation", None)
            if isolation:
                record["isolation"] = isolation
                if (isolation.get("alarmSeen") or isolation.get("exceptionSeen")
                        or (not isolation.get("quiet") and isolation.get("pendingBytes"))):
                    self.isolated_alert = True
            if bus.tx_bytes == 0 and "sendOffsetMs" in record:
                record["guardOffsetMs"] = record.pop("sendOffsetMs")
            record["txBytes"] = bus.tx_bytes
            record["rxBytes"] = bus.rx_bytes
            self._trace("exchange", started, **record)

    def _check_pairing(self, *, periodic=False):
        if "usbPairing" not in self.config:
            return
        if periodic and self._usb_checked is not None and self._clock() - self._usb_checked < MONITOR_INTERVAL:
            return
        hardware.verify_pairing(self.config)
        self._usb_checked = self._clock()

    def _check_read(self, bus, register):
        # Check after the RTU silent interval on every transaction. A read of
        # identity may fit the deadline even though the position read cannot.
        if self._cancel:
            self._cancel()
        if self.readback_deadline is not None:
            remaining = self.readback_deadline - self._clock()
            if remaining <= 0:
                raise ExecutionError(VALVE_TIMEOUT)
            bus.timeout = min(bus.timeout, remaining)
        if self._limit is not None:
            remaining = self._limit - self._clock()
            if remaining <= 0:
                raise ExecutionError(READ_TIMEOUT)
            bus.timeout = min(bus.timeout, remaining)
        if self._identity_window is not None and register == 0x001B:
            bus.timeout = min(bus.timeout, self._identity_window)
        if self._probe_data and register in (3, 4, 7, 8) and not self.position_excursion:
            # Leave room for fresh, differently sized replies and the valve.
            bus.timeout = min(bus.timeout, endpoint066.PROBE_SECONDS)
        if (self._reserve_retry and self._limit is not None and not self.position_excursion
                and register in (27, 3, 7)):
            # The first query may use only the unreserved part of the original
            # deadline, down to a useful probe. Never create room by refreshing
            # the timestamp, reducing a normal query to a few ms, or adding time.
            reserve = _retry_window(bus.baudrate, register)
            room = self._limit - self._clock() - reserve
            bus.timeout = min(bus.timeout, max(.060, room))

    def _read(self, bus, register, count):
        self._comm_gap=None
        frame = read_request(bus.address, register, count)
        original = bus.timeout
        bus.bound_query = self._limit is not None
        try:
            result = self._exchange(bus, frame, lambda: self._check_read(bus, register))
            if self._cancel is not None and register == 3 and count == 2 and tm.out_of_range(*result):
                self.position_excursion = dict(raw=result[0],targetRaw=result[1],time=utc_time(),motion=None)
            if register == 7 and count == 2 and self.position_excursion is not None:
                self.position_excursion.update(motion=result[1], speed=result[0])
                failure=PositionExcursion(tm.OUT_OF_RANGE)
                failure.device="pump"
                raise failure
            if self._limit is not None and self._clock() >= self._limit:
                raise ExecutionError(READ_TIMEOUT)
            return result
        except hardware.HardwareError as exc:
            # Attach context in memory. Never retry or delay a required STOP.
            exc.transaction = dict(function=3, register=register, count=count,
                                   errorClass=type(exc).__name__, noReply=isinstance(exc, NoResponse))
            if self._comm_context is not None:
                from comm083 import isolate_read
                self._comm_gap=isolate_read(self,bus,frame,exc,*self._comm_context)
            raise
        finally:
            bus.timeout = original
            bus.bound_query = False

    def _write(self, bus, register, value, check_cancel):
        def guard():
            if not self._ready or self._review_only:
                raise ExecutionError(VERIFY_FIRST)
            if check_cancel:
                check_cancel()
            self._check_pairing()
            if check_cancel:
                check_cancel()
            # A verified prior STOP remains consumed through route changes
            # and speed preparation, until a new pump target can be issued.
            if register == 4:
                self._idle_stop_consumed = False
        try:
            self._exchange(bus, write_request(bus.address, register, value), guard)
            # Both the original stroke and its pre-switch checks were sealed.
            self._split_pump = False
        except hardware.HardwareError as exc:
            exc.transaction = dict(function=6, register=register, requestedValue=value,
                                   errorClass=type(exc).__name__, noReply=isinstance(exc, NoResponse),
                                   mayHaveExecuted=getattr(exc,"command_may_have_executed",None))
            raise

    @contextmanager
    def _open(self, device):
        d = self.config[device]
        opened = False
        started = self._clock()
        try:
            with RTUClient(d["port"], d["address"], d.get("baudrate", 9600)) as bus:
                if self._strict_readback:
                    bus.reject_pending = True
                self._trace("open", started, port=bus.port)
                opened = True
                try:
                    yield bus
                    if self._strict_readback:
                        bus.require_quiet()
                finally:
                    started = self._clock()
        except (hardware.HardwareError, ExecutionError) as exc:
            if not opened:
                exc.device = device
                self._trace("open", started, port=d["port"], errorClass=type(exc).__name__)
            raise
        finally:
            if opened:
                self._trace("close", started, port=d["port"])

    @contextmanager
    def client(self, device):
        try:
            if self._stroke_buses:
                if threading.get_ident() != self._owner:
                    raise ExecutionError(VERIFY_FIRST)
                yield self._stroke_buses[device]
            else:
                with self._open(device) as bus:
                    yield bus
        except (hardware.HardwareError, ExecutionError) as exc:
            exc.device = getattr(exc, "device", device)
            raise

    def check_type_after_silence(self):
        # A single-word reply has a different length from the lost ID block.
        # A late block arriving during this exchange must fail frame checks.
        with self.client("pump") as bus:
            if self._single_word(bus, 0x001D) != self._identity["pump"][2]:
                raise ExecutionError(IDENTITY_CHANGED)

    def _check_identity(self, bus, device, *, initial=False):
        identity = tuple(self._read(bus, 0x001B, 5))
        address, _, kind, _, error = identity
        match = (kind >> 8 == 2) if device == "pump" else (kind == 8 or self._x1)
        wanted = self.config[device]["address"]
        if address != wanted:
            raise ExecutionError(f"{device} reported ID {address}, expected {wanted}.")
        if error:
            raise ExecutionError(f"{device} error register: 0x{error:04X}.")
        if not match:
            if device == "valve":
                raise ExecutionError(f"Valve type {kind}, expected 8. Open Manual tests. Automatic operation is blocked.")
            raise ExecutionError(f"Pump type {kind}, expected high byte 0x02.")
        if identity != self._identity.setdefault(device, identity):
            raise ExecutionError(IDENTITY_CHANGED)
        if initial and self._x1 and self._read(bus, 0x001D, 1) != [kind]:
            raise ExecutionError(IDENTITY_CHANGED)

    def identify(self):
        self._ready = False
        self._check_pairing()
        for device in ("pump", "valve"):
            with self.client(device) as bus:
                self._check_identity(bus, device, initial=True)
        self._check_pairing()
        self._ready = True

    def _single_word(self, bus, register):
        # If a singleton fails there may be a late response of exactly
        # the same shape as STOP's independent status read. Do not use it
        # to claim stopped, or switch shapes to retry a diagnostic probe.
        try:
            return self._read(bus, register, 1)[0]
        except Exception:
            self._ambiguous_single = True
            raise

    def state(self, device, *, single_zero=False):
        if single_zero and (device != "pump" or self._split_pump or not self._x1
                or not self._probe_data or self._limit is None or self._review_only
                or self._owner != threading.get_ident() or not self._ready
                or set(self._stroke_buses) != {"pump", "valve"}):
            raise ExecutionError(VERIFY_FIRST)
        with self.client(device) as bus:
            self._check_identity(bus, device)
            if device == "pump":
                self._position_pair = None
            if single_zero:
                current = self._single_word(bus, 3)
                position_time = (self._clock(), utc_time())
                if current > 250:
                    # Neither target nor motion was sampled. Do not issue extra
                    # reads for comparison or use an earlier status to recover.
                    self.position_excursion = dict(raw=current, targetRaw=None,
                        time=position_time[1], motion=None, singlePositionOnly=True)
                    raise PositionExcursion(tm.OUT_OF_RANGE)
                target = self._single_word(bus, 4)
                if target > 250:
                    self.position_excursion = dict(raw=current, targetRaw=target,
                                                   time=position_time[1], motion=None)
                    raise PositionExcursion(tm.OUT_OF_RANGE)
                if target != 0:
                    raise ExecutionError("Unexpected pump target or direction. Volume updates were suspended.")
            elif device == "pump" and self._split_pump:
                # A lost two-word FC03 must not be accepted as a new reply.
                current = self._read(bus, 3, 1)[0]
                position_time = (self._clock(), utc_time())
                target = self._read(bus, 4, 1)[0]
                if tm.out_of_range(current, target):
                    self.position_excursion = dict(raw=current, targetRaw=target,
                                                   time=position_time[1], motion=None)
                    raise PositionExcursion(tm.OUT_OF_RANGE)
            else:
                current, target = self._read(bus, 0x0003 if device == "pump" else 0x0001, 2)
                position_time = (self._clock(), utc_time())
            # A slow speed read, USB enumeration or GUI lock cannot refresh
            # the earlier position. Publish this time only on complete success.
            if self._stroke_buses:
                self._position_at[device] = position_time
            if device == "pump":
                self._position_pair = current, target
                if single_zero:
                    self.pump_speed = self._single_word(bus, 7)
                    self.pump_motion = self._single_word(bus, 8)
                    bus.require_quiet()
                elif self._split_pump:
                    self.pump_speed = self._read(bus, 7, 1)[0]
                    self.pump_motion = self._read(bus, 8, 1)[0]
                else:
                    self.pump_speed, self.pump_motion = self._read(bus, 0x0007, 2)
            self._check_pairing(periodic=True)
        return current, target

    def select(self, port, check_cancel=None, *, expected=None, previous=None):
        port = number(port, "Valve port ID", 1, 8, whole=True)
        self.valve_echo = None
        if expected is not None and (self.state("pump") != (expected, expected) or self.pump_motion != 0):
            error = ExecutionError(PUMP_BUSY)
            error.device = "pump"
            raise error
        with self.client("valve") as bus:
            self._check_identity(bus, "valve")
            if previous is not None and self._read(bus, 1, 2) != [previous, previous]:
                raise ExecutionError(VALVE_CHANGED)
            self._write(bus, 0x0002, port, check_cancel)
            self.valve_echo = self._clock()

    def move(self, target, rate, check_cancel=None, *, expected=None, route=None):
        target = number(target, "Pump target position", 0, 250, whole=True)
        speed = int(register_rate(rate, "Instantaneous pump rate") // 60)
        with self.client("pump") as bus:
            self._check_identity(bus, "pump")
            self._write(bus, 0x0007, speed, check_cancel)
            actual, motion = self._read(bus, 0x0007, 2)
            if actual != speed:
                raise ExecutionError("Pump speed readback differs from the requested setting. No target was sent.")
            if motion != 0:
                raise ExecutionError(PUMP_BUSY)
        # Keep access serialized, also for a shared bus. A route change or
        # cancellation while setting speed must block the position command.
        if route is not None and self.state("valve") != (route, route):
            error = ExecutionError(VALVE_CHANGED)
            error.device = "valve"
            raise error
        with self.client("pump") as bus:
            self._check_identity(bus, "pump")
            current, commanded = self._read(bus, 3, 2)
            actual, motion = self._read(bus, 7, 2)
            if actual != speed:
                raise ExecutionError("Pump speed readback differs from the requested setting. No target was sent.")
            if motion != 0 or current != commanded or (expected is not None and expected != current):
                raise ExecutionError(PUMP_BUSY)
            self._write(bus, 0x0004, target, check_cancel)

    def stop(self):
        if self._review_only:
            raise ExecutionError(VERIFY_FIRST)
        d = self.config["pump"]
        started = self._clock()
        # Keep serial isolation evidence separate from the STOP echo.
        modbus.take_isolation()
        def stop_trace(**fields):
            info = modbus.take_isolation()
            if info:
                fields["isolation"] = info
                if info.get("alarmSeen") or info.get("exceptionSeen"):
                    self.isolated_alert = True
            self._trace("verify_and_stop", started, port=d["port"], **fields)
        try:
            result = hardware.stop_pump(d["port"], d["address"], d.get("baudrate", 9600),
                                        usb_pairing=self.config.get("usbPairing"),
                                        **({"isolate_missing_echo":True} if self._fence_stop else {}))
        except Exception as exc:
            stop_trace(errorClass=type(exc).__name__)
            raise
        stop_trace(acknowledged=result["command_acknowledged"])
        return result

    def _zero_samples(self, report, deadline, pause, freshness, *, post_stop=False, publish=None, on_outlier=None):
        """Three independent pairs. Neither position nor progress is public until all pass.

        The caller owns both serial sessions and the original deadline. This
        path never invokes the pre-existing missing-frame retry or a write.
        """
        def fence():
            if self._cancel:
                self._cancel()
            if self._clock() >= min(deadline, *freshness.values()):
                raise ExecutionError(READ_TIMEOUT)

        def quiet():
            for device in ("pump", "valve"):
                with self.client(device) as bus:
                    bus.require_quiet()
            fence()

        stamps = {}
        fence()
        self._check_pairing()
        quiet()
        for i in range(3):
            if i:
                if self._clock()+.060 >= min(deadline, *freshness.values()):
                    raise ExecutionError(READ_TIMEOUT)
                pause(.060)
            fence()
            sample = {}
            report["last"] = sample
            with self.read_window(min(deadline, *freshness.values())), self.client("pump") as bus:
                self._check_identity(bus, "pump")
                sample["raw"], sample["targetRaw"] = self._read(bus, 3, 2)
                stamps["pump"] = (self._clock(), utc_time())
                nonzero = sample["raw"] != 0 or sample["targetRaw"] != 0
                mismatch = (tm.OUT_OF_RANGE if tm.out_of_range(sample["raw"], sample["targetRaw"])
                            else "Zero position readback did not match. Further actions were cancelled.")
                if nonzero and not post_stop:
                    raise ZeroMismatch(mismatch)
                # Only *after* STOP, keep the newest motion evidence even
                # when the associated position pair itself is already wrong.
                try:
                    sample["speed"], sample["motion"] = self._read(bus, 7, 2)
                except PositionExcursion as issue:
                    # _read identifies outliers before its ordinary time check.
                    # A late motion reply cannot authorise a P8 retry.
                    fence()
                    sample.update(speed=self.position_excursion["speed"], motion=self.position_excursion["motion"])
                    # Timestamp the motion reply before port teardown. An OS
                    # delay while closing the buses cannot grant a new window.
                    if on_outlier is not None:
                        on_outlier(self._clock(), i)
                    raise ZeroMismatch(tm.OUT_OF_RANGE) from issue
                if nonzero:
                    raise ZeroMismatch(mismatch)
                if sample["motion"] != 0:
                    raise ZeroMismatch(PUMP_BUSY)
                if sample["speed"] != report["speed"]:
                    raise ZeroMismatch("Pump speed changed during motion. Further actions were cancelled.")
            freshness["pump"] = stamps["pump"][0] + MONITOR_INTERVAL
            with self.read_window(min(deadline, *freshness.values())), self.client("valve") as bus:
                self._check_identity(bus, "valve")
                sample["valvePort"], sample["valveTarget"] = self._read(bus, 1, 2)
                stamps["valve"] = (self._clock(), utc_time())
                if not sample["valvePort"] == sample["valveTarget"] == report["port"]:
                    raise ZeroMismatch(VALVE_CHANGED)
            freshness["valve"] = stamps["valve"][0] + MONITOR_INTERVAL
            if i < 2 or post_stop:
                self._check_pairing()
            quiet()
            sample.update(pumpAt=stamps["pump"][1], valveAt=stamps["valve"][1])
            report["readings"].append(sample.copy())
            report["samples"] = i+1
            if publish:
                publish()
        return stamps

    def post_stop_zero(self, guard, port, speed, *, until=None, on_outlier=None, on_round=None):
        """Independent observations after the ordinary STOP evidence has been sealed."""
        start = self._clock()
        deadline = start + READ_WINDOW
        if until is not None:
            deadline = min(deadline, until)
        report = dict(state="incomplete", time=utc_time(), port=port, speed=speed,
                      samples=0, readings=[], budgetMs=READ_WINDOW*1000)
        original, cancel = self.position_excursion, self._cancel
        self.position_excursion, self._cancel = None, guard
        try:
            with self.read_window(deadline), self.stroke_sessions():
                self._zero_samples(report, deadline, time.sleep, dict(pump=deadline, valve=deadline),
                                   post_stop=True, on_outlier=on_outlier,publish=on_round)
            report["state"] = "verified"
        except Exception as exc:
            report.update(error=str(exc), errorClass=type(exc).__name__,
                          state="mismatch" if isinstance(exc, ZeroMismatch) else "incomplete")
        finally:
            self.position_excursion, self._cancel = original, cancel
        report["elapsedMs"] = round((self._clock()-start)*1000, 3)
        return report

    def post_stop(self, guard):
        """Independent FC03 evidence only. Never overwrite the pre-fault sample.

        Require the original binding, identity, no alarm, and two motion
        samples. This neither confirms a physical stop nor releases any lock.
        """
        report = dict(samples=0, reportedStopped=None)
        deadline = self._clock() + READ_WINDOW
        previous, self._cancel = self._cancel, guard
        try:
            self._check_pairing()
            with self.read_window(deadline), self.client("pump") as bus:
                bus.reject_pending = True
                for sample in range(2):
                    if sample:
                        if deadline - self._clock() <= 0.06:
                            raise ExecutionError(READ_TIMEOUT)
                        time.sleep(0.06)
                    self._check_identity(bus, "pump")
                    motion, = self._read(bus, 8, 1)
                    if motion not in (0, 1):
                        raise ExecutionError(PUMP_BUSY)
                    report.update(pumpMotion=motion, samples=sample+1)
                    if motion:
                        break
                self._check_pairing()
                if self._clock() >= deadline:
                    raise ExecutionError(READ_TIMEOUT)
            report["reportedStopped"] = motion == 0 and report["samples"] == 2
        except Exception as exc:
            report.update(error=str(exc), errorClass=type(exc).__name__)
        finally:
            self._cancel = previous
        report["time"] = utc_time()
        return report


def connection_details(config):
    """Compare only the two serial endpoints and the recorded USB binding."""
    return deepcopy({k: config[k] for k in ("pump", "valve", "usbPairing") if k in config})


def utc_time():
    return datetime.now(timezone.utc).isoformat()


class _DispenseReviews:
    """Worker-local state. No saved status, UI action or read can arm another return.

    The ordinal counts acknowledged pump targets (including draws). A retry
    or a change of verification method cannot create a new stroke. Retain
    only the latest receipts here; the durable run journal keeps every pair.
    """
    def __init__(self, run):
        self.run = run
        self.ordinal = 0
        self.key = None
        self.claimed = 0
        self.previous = {}
        self.counts = {"level1": 0, "level2": 0}
        self.retries = 0
        self.promoting = False
        self.diverted = None

    def acknowledged(self, status, port, before, target):
        self.ordinal += 1
        self.key = None
        if (before > target == 0 and status.get("motion") == "dispense"
                and status.get("requestedTargetUl") == 0):
            self.key = (self.run, self.ordinal, status["stepId"], status["phase"], port)

    def matches(self, s, *, pending_retry=0):
        return (self.key is not None and s.get("state") == "running"
                and s.get("motion") == "dispense" and s.get("requestedTargetUl") == 0
                and (s.get("valvePort") == s.get("motionPort") if self.diverted is None else
                     self.diverted == self.key and self.claimed == 2 and s.get("motionPort")==1
                     and s.get("valvePort")==8 and s.get("p1WasteActive") is True)
                and self.key == (s.get("runId"), s.get("strokeIndex"), s.get("stepId"),
                                 s.get("phase"), s.get("motionPort"))
                and s.get("pumpReadRetries", 0) == self.retries + pending_retry
                and not any(s.get(k) for k in ("level2Blocked", "stopRequestedAt", "stopAttempted",
                            "stopError", "powerWarning", "storageError", "recoveryRequired",
                            "faultTransaction", "postStopWarning", "positionAnomaly")))

    def same_history(self, s):
        # Only successful checks committed by this same worker are history.
        return all(s.get(k) == self.previous.get(k) for k in ("zeroReview", "level2Review"))

    def claim(self, s, level):
        if self.claimed or not self.matches(s) or not self.same_history(s):
            return False
        self.claimed = level
        return True

    def claim_stop(self, s):
        # A repeated outlier during the stationary probes can promote
        # the existing claim, never take a second recovery for that stroke.
        if self.promoting:
            self.promoting = False
            return self.claimed == 2 and self.matches(s) and self.same_history(s)
        return self.claim(s, 2)

    def for_stop_check(self, evidence):
        # Keep the legacy reviewer strict for UI/restart. Its input for a
        # live STOP may omit only the exact receipts for earlier strokes.
        if self.claimed != 2 or not self.matches(evidence) or not self.same_history(evidence):
            raise ExecutionError(VERIFY_FIRST)
        for name in self.previous:
            evidence.pop(name)

    def journal(self, runner, evidence):
        s = runner.status
        level = self.claimed
        item = evidence if level == 1 else evidence["anomaly"]
        if (not self.matches(s) or level not in (1, 2)
                or (item["strokeIndex"], item["stepId"], item["port"]) !=
                   (self.ordinal, s["stepId"], s["motionPort"])):
            runner.check_cancel()
            raise ExecutionError(VERIFY_FIRST)
        runner.event(f"{item['raw']}: stroke {self.ordinal}, level {level} zero checks passed. "
                     "Actual dispensed volume unknown. No dose repeated.",
                     kind="automatic_zero_review", level=level, runId=self.run,
                     stepId=item["stepId"], strokeIndex=self.ordinal, portId=item["port"],
                     phase=s["phase"], raw=item["raw"], anomalyAt=item["time"],
                     volumeConfirmed=False, evidence=deepcopy(evidence))
        runner.check_cancel()

    def finish(self, s):
        # Called after the stroke receipt has been synced. Only a fully
        # resolved silent read belongs to a previous stroke.
        if self.claimed:
            if (not self.matches(s) or s.get("pumpVerification") != "verified"
                    or s.get("matchingPumpSamples") != 3
                    or not (s.get("pumpMotion") == s.get("pumpTargetUl") == s.get("pumpPositionUl") == 0)):
                raise ExecutionError(VERIFY_FIRST)
            name = "zeroReview" if self.claimed == 1 else "level2Review"
            self.previous[name] = deepcopy(s[name])
            self.counts["level" + str(self.claimed)] += 1
            s["zeroReviewCounts"] = self.counts.copy()
        retry = s.get("lastPumpReadRetry") or {}
        if (retry.get("strokeIndex") == self.ordinal and retry.get("reason") in ("verified_after_retry","verified_after_comm_review")
                and s.get("pumpReadRetries") == self.retries + 1):
            self.retries += 1
        self.key = None
        self.claimed = 0
        self.diverted = None
        s.pop("p1WasteActive",None)


class Runner:
    def __init__(self, driver_factory=SerialDriver, clock=time.monotonic, storage=None, app_version=None):
        self.driver_factory, self.clock = driver_factory, clock
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.app_version = app_version
        self.checkpoint_confirmed = threading.Event()
        # A live commissioning result can authorize at most one run. Weak
        # references avoid retaining historic hardware checks or USB metadata.
        self._used_checks = weakref.WeakValueDictionary()
        self._run_identities = None
        self.thread = None
        self.started = 0
        self.power = None
        self.record = RunRecord(storage) if storage is not None else None
        self.last_read = {}
        self._recent_trace = (None, [])
        self._timer = tm.StrokeTimer()
        self.status = self.idle_status()
        if self.record and self.record.marker.exists():
            self._load_interruption()

    def _load_interruption(self):
        # The last recorded positions are historical. A launcher restart does
        # not verify a device, restore a job, or start a motion.
        self.status = self.idle_status()
        self._run_identities = None
        self._recent_trace = (None, [])
        self.last_read.clear()
        self.status.update(state="fault", restarted=True, recoveryRequired=True,
                           error=RECOVERY_NOTICE, archiveState="incomplete")
        try:
            marker = self.record.marker.read_bytes()
            self._interrupted_marker = marker
            interrupted_id = marker.decode("ascii").strip()
            validate_run_id(interrupted_id)
            self.status.update(runId=interrupted_id, mode="hardware-position-derived")
            self.status.update(self.record.read_interruption(interrupted_id))
            self.status["interruptedConnection"] = self.record.read_connection(interrupted_id)
            if self.app_version in ("0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0") and service_guard.pending(self.record.directory):
                from p8home079 import pending_history
                pending_history(self.record, self.status)
        except (OSError, ValueError):
            pass  # Older or damaged markers must still block the next run.

    @staticmethod
    def idle_status():
        return {"state": "idle", "events": [], "physicalStopConfirmed": False,
                "checkpoint": None, "archiveState": "unavailable",
                "motion": None, "motionPort": None, "lastDispense": None,
                "recoveryRequired": False, "sleepProtected": False}

    def snapshot(self):
        with self.lock:
            result = deepcopy(self.status)
            now = self.clock()
            for device in ("pump", "valve"):
                last = self.last_read.get(device)
                result[device + "AgeSeconds"] = None if last is None else max(0, now - last)
            if result["state"] in ACTIVE:
                result["elapsedSeconds"] = max(0, now - self.started)
                result["pumpDuty"] = self._timer.view(now,result["elapsedSeconds"])
            return result

    def update(self, **values):
        with self.lock:
            self.status.update(values)

    def event(self, message, **values):
        with self.lock:
            entry = {"time": datetime.now(timezone.utc).isoformat(), "elapsedSeconds": self.clock() - self.started, "message": message, **values}
            self.status["events"].append(entry)
            if len(self.status["events"]) > 1000:
                self.status["events"].pop(0)
                self.status["eventsTruncated"] = True
        if self.record:
            try:
                self.record.append(entry)
            except OSError:
                # A log failure during fault handling must not mask STOP results.
                self.update(storageError=STORAGE_ERROR)

    def diagnostic_trace(self):
        """The latest automatic run only. A reviewed run stays available in this session."""
        with self.lock:
            if self.status.get("state") in ACTIVE:
                return None,[]
            if self.status.get("runId") or self.status.get("recoveryRequired"):
                return self.status.get("runId"),wire063.checked(self.status.get("wireTrace"))
            run,rows=self._recent_trace
            return run,wire063.checked(rows)

    def archive(self, run_id):
        validate_run_id(run_id)
        with self.lock:
            if self.record is None or self.status["state"] in ACTIVE:
                raise ExecutionError("The run archive is unavailable.")
        try:
            return self.record.read(run_id)
        except (OSError, ValueError) as exc:
            raise ExecutionError("The run archive is unavailable.") from exc

    def _acquire(self):
        if not self.record:
            return
        try:
            self.record.acquire()
        except BlockingIOError as exc:
            raise ExecutionError("The serial adapter is being used by another run.") from exc
        except OSError as exc:
            raise ExecutionError(STORAGE_ERROR) from exc

    def _release(self):
        if self.record:
            try:
                self.record.release()
            except OSError:
                self.update(storageError=STORAGE_ERROR)

    def _require_service_clear(self):
        if self.record and service_guard.pending(self.record.directory):
            raise ExecutionError(service_guard.REVIEW)

    def _before_motion(self):
        self.check_cancel()
        self._require_service_clear()
        self.check_cancel()

    def _require_inactive(self):
        if self.status["state"] in ACTIVE or (self.thread is not None and self.thread.is_alive()):
            raise ExecutionError("A hardware run is already active.")

    def recover(self, config, wiring, confirmed, *, connection_confirmed=False, allow_x1=False,
                before_release=None, expected_speed=None, strict_readback=False,
                reviewed_no_stop=False, inspected_rounds=None):
        """Only release the same interruption after two fresh read-only checks."""
        if confirmed is not True:
            raise ValueError("Confirm physical stop, routing and zero position before recovery.")
        if (type(reviewed_no_stop) is not bool or
                (reviewed_no_stop and (strict_readback is not True or self.record is None)) or
                (not reviewed_no_stop and inspected_rounds is not None)):
            raise ExecutionError(VERIFY_FIRST)
        config = deepcopy(config)
        validate_connection(config, wiring)
        if allow_x1 is not False and (allow_x1 is not True or wiring != "isolated"):
            raise ExecutionError(X1_INVALID)
        with self.lock:
            self._require_inactive()
            if not self.status.get("recoveryRequired"):
                raise ExecutionError("No interrupted run requires recovery.")
            self._acquire()
            try:
                run_id = self.status.get("runId")
                self._require_service_clear()
                if self.record:
                    if (self.record.directory / PUMP_PENDING).exists():
                        raise ExecutionError(PUMP_REVIEW)
                    marker = self.record.marker.read_bytes()
                    expected_marker = (run_id.encode("ascii") if run_id else
                                       getattr(self, "_interrupted_marker", None))
                    if (marker.strip() if run_id else marker) != expected_marker:
                        raise ExecutionError("The interrupted run has changed. Refresh hardware status before recovery.")
                original = self.status.get("interruptedConnection")
                proposed = connection_details(config)
                changed = original is not None and original != proposed
                evidence = {"connection": proposed, "wiring": wiring, "operatorConfirmed": True,
                            "originalAvailable": original is not None, "connectionChanged": changed,
                            "changeConfirmed": connection_confirmed is True}

                def audit(kind, **details):
                    if self.record and run_id:
                        self.record.record_recovery(run_id, {"time": utc_time(), "kind": kind,
                                                             **evidence, **details})

                try:
                    identities = self._run_identities
                    if self.record and run_id:
                        try:
                            saved = self.record.read_identities(run_id)
                        except (OSError, ValueError, RecursionError) as exc:
                            raise ExecutionError(STORAGE_ERROR) from exc
                        if identities is not None and identities != saved:
                            raise ExecutionError(IDENTITY_CHANGED)
                        identities = saved
                        if identities is not None and self.record.read_connection(run_id) != original:
                            raise ExecutionError(IDENTITY_CHANGED)
                    # A new valve at the same address, including a Type 8
                    # replacement, cannot be substituted to dismiss an X1 latch.
                    if identities is not None or allow_x1:
                        if not allow_x1 or identities != {"pump": list(X1_PUMP), "valve": list(TYPE_ONE)}:
                            raise ExecutionError(IDENTITY_CHANGED)
                    if original and original.get("usbPairing") and not proposed.get("usbPairing"):
                        raise ExecutionError("Pair both USB adapters again before recovery.")
                    if changed and connection_confirmed is not True:
                        raise ExecutionError("Connections changed. Verify both devices before unlocking.")
                    driver = self.driver_factory(config)
                    if allow_x1:
                        if not original or not original.get("usbPairing") or changed:
                            raise ExecutionError("Review the original USB adapters before recovery.")
                        driver.x1_review_only()
                    if strict_readback:
                        # Timeout-only release. Do not reuse any pre-STOP or
                        # ambiguous status. No reconnect or write on failure.
                        port = self.status.get("interruptedPort")
                        if (not allow_x1 or not isinstance(driver, SerialDriver)
                                or not callable(before_release) or expected_speed is None
                                or type(port) is not int or not 1 <= port <= 8
                                or (not reviewed_no_stop and self.status.get("stopAcknowledged") is not True)
                                or (reviewed_no_stop and (not run_id or not _blocked_review(
                                    self.status, inspected_rounds, port, expected_speed)))
                                or self.status.get("interruptedMotion") != "dispense"
                                or self.status.get("requestedTargetUl") != 0):
                            raise ExecutionError(VERIFY_FIRST)
                        driver._strict_readback = True
                        driver._limit = driver._clock() + READ_WINDOW
                    driver.identify()
                    expected = None
                    for attempt in range(2):
                        if attempt:
                            time.sleep(0.06)
                        if strict_readback:
                            driver._limit = driver._clock() + MONITOR_INTERVAL
                        if driver.state("pump") != (0, 0):
                            raise ExecutionError("Both current and target pump positions must be 0 µL before starting. Complete fluid-path preparation and zeroing first.")
                        if isinstance(driver, SerialDriver) and driver.pump_motion != 0:
                            raise ExecutionError(PUMP_BUSY)
                        # Quick release uses the already-read speed register
                        # in each final sample. No additional bus transaction.
                        if expected_speed is not None and (type(expected_speed) is not int
                                or expected_speed not in (1,2)
                                or type(getattr(driver,"pump_speed",None)) is not int
                                or driver.pump_speed != expected_speed):
                            raise ExecutionError("Speed changed during release check. Lock retained.")
                        current, target = driver.state("valve")
                        # A stable reset position permits closing the interrupted
                        # record. A new run still requires a verified working port.
                        if current != target or not 0 <= current <= 8 or (expected is not None and expected != current):
                            raise ExecutionError("The initial valve position has not been confirmed.")
                        if strict_readback and (current != port or driver._clock() >= driver._limit):
                            raise ExecutionError(VALVE_CHANGED if current != port else READ_TIMEOUT)
                        expected = current
                    if isinstance(driver, SerialDriver):
                        hardware.verify_pairing(config)
                    if strict_readback and driver._clock() >= driver._limit:
                        raise ExecutionError(READ_TIMEOUT)
                    # The RC recovery page may veto release if the last two
                    # readings no longer match the route the operator reviewed.
                    if before_release is not None:
                        before_release(driver, expected)
                    if strict_readback:
                        if driver._clock() >= driver._limit:
                            raise ExecutionError(READ_TIMEOUT)
                        evidence["verification"] = "timeout-paired"
                        if reviewed_no_stop:
                            evidence.update(stopWritePrevented=True, inspectionRounds=6, preflightRounds=6)
                except Exception as exc:
                    audit("recovery_failed", error=str(exc))
                    raise
                # This records successful checks, not the physical stop or a
                # completed job. Leave the marker intact on any storage failure.
                self._require_service_clear()
                audit("recovery_verified", pumpPositionUl=0, valvePort=expected)
                if self.record:
                    self.record.complete()
                self.last_read.clear()
                self._recent_trace = (run_id,self.status.get("wireTrace",[]))
                self.status = self.idle_status()
                self._run_identities = None
                self.status["valvePort"] = expected
                return self.snapshot()
            except InterruptedError:
                # Operator cancellation is not a storage failure.
                raise
            except OSError as exc:
                raise ExecutionError(STORAGE_ERROR) from exc
            finally:
                self._release()

    def start(self, project, acknowledgements, *, x1_check=None):
        usage = {}
        candidate = validate_project(project, acknowledgements, _usage=usage)
        # Only the start dialog of this live experiment may opt in. Never
        # load permission from project files, defaults or an old archive.
        if "autoCommResume" in acknowledgements and (
                acknowledgements["autoCommResume"] is not True or x1_check is None
                or self.app_version not in ("0.8.3","0.8.4","0.8.5","1.0.0") or self.record is None):
            raise ExecutionError(VERIFY_FIRST)
        if "autoP1WasteRecovery" in acknowledgements:
            from p1waste085 import eligible_project
            if (acknowledgements["autoP1WasteRecovery"] is not True or x1_check is None
                    or self.app_version not in ("0.8.5","1.0.0") or self.record is None or not eligible_project(candidate)):
                raise ExecutionError(VERIFY_FIRST)
        supplied_check = x1_check
        if x1_check is not None:
            x1_check = deepcopy(x1_check)
            _x1_profile(candidate["hardware"], x1_check)
        first = candidate["steps"][0]
        strokes = _prime_strokes(first) if first["type"] == "prime" else ()
        with self.lock:
            self._require_inactive()
            self._require_service_clear()
            if self.record and (self.record.directory / PUMP_PENDING).exists():
                raise ExecutionError(PUMP_REVIEW)
            if self.record and (self.record.directory / PENDING).exists():
                raise ExecutionError("Review the pending valve selection in Manual tests.")
            if not self.status.get("recoveryRequired") and self.record and self.record.marker.exists():
                self._load_interruption()
            if self.status.get("recoveryRequired"):
                raise ExecutionError("Recovery is required before starting another run.")
            if supplied_check is not None:
                if self._used_checks.get(id(supplied_check)) is supplied_check:
                    raise ExecutionError(X1_INVALID)
                self._used_checks[id(supplied_check)] = supplied_check
            self._run_identities = ({"pump": list(x1_check.pump), "valve": list(x1_check.valve)}
                                    if x1_check is not None else None)
            self.last_read.clear()
            self.cancel.clear()
            self._timer = tm.StrokeTimer()
            self._recent_trace = (None, [])
            self.started = self.clock()
            self.status = {"state": "preflight", "runId": str(uuid.uuid4()), "stepId": None,
                           "startedAt": datetime.now(timezone.utc).isoformat(), "checkpoint": None,
                           "archiveState": "pending" if self.record else "unavailable",
                           "action": "Checking devices and initial positions", "phase": "preflight", "elapsedSeconds": 0,
                           "valvePort": None, "pumpPositionUl": None, "formalVolumeUl": 0,
                           "motion": None, "motionPort": None, "lastDispense": None,
                           "displacedVolumeUl": 0, "chipRinseVolumeUl": 0, "pulseIndex": 0, "warning": _prime_notice(candidate, PRIME_WARNING) if strokes else WARNING,
                           "error": None, "stopAcknowledged": None, "physicalStopConfirmed": False,
                           "recoveryRequired": False, "sleepProtected": False,
                           "projectSnapshot": candidate, "events": [], "mode": "hardware-position-derived",
                           "volumeToleranceUl": 0 if strokes else endpoint066.tolerance(candidate["hardware"]),
                           "volumeWarningCount": 0}
            if strokes:
                self.status.update(primeIndex=1, primeCount=len(strokes), primeStrokeUl=strokes[0], primeDischargedUl=0)
            self.thread = threading.Thread(target=self._execute, args=(candidate, strokes, deepcopy(acknowledgements), x1_check, usage), daemon=True)
            try:
                self.thread.start()
            except Exception as exc:
                self.thread = None
                self.status.update(state="fault", archiveState="unavailable", action="Could not start the execution thread. No device commands were sent.", error=str(exc))
                raise ExecutionError("Could not start the hardware execution thread.") from exc
            return deepcopy(self.status)

    def confirm(self, run_id, step_id):
        """Consume the one pending manual gate. No serial work on request threads."""
        with self.lock:
            pending = self.status.get("checkpoint")
            if (self.status["state"] != "running" or self.cancel.is_set() or not pending
                    or self.status["runId"] != run_id or pending["stepId"] != step_id):
                raise ExecutionError("The checkpoint is no longer waiting. Refresh hardware status.")
            self.status.update(checkpoint=None, action="Manual checkpoint confirmed.")
            self.event("Manual checkpoint confirmed.", kind="checkpoint_confirmed",
                       stepId=step_id, label=pending["label"])
            if self.status.get("storageError"):
                raise ExecutionError(STORAGE_ERROR)
            self.checkpoint_confirmed.set()
            return self.snapshot()

    def stop(self):
        with self.lock:
            if self.status["state"] in ACTIVE:
                self.cancel.set()
                self.status.setdefault("stopRequestedAt", utc_time())
                self.status.setdefault("interruptedMotion", self.status.get("motion"))
                self.status.setdefault("interruptedPort", self.status.get("motionPort"))
                self.status.update(state="stopping", motion=None, motionPort=None, checkpoint=None)
                self.status["action"] = "Stop requested; awaiting the STOP result"
            return deepcopy(self.status)

    def shutdown(self, timeout=5):
        """Cancel on server exit, then wait boundedly for the single STOP path.

        A timeout does not prove physical stopping. There is no restart or
        automatic resumption when the server is opened again.
        """
        self.stop()
        with self.lock:
            worker = self.thread
        if worker is not None and worker is not threading.current_thread():
            worker.join(max(0, timeout))
        return self.snapshot()

    def check_cancel(self):
        if self.cancel.is_set():
            raise Cancelled("Stopped by the user. Incomplete steps will not resume automatically.")
        if self.power:
            self.power.check()
        if self.status.get("storageError"):
            raise ExecutionError(STORAGE_ERROR)

    def wait(self, seconds):
        if self.cancel.wait(max(0, seconds)):
            self.check_cancel()

    def _summary(self, state, elapsed):
        fields = ("autoP1WasteCount","p1WasteUnconfirmed","boundaryReadRetries", "autoCommResumeCount", "lastCommReview", "lastCommFailure", "scheduleOutcome", "portMonitoring", "p1Monitoring", "p8Monitoring", "autoP8HomeUnconfirmed", "autoP8HomeCount", "stepId", "pumpPositionUl", "valvePort", "formalVolumeUl", "displacedVolumeUl",
                  "primeDischargedUl", "chipRinseVolumeUl", "stopAcknowledged", "physicalStopConfirmed", "error",
                  "stopRequestedAt", "stopResultAt", "stopAttempted", "stopWritePrevented", "stopError", "faultDevice",
                  "interruptedMotion", "interruptedPort", "phase", "lastCompletedStepId",
                  "faultTransaction", "pumpTargetUl", "pumpSpeedUlSec", "pumpMotion",
                  "requestedTargetUl", "requestedRateUlMin", "matchingPumpSamples",
                  "pumpVerification", "lastPumpSampleAt", "lastValveSampleAt", "postStopReadback",
                  "transactionTrace", "pumpReadRetries", "lastPumpReadRetry",
                  "pumpEndpointCheck", "strokeIndex", "positionAnomaly", "pumpDuty", "stepFraction",
                  "level2Review", "level2Blocked", "zeroReviewCounts", "wireTrace", "zeroReview", "postStopReview", "postStopPosition", "postStopWarning",
                  "volumeToleranceUl", "lastVolumeWarning", "volumeWarningCount", "positionReadRetries")
        return {"state": state, "elapsedSeconds": elapsed, "endedAt": datetime.now(timezone.utc).isoformat(),
                **{key: self.status[key] for key in fields if key in self.status}}

    def _execute(self, project, prime_strokes, acknowledgements, x1_check=None, usage=None):
        driver = None
        motion_attempted = False
        idle_zero = None
        armed = False
        valve_port = None
        position = 0
        dose_before, displaced_before = 0, 0
        retry_started = None
        step_done = weight = 0.
        moving_at_target = 0
        step_warnings = []
        usage = dict(usage or {})  # per-run projected source and waste requirements
        adjusted_stroke = None
        local_anomaly = {}
        reviews = (_DispenseReviews(self.status["runId"])
                   if self.app_version in ("0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0") and not prime_strokes else None)
        captured = False
        observer = dispenses = None
        auto_p8 = stroke_watch = None

        def publish_trace():
            # Re-run this after STOP if an archive failed during finalization.
            if captured:
                try:
                    rows=wire063.snapshot()
                    if rows:
                        self.update(wireTrace=rows)
                except Exception:
                    pass  # Diagnostics never change stop handling or completion evidence.
        names = {p["id"]: p["name"] for p in project["ports"]}

        def label(pid):
            return f"P{pid} · {names[pid]}"

        def read_state(device, *, in_motion=False, comparison=None):
            self.check_cancel()
            idle_stamp = None
            try:
                if observer is not None and comparison:
                    observer.method = comparison
                try:
                    if comparison == "B":
                        current, target = driver.state(device, single_zero=True)
                    else:
                        if idle_zero is None or in_motion or position or driver._stroke_buses:
                            current, target = driver.state(device)
                        else:
                            (current,target),idle_stamp=idle_zero.read(driver,device)
                finally:
                    if observer is not None and comparison:
                        observer.method = None
                if device=="pump" and tm.out_of_range(current,target):
                    if not isinstance(driver,SerialDriver):
                        local_anomaly.update(raw=current,targetRaw=target,time=utc_time(),motion=None)
                    raise ExecutionError(tm.OUT_OF_RANGE)
                if (device == "pump" and not in_motion and isinstance(driver, SerialDriver)
                        and driver.pump_motion != 0):
                    raise ExecutionError(PUMP_BUSY)
            except (hardware.HardwareError, OSError, ExecutionError) as exc:
                watch = stroke_watch
                if (watch and in_motion and device == "pump" and isinstance(exc, PositionExcursion)
                        and driver.position_excursion and (watch is auto_p8 or moving_at_target >= 2)):
                    # Pin the age before any STOP, USB reopen or zero review.
                    # A post-STOP read cannot make an old stroke eligible.
                    watch.capture(driver, driver.position_excursion)
                exc.device = getattr(exc, "device", device)
                raise
            self.check_cancel()
            with self.lock:
                sample = (driver._position_at.get(device) if isinstance(driver, SerialDriver)
                          and driver._stroke_buses else None)
                self.last_read[device], stamp = idle_stamp or sample or (self.clock(), utc_time())
                if device == "pump":
                    self.status.update(pumpPositionUl=current, pumpTargetUl=target, lastPumpSampleAt=stamp)
                    if isinstance(driver, SerialDriver):
                        self.status.update(pumpSpeedUlSec=driver.pump_speed, pumpMotion=driver.pump_motion)
                else:
                    self.status["valvePort"] = current if 1 <= current <= 8 else None
                    self.status["lastValveSampleAt"] = stamp
            return current, target

        def check_valve():
            if read_state("valve") != (valve_port, valve_port):
                self.update(faultDevice="valve")
                raise ExecutionError("The valve position changed or could not be verified. Further actions were cancelled.")

        def hold(seconds):
            # Include monitoring overhead in the existing wait, never queue a
            # second pump command to compensate for a late transaction.
            deadline = self.clock() + seconds
            while True:
                remaining = deadline - self.clock()
                self.update(waitRemainingSeconds=max(0, remaining),
                            stepFraction=tm.fraction(seconds-max(0,remaining),weight))
                if remaining <= 0:
                    break
                if remaining <= MONITOR_INTERVAL:
                    self.wait(remaining)
                    self.check_cancel()
                    self.update(waitRemainingSeconds=0,stepFraction=tm.fraction(seconds,weight))
                    return
                self.wait(MONITOR_INTERVAL)
                if read_state("pump") != (position, position):
                    self.update(faultDevice="pump")
                    raise ExecutionError("The pump position changed while waiting. Further actions were cancelled.")
                check_valve()

        def checkpoint(step):
            with self.lock:
                self.check_cancel()
                self.checkpoint_confirmed.clear()
                self.event("Waiting for manual confirmation.", kind="checkpoint_waiting",
                           stepId=step["id"], label=step["label"])
                self.check_cancel()
                self.status.update(phase="checkpoint", action="Waiting for manual confirmation.",
                                   checkpoint={"stepId": step["id"], "label": step["label"]},
                                   motion=None, motionPort=None)
            # There is deliberately no time-based exit. Poll both instruments,
            # apply the same sleep/cancel interlocks as a timed hold, and let
            # the common end-of-step checks verify both again after acceptance.
            while not self.checkpoint_confirmed.is_set():
                self.wait(MONITOR_INTERVAL)
                if read_state("pump") != (position, position):
                    self.update(faultDevice="pump")
                    raise ExecutionError("The pump position changed while waiting. Further actions were cancelled.")
                check_valve()

        def stable(device, target, timeout, progress=None, monitor_valve=False, speed=None):
            nonlocal retry_started, moving_at_target
            stroke_start = self.clock()
            deadline, count = stroke_start + timeout, 0
            previous = position
            serial = isinstance(driver, SerialDriver)
            # Never infer completion from proximity. Only after a complete
            # in-stroke sample on the paired X1 can we split one FC03 window.
            # No reads during speed/target writes, idle, holds, or preflight
            # participate. Recheck only fully silent, acknowledged automatic
            # queries, never a partial, contradictory or corrupt response.
            data_ok = monitor_valve and serial and driver._x1 and not prime_strokes
            tolerance = self.status["volumeToleranceUl"] if data_ok and position == 0 < target else 0
            # A single bounded interval per acknowledged automatic discharge.
            # It changes scheduling only. Never carry it into another stroke,
            # recovery, priming, split reads or communication retries.
            zero_return = data_ok and position > target == 0
            # First obtain an ordinary, validated in-stroke reading at
            # 0..3 uL. Production uses two paired reads in every routine
            # poll. Retain passive A tags for Check, timing and queue guards.
            # The installed launcher supplies a constant version, never the
            # editable project or the version of an old archive.
            legacy_ab = self.app_version in _LEGACY_AB
            compare_rounds = 0
            zero_until = None
            zero_polls = 0
            fast_poll = False
            confirm_after = None
            discrepancy = None
            strict_review = False
            review_until = None
            stopped_pending = False
            near = retried = False
            attempt = None

            def endpoint(reason, start, due, **changes):
                # Bounded, in-memory evidence only. The most recent exceptional
                # stroke stays identifiable even after later, ordinary strokes.
                nonlocal attempt
                with self.lock:
                    info = dict(stepId=self.status["stepId"], strokeIndex=self.status["strokeIndex"],
                                port=valve_port, positionUl=self.status["pumpPositionUl"], targetUl=target,
                                motion=driver.pump_motion, reason=reason,
                                elapsedMs=round((self.clock()-start)*1000, 3),
                                budgetMs=round((due-start)*1000, 3))
                    self.status["pumpEndpointCheck"] = info
                    if attempt is not None:
                        info["register"] = attempt["transaction"]["register"]
                        attempt = dict(attempt, reason=reason, **changes)
                        self.status["lastPumpReadRetry"] = attempt

            def check_released(current, commanded, started, prior_due):
                """Only read the controller. Never cancel, align, change or replay a target.

                A target different from the issued one is normally a fault.
                The sole exception is a previously observed near-end draw
                that has come to rest at its own new, matched endpoint.
                """
                nonlocal adjusted_stroke
                def reject():
                    self.update(faultDevice="pump")
                    raise ExecutionError("Automatic draw verification disagreed. Position unconfirmed.")

                if not (tolerance and not retried and not count and (near or discrepancy)
                        and current == commanded != target and driver.pump_motion == 0
                        and driver.pump_speed == speed and not driver.position_excursion
                        and driver._ready and not driver._review_only
                        and driver._owner == threading.get_ident()
                        and set(driver._stroke_buses) == {"pump","valve"}
                        and len(usage) == 8 and self.clock() < prior_due
                        and (not discrepancy or current == discrepancy["positionUl"])
                        and settled067.released(self.status, target, previous, current, valve_port)):
                    reject()
                projected = settled067.within_limits(project, step, self.status["phase"], valve_port,
                                                      target, current, tolerance, usage)
                if projected is None:
                    reject()
                if "inventory" in project:
                    try:
                        _validate_inventory(project["inventory"], {p["id"]:p for p in project["ports"]}, projected)
                    except ValueError as exc:
                        self.update(faultDevice="pump")
                        raise ExecutionError(str(exc)) from exc
                deadline_at = min(deadline, review_until or deadline, started + READ_WINDOW)
                initial = self.status["lastPumpSampleAt"]
                self.update(pumpVerification="checking_release", matchingPumpSamples=0)

                # Three complete pump + valve observations on the same two open
                # ports. Never combine a position with an older speed/target.
                # Once the first pair is received, change response lengths for
                # another independent read. This path never follows a lost frame.
                for sample in range(3):
                    due = min(deadline_at, self.last_read["pump"]+MONITOR_INTERVAL,
                              self.last_read["valve"]+MONITOR_INTERVAL)
                    with driver.read_window(due):
                        if sample:
                            self.wait(min(.060,max(0,due-self.clock())))
                        self.check_cancel()
                        driver._check_pairing()
                        if sample:
                            driver._split_pump = sample == 1
                            pair = read_state("pump", in_motion=True)
                            if (pair != (current,current) or driver.pump_motion != 0
                                    or driver.pump_speed != speed or driver.position_excursion):
                                reject()
                        check_valve()
                        self._before_motion()
                        driver._check_pairing()
                        for role in ("pump","valve"):
                            with driver.client(role) as bus:
                                bus.require_quiet()
                        self.check_cancel()
                        self.update(matchingPumpSamples=sample+1)
                with self.lock:
                    self.check_cancel()
                    if self.clock() >= min(due,deadline_at,self.last_read["pump"]+MONITOR_INTERVAL,
                                          self.last_read["valve"]+MONITOR_INTERVAL):
                        raise ExecutionError(READ_TIMEOUT)
                    adjusted_stroke = dict(stepId=self.status["stepId"], strokeIndex=self.status["strokeIndex"],
                        port=valve_port, requestedUl=target, positionUl=current, finalUl=current,
                        deltaUl=current-target, toleranceUl=tolerance, initialAt=initial,
                        verifiedAt=self.status["lastPumpSampleAt"], accepted=True, matchingSamples=3,
                        controllerTargetUl=current, motion=0)
                    usage.update(projected)
                    step_warnings.append(adjusted_stroke)
                    self.status.update(lastVolumeWarning=adjusted_stroke,
                        volumeWarningCount=self.status["volumeWarningCount"]+1, pumpVerification="released")
                return current

            def timed_out():
                self.update(faultDevice=device)
                if serial and monitor_valve:
                    short = 1 <= abs(previous-target) <= 3 and driver.pump_motion == 0
                    endpoint("stalled_short" if short else "position_timeout", stroke_start, deadline)
                raise ExecutionError(device + " did not report the target position before the timeout. Further actions were cancelled.")

            while True:
                self.check_cancel()
                if self.clock() >= deadline:
                    timed_out()
                # At a physical stroke deadline a complete new poll may no
                # longer fit. Never spend the final milliseconds on an
                # impossible transaction or discard the timeout classification.
                if (monitor_valve and serial and driver._x1 and near
                        and deadline - self.clock() < modbus.minimum_read_seconds(9600, 5)):
                    if legacy_ab:
                        # Historical A/B replay classified a truncated final
                        # exchange as a communication timeout.
                        raise ExecutionError(READ_TIMEOUT)
                    timed_out()
                rechecking = False
                prior_due = self.last_read.get("pump",stroke_start) + MONITOR_INTERVAL
                eligible = (near and not retried and discrepancy is None and self.clock() < prior_due)
                # The four short pauses may have ended before the motor
                # settles. Never let an expired observation fall through to
                # the general path and be combined with a later zero.
                guarded = fast_poll or (zero_return and compare_rounds > 0
                                        and near and not retried)
                if guarded and not eligible:
                    raise ExecutionError(READ_TIMEOUT)
                split = data_ok and driver._split_pump
                if split:
                    # Two fresh sets require 2 × 123 bytes or more at 9600 Bd.
                    # At a stationary shortfall do not start a transaction we
                    # cannot finish. Keep F12 live to the existing cutoff.
                    remaining = deadline - self.clock()
                    if stopped_pending and not count and 0 < remaining < .240:
                        self.wait(remaining)
                        self.check_cancel()
                        timed_out()
                    # Keep both observations fresh through the *second* match.
                    # Every exchange counts, including split replies, route
                    # verification and USB enumeration. No new motion budget.
                    started = self.clock()
                    limit = min(review_until or deadline, self.last_read["pump"] + MONITOR_INTERVAL,
                                self.last_read["valve"] + MONITOR_INTERVAL)
                    with driver.read_window(limit):
                        driver._check_pairing()
                        current, commanded = read_state("pump", in_motion=True)
                    # The preceding observation must still be fresh at the
                    # first read. Subsequent rounds have their own rolling
                    # freshness and share the original release deadline.
                    if commanded != target and discrepancy and not retried:
                        return check_released(current, commanded, started, prior_due)
                    with driver.read_window(limit):
                        if (commanded != target or driver.pump_speed != speed
                                or driver.pump_motion not in (0,1) or
                                ((discrepancy or stopped_pending or count) and driver.pump_motion)
                                or (strict_review and current != target)
                                or not min(previous,target) <= current <= max(previous,target)):
                            self.update(faultDevice="pump")
                            raise ExecutionError("Automatic draw verification disagreed. Position unconfirmed."
                                                 if discrepancy else "Unexpected pump target or direction. Volume updates were suspended.")
                        if (retried and zero_return and stroke_watch and self.app_version in ("0.8.3","0.8.4","0.8.5","1.0.0")
                                and acknowledgements.get("autoCommResume") is True
                                and current==commanded==driver.pump_motion==0 and self.clock()<limit):
                            stroke_watch.observe(position,current,commanded,speed,0)
                        check_valve()
                        self.check_cancel()
                        for role in ("pump","valve"):
                            with driver.client(role) as bus:
                                bus.require_quiet()
                elif not eligible:
                    started = self.clock()
                    try:
                        current, commanded = read_state(device, in_motion=monitor_valve)
                    except NoResponse as missed:
                        tx = getattr(missed, "transaction", {})
                        if near and not retried and tx.get("register") == 0x001B and tx.get("count") == 5:
                            endpoint("recheck_unavailable", started, min(deadline, started + READ_WINDOW))
                        raise
                else:
                    # Keep room for the shortened probe and a fresh valve
                    # sample. The independent valve budget never resets on
                    # a missing pump reply.
                    # Preserve a valve check that would have been due after
                    # the normal pause. It may overlap the settling interval
                    # but cannot shorten the gap between stationary samples.
                    comparison = None
                    if (zero_return and compare_rounds < COMPARE_ROUNDS
                            and self.status.get("motion") == "dispense"
                            and self.status.get("pumpTargetUl") == 0
                            and self.status.get("requestedTargetUl") == 0
                            and self.status.get("valvePort") == valve_port
                            and self.status.get("motionPort") == valve_port
                            and previous in (0,1,2,3)):
                        comparison = "B" if legacy_ab and compare_rounds % 2 else "A"
                        compare_rounds += 1
                    guarded = guarded or comparison is not None
                    advance = POLL_PAUSE - ZERO_POLL_PAUSE if fast_poll else 0.
                    if self.clock() - self.last_read["valve"] >= 0.15 - advance:
                        if guarded:
                            with driver.read_window(min(deadline, prior_due,
                                    self.last_read["valve"] + MONITOR_INTERVAL)):
                                check_valve()
                        else:
                            check_valve()
                    if confirm_after is not None:
                        remaining = min(deadline, confirm_after) - self.clock()
                        if remaining > 0:
                            self.wait(remaining)
                        self.check_cancel()
                        if self.clock() >= deadline:
                            timed_out()
                    started = self.clock()
                    end = min(deadline, started + READ_WINDOW)
                    # Scope this cap to the initial read. Keep the original
                    # anomaly-review window with its own rolling freshness.
                    probe_end = (min(end, prior_due, self.last_read["valve"] + MONITOR_INTERVAL)
                                 if guarded else end)
                    try:
                        plan_retry = zero_return and not legacy_ab and self.app_version in ("0.8.2","0.8.3","0.8.4","0.8.5","1.0.0")
                        with driver.read_window(probe_end, ENDPOINT_ID_WINDOW, probe_data=data_ok,
                                                reserve_retry=plan_retry):
                            current, commanded = read_state("pump", in_motion=True, comparison=comparison)
                    except PositionExcursion:
                        # Only a completed isolated current-position exception on
                        # an already stopped, acknowledged return-to-zero stroke.
                        # No general error, reset word or missing reply enters here.
                        anomaly = driver.position_excursion
                        end = min(end, driver._limit)
                        freshness = {k:self.last_read[k]+MONITOR_INTERVAL for k in ("pump","valve")}
                        if not (monitor_valve and device == "pump" and position > target == 0
                                and previous in (0, 1) and self.status.get("motion") == "dispense"
                                and self.status.get("pumpTargetUl") == 0 and driver._x1
                                and driver._owner == threading.get_ident()
                                and set(driver._stroke_buses) == {"pump","valve"}
                                and valve_port in range(1, 9) and self.status.get("valvePort") == valve_port
                                and anomaly and 250 < anomaly["raw"] < 0x7fff
                                and anomaly["targetRaw"] == anomaly["motion"] == 0
                                and anomaly["speed"] == speed
                                and self.clock() < min(end, *freshness.values())
                                and ((armed and self.record and self.record.log and reviews.claim(self.status, 1))
                                     if reviews else
                                     "zeroReview" not in self.status and not self.status.get("level2Review"))):
                            raise
                        self.check_cancel()
                        review = dict(anomaly, state="checking", samples=0, readings=[],
                                      stepId=self.status["stepId"], strokeIndex=self.status["strokeIndex"],
                                      port=valve_port, budgetMs=round((end-started)*1000, 3))
                        def publish_review():
                            review["elapsedMs"] = round((self.clock()-started)*1000, 3)
                            self.update(zeroReview=deepcopy(review))
                        self.update(matchingPumpSamples=0, pumpVerification="reviewing_zero")
                        publish_review()
                        driver.position_excursion = None
                        can_bridge=(self.app_version in ("0.8.4","0.8.5","1.0.0") and stroke_watch
                                and acknowledgements.get("autoCommResume") is True
                                and stroke_watch.eligible(step,valve_port,anomaly,speed))
                        if can_bridge:
                            driver._comm_context=(valve_port,speed)
                        try:
                            with driver.read_window(end):
                                stamps = driver._zero_samples(review, end, self.wait, freshness, publish=publish_review)
                                self._before_motion()  # cancellation, power, storage and service guard
                                driver._check_pairing()
                            with self.lock:
                                self.check_cancel()
                                # Check the *held* queues again after the potentially
                                # blocking USB, service and runner-lock operations.
                                for role in ("pump", "valve"):
                                    with driver.client(role) as bus:
                                        bus.require_quiet()
                                self.check_cancel()
                                if self.clock() >= min(end, *freshness.values()):
                                    raise ExecutionError(READ_TIMEOUT)
                                driver._position_at.update(stamps)
                                self.last_read.update({k:stamp[0] for k,stamp in stamps.items()})
                                driver.pump_motion, driver.pump_speed = 0, speed
                                self.status.update(pumpPositionUl=0, pumpTargetUl=0, pumpMotion=0,
                                    pumpSpeedUlSec=speed, valvePort=valve_port, matchingPumpSamples=3,
                                    lastPumpSampleAt=stamps["pump"][1], lastValveSampleAt=stamps["valve"][1],
                                    pumpVerification="verified")
                                review["state"] = "verified"
                                publish_review()
                        except Exception as problem:
                            driver.position_excursion = anomaly
                            review.update(state="failed", error=str(problem), errorClass=type(problem).__name__)
                            publish_review()
                            gap=(can_bridge and driver._comm_gap
                                 and driver._comm_gap[0] is problem
                                 and comm083.consistent_partial(review, valve_port, speed))
                            if (stroke_watch and reviews.claimed == 1
                                    and review["samples"] in (0,1,2)
                                    and (gap or (isinstance(problem,ZeroMismatch)
                                         and review.get("last")=={"raw":26844,"targetRaw":0}))
                                    and stroke_watch.eligible(step, valve_port, anomaly, speed)):
                                with self.lock:
                                    self.check_cancel()
                                    if self.status.get("zeroReview") != review:
                                        raise
                                    self.status.pop("zeroReview")
                                    if "zeroReview" in reviews.previous:
                                        self.status["zeroReview"] = deepcopy(reviews.previous["zeroReview"])
                                    if not reviews.same_history(self.status):
                                        raise
                                    reviews.claimed, reviews.promoting = 2, True
                                    if gap:
                                        anomaly["stationaryReadTimeout"]=driver._comm_gap[1]
                                    else:
                                        anomaly["stationaryProbe"] = deepcopy(review["last"])
                                    anomaly["stationaryDiscarded"] = review["samples"]
                                failure = PositionExcursion(tm.OUT_OF_RANGE)
                                failure.device = "pump"
                                raise failure from problem
                            raise
                        finally:
                            if can_bridge:
                                driver._comm_context=driver._comm_gap=None
                        moving_at_target = 0
                        if progress:
                            progress(0)
                        return
                    except NoResponse as missed:
                        self.check_cancel()
                        tx = getattr(missed, "transaction", {})
                        valve_due = self.last_read["valve"] + MONITOR_INTERVAL
                        data_loss = (tx.get("register"), tx.get("count")) in ((3,2), (7,2))
                        if data_loss:
                            if not data_ok or not endpoint066.can_recheck(
                                    driver, tx, previous, target, valve_port, self.status):
                                raise
                        elif tx.get("function") != 3 or tx.get("register") != 0x001B or tx.get("count") != 5:
                            raise
                        # A silent FC03 may be reviewed. No partial frame, wrong
                        # port or failed transmit qualifies, even on identity.
                        if zero_return and not legacy_ab:
                            last = driver.trace[-1] if driver.trace else {}
                            if (tx.get("noReply") is not True or last.get("errorClass") != "NoResponse"
                                    or last.get("port") != driver.config["pump"]["port"]
                                    or (last.get("txBytes"),last.get("rxBytes")) != (8,0)
                                    or last.get("function") != 3
                                    or (last.get("register"),last.get("count")) != (tx["register"],tx["count"])
                                    or driver.position_excursion or self.status.get("valvePort") != valve_port
                                    or self.status.get("motionPort") != valve_port
                                    or self.status.get("requestedTargetUl") != target
                                    or self.status.get("pumpTargetUl") != target):
                                raise
                            self._before_motion()
                        if (self.clock() >= min(end, valve_due) or
                                self.clock() - self.last_read["pump"] >= MONITOR_INTERVAL):
                            endpoint("recheck_unavailable", started, end)
                            raise
                        retried = rechecking = True
                        retry_started = started
                        count = 0
                        attempt = dict(time=utc_time(), stepId=self.status["stepId"], port=valve_port,
                                       strokeIndex=self.status["strokeIndex"], positionUl=previous,
                                       targetUl=target, transaction=tx, freshRead=False,
                                       missedExchange=driver.trace[-1])
                        self.update(matchingPumpSamples=0, pumpVerification="rechecking",
                                    pumpReadRetries=self.status.get("pumpReadRetries", 0)+1)
                        # Freeze the outer read and stroke limits independently
                        # from either device's 500 ms freshness deadline.
                        outer_end = end
                        if zero_return and not legacy_ab:
                            # Neither a retry nor an intervening valve poll may
                            # renew the previous complete observation's deadline.
                            end = min(end, prior_due, valve_due)
                        if plan_retry:
                            attempt["retryBudget"] = dict(
                                availableMs=round((end-self.clock())*1000, 3),
                                reservedMs=round(_retry_window(driver.config["pump"].get("baudrate",9600),
                                                               tx["register"])*1000, 3))
                        endpoint("rechecking", started, end)
                        if data_loss:
                            self.update(positionReadRetries=self.status.get("positionReadRetries",0)+1)
                            driver._split_pump = True
                            if tx["register"] == 7:
                                partial_position = driver._position_pair[0]
                            pump_due = self.last_read["pump"] + MONITOR_INTERVAL
                            # The response lengths are now 5 words for identity
                            # and one each for current, target, speed and motion.
                            with driver.read_window(min(end, valve_due)):
                                driver._check_pairing()
                                current, commanded = read_state("pump", in_motion=True)
                                if (self.last_read["pump"] >= pump_due
                                        or self.clock() >= self.last_read["pump"] + MONITOR_INTERVAL):
                                    raise ExecutionError(READ_TIMEOUT)
                                if tx["register"] == 7 and not min(partial_position,target) <= current <= max(partial_position,target):
                                    raise ExecutionError("Unexpected pump target or direction. Volume updates were suspended.")
                                if (commanded != target or driver.pump_motion not in (0,1) or driver.pump_speed != speed
                                        or not min(previous,target) <= current <= max(previous,target)):
                                    self.update(faultDevice="pump")
                                    raise ExecutionError("Unexpected pump target or direction. Volume updates were suspended.")
                            # A complete in-time stopped zero now supersedes the
                            # previous pump reading. The valve still has its own
                            # ORIGINAL freshness limit. No time is granted for a
                            # moving, partial, late or nonzero pump observation.
                            if (self.app_version in ("0.8.3","0.8.4","0.8.5","1.0.0") and plan_retry
                                    and current == commanded == target == driver.pump_motion == 0
                                    and not driver.position_excursion and not driver.isolated_alert
                                    and self.clock() < end):
                                self.check_cancel()
                                if stroke_watch:
                                    stroke_watch.observe(position, current, commanded, speed, 0)
                                limit = min(outer_end, valve_due, self.last_read["pump"] + MONITOR_INTERVAL)
                                attempt["valveBudget"] = dict(
                                    previousMs=round((end-self.clock())*1000,3),
                                    availableMs=round((limit-self.clock())*1000,3))
                                end = limit
                            with driver.read_window(min(end, valve_due)):
                                check_valve()
                        else:
                            with driver.read_window(min(end, valve_due)):
                                driver._check_pairing()
                                check_valve()
                            with driver.read_window(min(end, self.last_read["valve"]+MONITOR_INTERVAL)):
                                driver.check_type_after_silence()
                                current, commanded = read_state("pump", in_motion=True)
                if device == "pump":
                    if serial and driver.pump_motion not in (0, 1):
                        self.update(faultDevice=device)
                        raise ExecutionError(PUMP_BUSY)
                    if speed is not None and serial and driver.pump_speed != speed:
                        self.update(faultDevice=device)
                        raise ExecutionError("Pump speed changed during motion. Further actions were cancelled.")
                    if tolerance and not retried and commanded != target and eligible:
                        return check_released(current, commanded, started, prior_due)
                    # A single stopped initial discrepancy may be a stale or
                    # non-atomic register pair. It is never a completed movement.
                    # Only re-read; no writes, loosened command target or rebase.
                    anomalous = not min(previous, target) <= current <= max(previous, target)
                    if (tolerance and discrepancy is None and not retried and commanded == target
                            and driver.pump_motion == 0 and 0 < abs(current-target) <= tolerance
                            and 0 < current <= project["hardware"]["usableCapacityUl"]
                            and eligible and self.clock() < prior_due
                            and 0 < previous < target and previous <= current and target-previous <= 3
                            and self.status.get("motion") == "aspirate"
                            and self.status.get("valvePort") == valve_port
                            and self.clock() < min(deadline, self.last_read["pump"]+MONITOR_INTERVAL,
                                                   self.last_read["valve"]+MONITOR_INTERVAL)):
                        discrepancy = dict(stepId=self.status["stepId"], strokeIndex=self.status["strokeIndex"],
                            port=valve_port, requestedUl=target, positionUl=current, deltaUl=current-target,
                            toleranceUl=tolerance, initialAt=self.status["lastPumpSampleAt"])
                        strict_review = anomalous
                        # A positive overshoot is an isolated suspect sample.
                        # A lagging register may settle within the original stroke.
                        review_until = min(started+READ_WINDOW,deadline) if strict_review else deadline
                        driver._split_pump = True
                        count = 0
                        self.update(pumpVerification="rechecking", matchingPumpSamples=0)
                        if self.clock() - self.last_read["valve"] >= .10:
                            with driver.read_window(min(review_until, self.last_read["valve"]+MONITOR_INTERVAL)):
                                check_valve()
                        if not anomalous:
                            previous = current
                        self.wait(min(.06,max(0,review_until-self.clock())))
                        continue
                    if data_ok and driver._split_pump and current != target and driver.pump_motion == 0:
                        stopped_pending = True
                    # A lost target or a reversing stroke must not be counted
                    # as volume delivered. Keep the raw reading for diagnosis.
                    if commanded != target or anomalous:
                        self.update(faultDevice=device)
                        raise ExecutionError("Unexpected pump target or direction. Volume updates were suspended.")
                    if rechecking:
                        # Reject a changed target or rate before any additional
                        # USB enumeration. A periodic check alone can be cached.
                        until = min(end, self.last_read["valve"] + MONITOR_INTERVAL)
                        self.check_cancel()
                        if self.clock() >= until:
                            raise ExecutionError(READ_TIMEOUT)
                        with driver.read_window(until):
                            driver._check_pairing()
                            for role in ("pump", "valve"):
                                with driver.client(role) as bus:
                                    bus.require_quiet()
                        endpoint("readback", started, end, freshRead=True,
                                 durationMs=round((self.clock()-started)*1000, 3))
                    if zero_return and stroke_watch and not retried:
                        # Only in-stroke pairs validated for direction, target,
                        # speed and motion reach this point.
                        stroke_watch.observe(position, current, commanded, speed, driver.pump_motion)
                    previous = current
                    near = (monitor_valve and serial and driver._x1 and
                            (current == target or (abs(current-target) <= (3 if data_ok else 1) and driver.pump_motion == 1)))
                elif (current, commanded) != (target, target):
                    self.update(faultDevice="valve")
                    raise ExecutionError(VALVE_CHANGED)
                # Reserve room for the upcoming guarded poll before entering
                # the last 3 uL. A valve sample still valid at the end of a
                # regular poll can otherwise expire during its 60 ms pause.
                # The guard stays in force once the marked window starts.
                approach = zero_return and not compare_rounds and not retried and current <= 5
                if monitor_valve and self.clock() - self.last_read["valve"] >= (
                        .15 if approach else MONITOR_INTERVAL):
                    check_valve()
                if self.clock() >= deadline:
                    timed_out()
                if monitor_valve and device == "pump":
                    moving_at_target = moving_at_target+1 if serial and current==target and driver.pump_motion==1 else 0
                if progress and current != target:
                    progress(current)
                stopped = device != "pump" or not serial or driver.pump_motion == 0
                if device == "pump":
                    self.update(matchingPumpSamples=count + 1 if current == target and commanded == target and stopped else 0)
                    if monitor_valve:
                        self.update(pumpVerification="confirming" if current == target else
                                    "near_target" if abs(current-target) <= (3 if data_ok else 1) else "tracking")
                if current == target and commanded == target and stopped:
                    count += 1
                    if count >= 2:
                        if monitor_valve:
                            if split:
                                # check_valve() in this iteration was already inside
                                # the joint freshness window.
                                with driver.read_window(min(review_until or deadline,
                                        self.last_read["pump"]+MONITOR_INTERVAL,
                                        self.last_read["valve"]+MONITOR_INTERVAL)):
                                    driver._check_pairing()
                                    self._before_motion()
                                    for role in ("pump", "valve"):
                                        with driver.client(role) as bus:
                                            bus.require_quiet()
                            elif compare_rounds and not retried:
                                # No command is issued here. Keep the final
                                # valve proof and both queues inside the last
                                # complete observation's freshness window.
                                with driver.read_window(min(deadline,
                                        self.last_read["pump"]+MONITOR_INTERVAL,
                                        self.last_read["valve"]+MONITOR_INTERVAL)):
                                    check_valve()
                                    driver._check_pairing()
                                    self.check_cancel()
                                    for role in ("pump","valve"):
                                        with driver.client(role) as bus:
                                            bus.require_quiet()
                            else:
                                check_valve()
                            if retried:
                                # A delayed pump frame may have arrived while
                                # we were checking the valve for the last time.
                                with driver.client("pump") as bus:
                                    bus.require_quiet()
                            if self.clock() >= deadline:
                                self.update(faultDevice="pump")
                                raise ExecutionError(READ_TIMEOUT)
                            if retried:
                                # Retain the duration and budget of the bounded
                                # recheck. Later matches use the stroke deadline.
                                with self.lock:
                                    self.status["pumpEndpointCheck"] = dict(
                                        self.status["pumpEndpointCheck"], positionUl=current,
                                        motion=driver.pump_motion, reason="verified_after_retry")
                                    self.status["lastPumpReadRetry"] = dict(attempt, reason="verified_after_retry")
                            if discrepancy is not None:
                                self.check_cancel()
                                if self.clock() >= min(review_until or deadline,deadline,
                                                       self.last_read["pump"]+MONITOR_INTERVAL,
                                                       self.last_read["valve"]+MONITOR_INTERVAL):
                                    raise ExecutionError(READ_TIMEOUT)
                                advisory = dict(discrepancy, finalUl=current, verifiedAt=self.status["lastPumpSampleAt"])
                                step_warnings.append(advisory)
                                self.update(lastVolumeWarning=advisory,
                                            volumeWarningCount=self.status["volumeWarningCount"]+1)
                            self.update(pumpVerification="verified")
                        if progress:
                            progress(current)
                        return
                else:
                    count = 0
                # Reach this point only after a complete validated pair,
                # including speed and motion. A moving zero never counts as
                # stopped. Out-of-range data already took the separate
                # exception path, including immediate STOP for motion == 1.
                fast_poll = False
                confirm_after = None
                now = self.clock()
                if (zero_return and not retried and not split
                        and current == commanded == 0 and zero_polls < ZERO_POLL_LIMIT):
                    if zero_until is None:
                        zero_until = min(deadline, self.last_read["pump"] + READ_WINDOW)
                    if now + ZERO_POLL_PAUSE < zero_until:
                        fast_poll = True
                        zero_polls += 1
                        if stopped:
                            confirm_after = now + POLL_PAUSE
                pause = ZERO_POLL_PAUSE if fast_poll else POLL_PAUSE
                self.wait(min(pause, max(0, deadline-now)))

        def describe_motion(motion, port, **values):
            # Report the command being verified, never infer flow from a port
            # readback. A concurrent stop must not re-enable the route display.
            with self.lock:
                self.check_cancel()
                self.status.update(motion=motion, motionPort=port, **values)
                if motion == "select":
                    for key in ("requestedTargetUl","requestedRateUlMin","matchingPumpSamples","pumpVerification"):
                        self.status.pop(key, None)
                self.event("Planned motion. Completion requires readback.", kind="motion_intent",
                           motion=motion, portId=port, stepId=self.status["stepId"],
                           phase=self.status["phase"], pumpPositionUl=self.status["pumpPositionUl"],
                           valvePort=self.status["valvePort"],
                           **{k:values[k] for k in ("requestedTargetUl","requestedRateUlMin") if k in values})
                self.check_cancel()

        def confirm_selection(pid):
            # The write returned a valid FC06 echo. Retry only an entirely
            # silent valve status read, never an incomplete frame or a write.
            serial = isinstance(driver, SerialDriver)
            deadline = (driver.valve_echo if serial else self.clock()) + TIMEOUT
            consecutive, missed, delay = 0, 0, FIRST_POLL
            if serial:
                driver.readback_deadline = deadline
            try:
                while (remaining := deadline - self.clock()) > 0:
                    self.wait(min(delay, remaining))
                    self.check_cancel()
                    if self.clock() >= deadline:
                        break
                    try:
                        current, goal = read_state("valve")
                    except NoResponse:
                        if serial:
                            driver._check_pairing()
                        missed += 1
                        self.event("No valve reply. Rechecking status only.", kind="valve_read_retry",
                                   portId=pid, missedReads=missed)
                        consecutive, delay = 0, RECHECK_DELAY
                        continue
                    if not 0 <= current <= 8 or goal != pid:
                        self.update(faultDevice="valve")
                        raise ExecutionError(VALVE_CHANGED)
                    consecutive = consecutive + 1 if current == pid else 0
                    delay = POLL_INTERVAL
                    if consecutive == 2:
                        if read_state("pump") != (position, position):
                            self.update(faultDevice="pump")
                            raise ExecutionError(PUMP_BUSY)
                        if serial:
                            driver._check_pairing()
                        self.check_cancel()
                        if self.clock() < deadline:
                            return
                        break
                self.update(faultDevice="valve")
                raise ExecutionError(VALVE_TIMEOUT)
            finally:
                if serial:
                    driver.readback_deadline = None

        def select(pid):
            nonlocal valve_port, idle_zero
            self.check_cancel()
            # Pump may not be moved during a valve transition.
            stable("pump", position, 3)
            idle_zero = None
            describe_motion("select", pid, action="Select " + label(pid), phase="prime" if prime_strokes else "select")
            current, target = read_state("valve")
            self.check_cancel()
            if (current, target) != (valve_port, valve_port):
                self.update(faultDevice="valve")
                raise ExecutionError(VALVE_CHANGED)
            if current != pid:
                if isinstance(driver, SerialDriver):
                    driver.select(pid, check_cancel=self._before_motion, expected=position, previous=valve_port)
                else:
                    driver.select(pid, check_cancel=self._before_motion)
                confirm_selection(pid)
            else:
                # Silence without a fresh write echo is never retried.
                stable("valve", pid, 3)
            valve_port = pid
            self.update(motion=None, motionPort=None)
            self.event("Valve position readback matched: " + label(pid), portId=pid)

        # An automatic STOP is consumed once. If a read, log sync or
        # cancellation fails, the normal fault handler must not resend it.
        stopped072 = {}

        def bound072():
            return (self.record.interrupted(self.status["runId"])
                    and not any((self.record.directory/name).exists() for name in (PENDING,PUMP_PENDING))
                    and connection_details(project["hardware"])==connection_details(driver.config))

        def level_two(anomaly, speed, context):
            nonlocal valve_port
            watch = stroke_watch
            self.check_cancel()
            if context is not None:
                comm083._stop(driver,None,speed,stopped072,context)
                ack,receipt=stopped072["ack"],stopped072["receipt"]
                receipt.update(interruptedMotion="dispense",interruptedPort=valve_port)
                driver._comm_context=(valve_port,speed)
            else:
                requested = utc_time()
                stopped072.update(requested=requested, ack=False)
                try:
                    reply = driver.stop()
                except Exception as failure:
                    self.update(stopError=str(failure), stopResultAt=utc_time(),
                                stopWritePrevented=_stop_write_prevented(failure))
                    raise
                ack = reply.get("command_acknowledged") is True
                receipt = dict(stopAttempted=True, stopRequestedAt=requested, stopResultAt=utc_time(),
                               stopAcknowledged=ack, interruptedMotion="dispense", interruptedPort=valve_port)
                stopped072.update(ack=ack, receipt=receipt)
            if not ack:
                raise ExecutionError("STOP acknowledgement unavailable.")
            self.update(pumpVerification="reviewing_zero",matchingPumpSamples=0)
            readback=driver.post_stop(self.power.check if self.power else None)
            receipt["postStopReadback"]=readback
            self.check_cancel()
            if (readback.get("reportedStopped") is not True or readback.get("samples")!=2
                    or readback.get("pumpMotion")!=0 or driver._ambiguous_single):
                raise ExecutionError(PUMP_BUSY)
            self._before_motion()
            review=driver.post_stop_zero(self.check_cancel,valve_port,speed)
            receipt["postStopReview"]=review
            self.check_cancel()
            detail=dict(anomaly,capacityUl=250,port=valve_port,stepId=self.status["stepId"],
                        strokeIndex=self.status["strokeIndex"],movingAtTargetSamples=moving_at_target)
            evidence=dict(self.status)
            if reviews:
                reviews.for_stop_check(evidence)
            def final_check(after, guard, until=None, *, on_outlier=None):
                # Check the original STOP facts separately from the *current*
                # lock. During an optical return the only acceptable lock is
                # the exact run/stroke-owned intent, verified again by guard.
                receipt["postStopReview"]=after
                guard()
                evidence.update(receipt)
                evidence.update(state="fault",faultDevice="pump",pumpVerification="out_of_range",
                                positionAnomaly=detail,recoveryRequired=True)
                from desktop import quick070
                if quick070.level(evidence)!=quick070.REVIEW:
                    raise ExecutionError("Post-STOP verification failed.")
                guard()
                if not bound072():
                    raise ExecutionError(STORAGE_ERROR)
                # Independent second group on reopened buses, never reuse
                # a sample from the first group or restart a partial review.
                audit=dict(state="checking",samples=0,time=utc_time(),port=valve_port,
                           speed=speed,readings=[])
                deadline=driver._clock()+READ_WINDOW
                if until is not None:
                    deadline = min(deadline, until)
                freshness=dict(pump=deadline,valve=deadline)
                driver.position_excursion=None
                try:
                    with driver.read_window(deadline),driver.stroke_sessions():
                        stamps=driver._zero_samples(audit,deadline,self.wait,freshness,
                                                    post_stop=True,on_outlier=on_outlier)
                        guard()
                        driver._check_pairing()
                        for role in ("pump","valve"):
                            with driver.client(role) as bus:
                                bus.require_quiet()
                    audit["state"]="verified"
                    result=dict(anomaly=detail,**receipt,finalReview=audit,volumeConfirmed=False)
                    return result, stamps, min(deadline,*freshness.values())
                except Exception as issue:
                    # A late, missing or malformed frame is never a recurrence.
                    audit.update(state="incomplete",error=str(issue))
                    if driver._comm_gap:
                        audit["groupOffset"]=3
                    if (type(issue) is ZeroMismatch and watch
                            and driver._clock() < min(deadline,*freshness.values())):
                        audit.update(state="mismatch",errorClass="ZeroMismatch")
                    receipt["postStopReview"]=audit
                    raise

            def journal(confirmed, guard):
                result, stamps, limit = confirmed
                guard()
                if reviews:
                    reviews.journal(self, result)
                else:
                    self.event("26844: automatic STOP and zero checks passed. Actual dispensed volume unknown. No repeat.",
                               kind="automatic_zero_review",stepId=detail["stepId"],strokeIndex=detail["strokeIndex"],
                               evidence=deepcopy(result))
                self.check_cancel()
                self.record.sync_stroke()
                guard()
                if not bound072():
                    raise ExecutionError(STORAGE_ERROR)
                if driver._clock()>=limit:
                    raise ExecutionError(READ_TIMEOUT)

            try:
                # One entrance from either group. A failure in the second
                # group invalidates the entire first group as well.
                confirmed = None
                if review.get("state") == "verified":
                    try:
                        confirmed = final_check(review, self._before_motion)
                    except ZeroMismatch:
                        if not (watch and watch.persistent(step, valve_port, detail, speed, receipt)):
                            raise
                        driver.position_excursion = anomaly
                if confirmed is not None:
                    journal(confirmed, self._before_motion)
                elif watch and watch.persistent(step, valve_port, detail, speed, receipt):
                    started = driver._clock()
                    if not bound072():
                        raise ExecutionError(STORAGE_ERROR)
                    receipt[watch.first_mismatch] = deepcopy(receipt["postStopReview"])
                    confirmed = watch.attempt(driver, detail, speed, receipt, final_check, journal, started)
                else:
                    raise ExecutionError("Post-STOP verification failed.")
                result, stamps, limit = confirmed
                if reviews and reviews.diverted is not None:
                    if (reviews.diverted!=reviews.key or not result.get("p1Waste") or watch.port!=8
                            or valve_port!=1 or self.status.get("valvePort")!=8):
                        raise ExecutionError(VERIFY_FIRST)
                    valve_port=8
                    if auto_p8 is not None:
                        auto_p8.stamp=watch.stamp
                self._before_motion()
                with self.lock:
                    self.check_cancel()
                    if driver._clock()>=limit:
                        raise ExecutionError(READ_TIMEOUT)
                    driver._position_at.update(stamps)
                    self.last_read.update({k:v[0] for k,v in stamps.items()})
                    driver.pump_motion,driver.pump_speed=0,speed
                    if result.get("p1Waste"):
                        driver._position_pair=(0,0)
                    self.status.update(level2Review=result,pumpPositionUl=0,pumpTargetUl=0,
                         pumpMotion=0,pumpSpeedUlSec=speed,valvePort=valve_port,matchingPumpSamples=3,
                         lastPumpSampleAt=stamps["pump"][1],lastValveSampleAt=stamps["valve"][1],
                         pumpVerification="verified")
            except Exception:
                driver.position_excursion=anomaly
                raise

        def move(target, rate, progress=None):
            nonlocal idle_zero
            nonlocal position, motion_attempted, step_done, moving_at_target, weight, adjusted_stroke, stroke_watch
            stroke_watch = None
            adjusted_stroke = None
            original_position, requested = position, target
            moving_at_target = 0
            self.check_cancel()
            current, pending = read_state("pump")
            self.check_cancel()
            if current != position or pending != position:
                self.update(faultDevice="pump")
                raise ExecutionError("Pump position does not match the expected position. The next move was not started.")
            check_valve()
            describe_motion("aspirate" if target > position else "dispense", valve_port,
                            requestedTargetUl=target, requestedRateUlMin=rate, matchingPumpSamples=0,
                            strokeIndex=self.status.get("strokeIndex", 0)+1, pumpVerification="tracking")
            self._require_service_clear()
            serial = isinstance(driver, SerialDriver)
            # Bind observation to the actual destination, never to a
            # label or the existence of a P8 checkbox elsewhere in the run.
            if (self.app_version in ("0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0") and serial and driver._x1 and x1_check is not None
                    and reviews and self.record and self.record.log and not prime_strokes
                    and valve_port in range(1,9) and target == 0 and position > 0):
                from p8home079 import OriginalPort, destination
                phase = self.status.get("phase")
                role = destination(project,step,phase,valve_port)
                if role == "waste" and valve_port == 8 and auto_p8 is not None:
                    stroke_watch = auto_p8
                elif role:
                    stroke_watch = OriginalPort(self,project,reviews,x1_check,valve_port,phase)
                    stroke_watch.usage=usage
                    stroke_watch.divert = (self.app_version in ("0.8.5","1.0.0") and valve_port==1 and role=="chip"
                        and phase in ("delivery","chip_rinse")
                        and acknowledgements.get("autoP1WasteRecovery") is True)
            monitoring=False
            comm_reviewed=False
            try:
                with driver.stroke_sessions() if serial else nullcontext():
                    if observer is not None:
                        try:
                            observer.begin(position, target, rate, valve_port)
                        except Exception:
                            observer.lost = True
                    if dispenses is not None and position > target:
                        try:
                            dispenses.begin(self.status, valve_port, position, target, rate)
                        except Exception:
                            dispenses.lost = True
                    motion_attempted = True  # A failed write may nevertheless have reached the device.
                    if serial:
                        driver.move(target, rate, check_cancel=self._before_motion, expected=position, route=valve_port)
                    else:
                        driver.move(target, rate, check_cancel=self._before_motion)
                    echoed = self.clock()
                    if reviews:
                        reviews.acknowledged(self.status, valve_port, original_position, target)
                    duration = abs(target - position) / rate * 60
                    timeout = duration + 8
                    def track(value):
                        # Only accepted positions count. Never infer the last unit
                        # from target proximity, time, or an anomaly.
                        estimate = step_done + abs(value-position)*60/rate
                        with self.lock:
                            self.status["stepFraction"]=tm.fraction(estimate,weight)
                            if progress:
                                progress(value)
                    with self.lock:
                        self._timer.begin(echoed)
                    with driver.read_window(echoed+timeout) if serial else nullcontext():
                        monitoring=True
                        confirmed = stable("pump", target, timeout, track, monitor_valve=True, speed=int(rate // 60))
            except PositionExcursion:
                anomaly=driver.position_excursion if serial else None
                if not (monitoring and self.app_version in ("0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0") and armed and self.record and self.record.log
                        and driver._x1 and not driver._ambiguous_single and anomaly and anomaly.get("raw")==26844
                        and original_position>target==0 and valve_port in range(1,9)
                        and self.status.get("motion")=="dispense" and self.status.get("state")=="running"
                        and not any(self.status.get(k) for k in ("primeCount","stopRequestedAt","powerWarning","storageError"))
                        and not self.cancel.is_set()
                        and (reviews.claim_stop(self.status) if reviews else
                             not any(self.status.get(k) for k in ("zeroReview","level2Review","pumpReadRetries")))):
                    raise
                context=None
                if (self.app_version in ("0.8.4","0.8.5","1.0.0") and acknowledgements.get("autoCommResume") is True
                        and stroke_watch and self.clock()<echoed+timeout):
                    context=comm083.outlier_context(stroke_watch,driver,step,anomaly,int(rate//60))
                try:
                    level_two(anomaly,int(rate//60),context)
                except Exception as fault:
                    self.check_cancel()
                    if (context is not None and comm083.recover(stroke_watch,driver,step,
                            fault,int(rate//60),echoed+timeout,stopped072,outlier=context)):
                        comm_reviewed=True
                    else:
                        driver.position_excursion=anomaly
                        self.update(level2Blocked=True)
                        raise
                finally:
                    driver._comm_context=driver._comm_gap=None
                confirmed=0
                moving_at_target=0
                track(0)
            except hardware.HardwareError as failure:
                if not (monitoring and armed and stroke_watch and self.app_version in ("0.8.3","0.8.4","0.8.5","1.0.0")
                        and acknowledgements.get("autoCommResume") is True
                        and original_position > target == 0 and not stopped072):
                    raise
                if not comm083.recover(stroke_watch, driver, step, failure, int(rate//60),
                                       echoed+timeout, stopped072):
                    self.check_cancel()
                    raise
                confirmed=0
                moving_at_target=0
                comm_reviewed=True
                track(0)
            with self.lock:
                self._timer.end(self.clock())
            if adjusted_stroke is not None:
                if confirmed != adjusted_stroke["finalUl"] or not target or position:
                    raise ExecutionError(PUMP_BUSY)
                # Keep the original intent in the archive. Rebase only
                # this draw and the following discharge, never later doses.
                delta = confirmed-target
                out_rate = rate if self.status["phase"] == "conditioning" else step["flowUlMin"]
                weight += delta*60*(1/rate + 1/out_rate)
                duration = confirmed*60/rate
                target = confirmed
            step_done += duration
            if observer is not None:
                try:
                    observer.finish(target)
                except Exception:
                    observer.lost = True
            position = target
            if adjusted_stroke is not None:
                self.event("Draw endpoint verified within tolerance.", kind="draw_reconciled",
                           portId=valve_port, stepId=self.status["stepId"], phase=self.status["phase"],
                           evidence=adjusted_stroke.copy())
                self.check_cancel()
                self.update(stepFraction=tm.fraction(step_done,weight))
            if self.app_version in ("0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0") and self.record is not None:
                # This receipt is recorded only after stable() has completed
                # and the motion bus sessions have closed. An intent alone
                # cannot count as a verified stroke, even after recovery.
                self.check_cancel()
                sid, idx = self.status["stepId"], self.status["strokeIndex"]
                review = self.status.get("zeroReview") or {}
                if reviews and reviews.claimed == 1:
                    if not bound072():
                        raise ExecutionError(STORAGE_ERROR)
                    reviews.journal(self, review)
                diverted=bool(reviews and reviews.diverted is not None)
                self.event("Endpoint verified at P8. Chip delivery unverified." if diverted else
                           "Stroke endpoint verified by readback.", kind="stroke_verified",
                           stepId=sid, strokeIndex=idx, portId=1 if diverted else valve_port,
                           **(dict(p1WasteReviewed=True,endPort=8,volumeConfirmed=False) if diverted else {}),
                           phase=self.status["phase"], direction="aspirate" if requested>original_position else "dispense",
                           fromUl=original_position, requestedUl=requested, positionUl=target,
                           flowUlMin=rate, reviewedZero=(bool(reviews.claimed) if reviews else
                               review.get("strokeIndex")==idx and review.get("state")=="verified"),
                           **(dict(commReviewed=True,volumeConfirmed=False) if comm_reviewed else {}))
                try:
                    self.record.sync_stroke()
                except OSError as exc:
                    self.update(storageError=STORAGE_ERROR)
                    raise ExecutionError(STORAGE_ERROR) from exc
                self.check_cancel()
            level = reviews.claimed if reviews else 0
            if reviews:
                with self.lock:
                    self.check_cancel()
                    if reviews.diverted is not None:
                        self.status["autoP1WasteCount"]=self.status.get("autoP1WasteCount",0)+1
                        self.status.pop("p1WasteUnconfirmed",None)
                    reviews.finish(self.status)
            if dispenses is not None and original_position > requested:
                try:
                    dispenses.finish("reviewed" if level or comm_reviewed else "verified", level)
                except Exception:
                    dispenses.lost = True
            self.update(motion=None, motionPort=None)
            if (self.app_version in ("0.8.4","0.8.5","1.0.0") and stroke_watch and original_position>target==0
                    and acknowledgements.get("autoCommResume") is True):
                from boundary084 import IdleZero
                idle_zero=IdleZero(stroke_watch,int(rate//60))
                if stopped072:
                    driver._idle_stop_consumed=True
            if stopped072 and getattr(stroke_watch,"divert",False):
                driver._idle_stop_consumed=True
            stopped072.clear()
            return position

        def transfer(source, waste, volume, intake, output, phase):
            select(source)
            self.update(action="Aspirate from " + label(source), phase=phase)
            accepted = move(volume, intake)
            select(waste)
            self.update(action="Dispense to " + label(waste), phase=phase)
            move(0, output)
            # This records a verified stroke destination, never a liquid sensor value.
            self.update(lastDispense={"stepId": self.status["stepId"], "phase": phase,
                                      "sourcePort": source, "portId": waste})
            return accepted

        def rinse(source, waste, volume, intake, output, cycles, phase):
            for cycle in range(cycles):
                accepted = transfer(source, waste, volume, intake, output, phase)
                if phase == "chip_rinse":
                    with self.lock:
                        self.status["chipRinseVolumeUl"] += accepted
                self.event(f"{phase} cycle {cycle + 1} completed", volumeUl=accepted, portId=waste)

        def prime(step):
            source, waste, rate = int(step["sourcePort"]), int(step["wastePort"]), step["flowUlMin"]
            discharged = 0
            for index, amount in enumerate(prime_strokes, start=1):
                self.check_cancel()
                self.update(phase="prime", primeIndex=index, primeStrokeUl=amount)
                transfer(source, waste, amount, rate, rate, "prime")
                # Count only complete, position-confirmed returns to zero.
                # The liquid/air fraction cannot be inferred from displacement.
                discharged += amount
                self.update(primeDischargedUl=discharged)
                self.event("Priming stroke completed (position readback).", stepId=step["id"], phase="prime",
                           sourcePort=source, portId=waste, volumeUl=amount, primeIndex=index,
                           primeCount=len(prime_strokes), primeStrokeUl=amount, primeDischargedUl=discharged)

        try:
            if acknowledgements.get("autoCommResume") is True and self.app_version in ("0.8.3","0.8.4","0.8.5","1.0.0"):
                import comm083  # pre-load before any actuation
            self._acquire()
            self._require_service_clear()
            if self.record and (self.record.directory / PUMP_PENDING).exists():
                raise ExecutionError(PUMP_REVIEW)
            if self.record and (self.record.directory / PENDING).exists():
                raise ExecutionError("Review the pending valve selection in Manual tests.")
            if self.record and self.record.marker.exists():
                with self.lock:
                    self._load_interruption()
                return
            if self.record:
                try:
                    snapshot = {"format": "microwell-run-archive", "version": 1,
                                "appVersion": self.app_version, "runId": self.status["runId"],
                                "startedAt": self.status["startedAt"], "mode": self.status["mode"],
                                "projectSnapshot": project, "acknowledgements": acknowledgements}
                    if self._run_identities is not None:
                        snapshot["deviceIdentities"] = self._run_identities
                    self.record.prepare(snapshot)
                except OSError as exc:
                    raise ExecutionError(STORAGE_ERROR) from exc
            try:
                wire063.start()
                captured=True
                if self.record:
                    import observe068
                    observer = observe068.Observer()
                    wire063.attach(observer)
            except Exception:
                pass
            if self.record and self.app_version in ("0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0"):
                try:
                    import tails077
                    dispenses = tails077.Recorder(self.record.directory, self.status["runId"], self.app_version)
                    wire063.attach_dispenses(dispenses)
                except Exception:
                    self.update(dispenseDiagnostics=dict(attempted=0, saved=0, issues=1))
            self.power = PowerGuard()
            self.update(sleepProtected=self.power.start())
            self.check_cancel()
            driver = (self.driver_factory(project["hardware"], x1_check=x1_check) if x1_check is not None
                      else self.driver_factory(project["hardware"]))
            if isinstance(driver, SerialDriver):
                driver.monitor(self.clock, self.check_cancel)
            self.check_cancel()
            driver.identify()
            self.check_cancel()
            # No automatic Home; the operator prepares and verifies the empty position.
            if read_state("pump") != (0, 0):
                raise ExecutionError("Both current and target pump positions must be 0 µL before starting. Complete fluid-path preparation and zeroing first.")
            stable("pump", 0, 3)
            vc, vt = read_state("valve")
            if vc == vt == 0:
                raise ExecutionError("P0 is the reset position. Select a working port in Manual tests before starting.")
            if x1_check is not None and vc != x1_check.position:
                raise ExecutionError(X1_INVALID)
            if vc != vt or not 1 <= vc <= 8:
                raise ExecutionError("The initial valve position has not been confirmed.")
            stable("valve", vc, 3)
            valve_port = vc
            if self.record:
                try:
                    self.record.begin(self.status["runId"])
                except OSError as exc:
                    armed = self.record.marker.exists()
                    raise ExecutionError(STORAGE_ERROR) from exc
            armed = True
            if (self.app_version in ("0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0") and acknowledgements.get("autoP8Home") is True
                    and reviews and not prime_strokes and self.record and self.record.log
                    and x1_check is not None and isinstance(driver, SerialDriver) and driver._x1):
                from p8home079 import AutomaticP8
                auto_p8 = AutomaticP8(self, project, reviews, x1_check)
            with self.lock:
                self.check_cancel()
                self.status["state"] = "running"
            self.event("Hardware run started. Displayed volumes are position-derived estimates, not flow sensor measurements.",
                       x1Verified=x1_check is not None, initialValvePort=valve_port)
            for step in project["steps"]:
                self.check_cancel()
                step_done,weight=0.,tm.step_seconds(step)
                self.update(stepId=step["id"], pulseIndex=0, deliveryStage=None, stepFraction=0.)
                if step["type"] == "prime":
                    prime(step)
                elif step["type"] == "checkpoint":
                    checkpoint(step)
                elif step["type"] == "wait":
                    self.update(action=step.get("label", "Wait"), phase="wait")
                    hold(step["durationSec"])
                elif step["type"] == "chip_rinse":
                    rinse(step["washPort"], step["chipPort"], int(step["volumeUl"]),
                          step["aspirateFlowUlMin"], step["flowUlMin"], int(step["cycles"]), "chip_rinse")
                elif step["type"] == "wash":
                    rinse(step["washPort"], step["wastePort"], int(step["volumeUl"]), step["aspirateFlowUlMin"], step["flowUlMin"], int(step["cycles"]), "wash")
                else:
                    if step.get("conditioningCycles", 0):
                        rinse(step["sourcePort"], step["wastePort"], int(step["conditioningUl"]), step["aspirateFlowUlMin"], step["aspirateFlowUlMin"], int(step["conditioningCycles"]), "conditioning")
                    total = int(step["volumeUl"] + step["transitionUl"])
                    select(step["sourcePort"])
                    self.update(action="Filling from " + label(step["sourcePort"]), phase="preparation")
                    total = move(total, step["aspirateFlowUlMin"])
                    select(step["chipPort"])
                    flow = register_rate(step["flowUlMin"], "Continuous delivery rate")
                    self.update(deliveryStage="transition" if step["transitionUl"] else "formal")

                    def progress(current):
                        out = max(0, min(total, total - current))
                        self.update(deliveryStage="transition" if out < step["transitionUl"] else "formal",
                                    formalVolumeUl=dose_before + max(0, out - step["transitionUl"]),
                                    displacedVolumeUl=displaced_before + min(step["transitionUl"], out))

                    self.update(action="Continuous delivery to " + label(step["chipPort"]), phase="delivery")
                    move(0, flow, progress)
                    dose_before += total-step["transitionUl"]
                    displaced_before += step["transitionUl"]
                if read_state("pump") != (position, position):
                    self.update(faultDevice="pump")
                    raise ExecutionError("The pump position changed while waiting. Further actions were cancelled.")
                check_valve()
                if step["type"] == "infuse":
                    self.update(lastDispense={"stepId": step["id"], "phase": "delivery",
                                              "sourcePort": step["sourcePort"], "portId": step["chipPort"]})
                self.update(lastCompletedStepId=step["id"],stepFraction=.999)
                self.event("Step completed (position readback)", kind="step_completed", stepId=step["id"],
                           **({"volumeWarnings":step_warnings.copy()} if step_warnings else {}))
                step_warnings.clear()
            with self.lock:
                self.check_cancel()
                action = _prime_notice(project, PRIME_COMPLETE) if prime_strokes else "Protocol completed (position readback). Actual delivery still requires verification."
                message = _prime_notice(project, PRIME_COMPLETE) if prime_strokes else "Hardware run completed. Actual flow-rate accuracy has not been verified."
                elapsed = self.clock() - self.started
                self.update(pumpDuty=self._timer.view(self.started+elapsed,elapsed))
                publish_trace()
                if self.record:
                    self.event(message, summary=self._summary("completed", elapsed))
                    self.check_cancel()
                    try:
                        self.record.complete()
                    except OSError as exc:
                        raise ExecutionError(STORAGE_ERROR) from exc
                    self.status["archiveState"] = "complete"
                self.status.update(state="completed", action=action, phase="completed", elapsedSeconds=elapsed)
            if not self.record:
                self.event(message)
        except Exception as exc:
            # An idle read failure cannot issue a second STOP for an already
            # reviewed, stationary stroke. Do not re-label its historical ACK
            # as a new result. The next pump target independently re-arms STOP.
            if isinstance(driver,SerialDriver) and getattr(driver,"_idle_stop_consumed",False):
                motion_attempted=False
            # Capture context before clearing the live route. Send STOP before
            # any disk I/O and keep the request separate from its outcome.
            with self.lock:
                self.status.setdefault("interruptedMotion", self.status.get("motion"))
                self.status.setdefault("interruptedPort", self.status.get("motionPort"))
                if motion_attempted:
                    self.status.setdefault("stopRequestedAt", utc_time())
                invalid = driver.position_excursion if isinstance(driver,SerialDriver) else local_anomaly
                if invalid:
                    s = self.status
                    detail = dict(invalid, capacityUl=250, port=valve_port, stepId=s.get("stepId"),
                                  strokeIndex=s.get("strokeIndex"), lastValidUl=s.get("pumpPositionUl"),
                                  lastValidTargetUl=s.get("pumpTargetUl"), lastValidAt=s.get("lastPumpSampleAt"),
                                  movingAtTargetSamples=moving_at_target)
                    # Last in-range observation is historical; never refresh its timestamp.
                    s.update(positionAnomaly=detail, faultDevice="pump", pumpVerification="out_of_range",
                             matchingPumpSamples=0)
                    self.last_read.pop("pump",None)
                check = self.status.get("pumpEndpointCheck", {})
                if check.get("reason") in ("rechecking","readback"):
                    # Keep the first missing exchange even on a second fault.
                    # Any fresh sample is distinct from a verified end position.
                    retry = self.status["lastPumpReadRetry"]
                    changes = dict(reason="recheck_failed")
                    if not retry["freshRead"] and retry_started is not None:
                        changes["elapsedMs"] = round((self.clock()-retry_started)*1000, 3)
                    self.status["pumpEndpointCheck"] = dict(check, **changes)
                    self.status["lastPumpReadRetry"] = dict(retry, reason="recheck_failed")
                self.update(motion=None, motionPort=None, checkpoint=None,
                            stopAttempted=motion_attempted, state="stopping",
                            interruptedConnection=connection_details(project["hardware"]))
            cancelled = isinstance(exc, Cancelled)
            if hasattr(exc, "device"):
                self.update(faultDevice=exc.device)
            if getattr(exc, "transaction", None):
                self.update(faultTransaction=exc.transaction)
            acknowledged = None
            observation_end = None
            if stopped072:
                acknowledged=stopped072["ack"]
                self.update(stopRequestedAt=stopped072["requested"])
                self.update(**stopped072.get("receipt",{}))
                observation_end=self.clock()
            elif motion_attempted:
                try:
                    result = driver.stop()
                    acknowledged = bool(result.get("command_acknowledged"))
                    self.update(stopResultAt=utc_time(), stopAcknowledged=acknowledged)
                    if acknowledged and isinstance(driver, SerialDriver):
                        try:
                            readback = driver.post_stop(self.power.check if self.power else None)
                        except Exception as diagnostic_error:
                            # A readback problem cannot undo a confirmed STOP echo.
                            readback = dict(time=utc_time(), reportedStopped=None, samples=0,
                                            error=str(diagnostic_error), errorClass=type(diagnostic_error).__name__)
                        tx = getattr(exc,"transaction",{}) or {}
                        if ((driver._ambiguous_single or (driver._split_pump
                                and getattr(exc, "device", None) == "pump"
                                and tx.get("function") == 3 and tx.get("count") == 1))
                                and readback.get("reportedStopped") is True):
                            # An outstanding FC03 singleton can masquerade as motion=0.
                            readback.update(reportedStopped=None,
                                error="Stopped state unconfirmed after an ambiguous single-register response.")
                        self.update(postStopReadback=readback)
                    observation_end=self.clock()
                    self.event("One STOP command was acknowledged. Physical stop remains unconfirmed." if acknowledged else
                               "STOP acknowledgement is unconfirmed. The command was not retried; check the devices.")
                except Exception as stop_error:
                    observation_end=self.clock()
                    acknowledged = False
                    self.update(stopResultAt=utc_time(), stopError=str(stop_error),
                                stopWritePrevented=_stop_write_prevented(stop_error))
                    self.event("STOP acknowledgement is unconfirmed. The command was not retried; check the devices.", error=str(stop_error))
            if isinstance(driver,SerialDriver) and getattr(driver,"isolated_alert",False):
                self.update(level2Blocked=True)
            # The STOP decision and movement time are final. These independent
            # observations can never update the active stroke or release a run.
            if (not stopped072 and invalid and acknowledged and self._timer.start is not None
                    and isinstance(driver, SerialDriver) and driver._x1
                    and valve_port in range(1, 9) and self.status.get("interruptedMotion") == "dispense"
                    and self.status.get("requestedTargetUl") == 0):
                audit = dict(state="unavailable", samples=0, time=utc_time(), port=valve_port)
                prior = self.status.get("postStopReadback") or {}
                if (prior.get("reportedStopped") is True and prior.get("samples")==2
                        and prior.get("pumpMotion")==0 and not prior.get("error")):
                    try:
                        audit = driver.post_stop_zero(self.power.check if self.power else None,
                                                      valve_port, int(self.status["requestedRateUlMin"]//60))
                    except Exception as issue:
                        audit.update(error=str(issue), errorClass=type(issue).__name__)
                self.update(postStopReview=audit)
            elif (not invalid and acknowledged and self._timer.start is not None
                  and isinstance(driver, SerialDriver) and driver._x1 and isinstance(exc, NoResponse)
                  and valve_port in range(1, 9) and valve_port == self.status.get("interruptedPort")):
                self.update(**poststop066.observe(driver, self.status, self.power.check if self.power else None,
                                                  time.sleep, READ_WINDOW, MONITOR_INTERVAL))
            if isinstance(driver, SerialDriver):
                self.update(transactionTrace=list(driver.trace))
            publish_trace()
            state = "stopped" if cancelled else "fault"
            elapsed = self.clock() - self.started
            with self.lock:
                tx=getattr(exc,"transaction",{}) or {}
                lost_echo=tx.get("function")==6 and tx.get("register")==4 and tx.get("mayHaveExecuted") is not False
                unverified = self._timer.start is not None and (self.status.get("postStopReadback") or {}).get("reportedStopped") is not True
                # Keep the earlier two motion words as history. A later nonzero
                # word invalidates confidence in the estimated duration.
                latest = (self.status.get("postStopReview") or {}).get("last") or {}
                if latest.get("motion",0) != 0 or self.status.get("postStopWarning"):
                    unverified = True
                self._timer.end(observation_end if observation_end is not None else self.started+elapsed,
                                uncertain=lost_echo or unverified)
                self.update(pumpDuty=self._timer.view(self.started+elapsed,elapsed))
                self.update(state=state, action="Further commands were cancelled. Physical stop requires confirmation.",
                            error=str(exc), stopAcknowledged=acknowledged, physicalStopConfirmed=False,
                            recoveryRequired=armed, elapsedSeconds=elapsed,
                            archiveState="incomplete" if self.record and self.record.log else "unavailable")
                # Label only an exhausted, stationary final dispense. No
                # protocol actions, completion receipt, or latch mutation.
                if (self.app_version in ("0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0") and armed and self.record and self.record.log
                        and not self.cancel.is_set() and not cancelled and stopped072):
                    try:
                        import outcome080
                        if outcome080.classify(project,self.status) == outcome080.ENDED:
                            self.update(scheduleOutcome=outcome080.ENDED)
                    except Exception:
                        # Presentation failure cannot mask the original fault.
                        pass
                self.event(str(exc), interrupted=True, faultDevice=self.status.get("faultDevice"),
                           summary=self._summary(state, elapsed))
                # Never perform archival writes before the stop decision.
                if (armed and self.record and self.record.log and self.app_version in ("0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0")
                        and not self.status.get("storageError")):
                    try:
                        self.record.seal_progress()
                        if self.status.get("scheduleOutcome") == "ended_unverified":
                            self.update(scheduleSaved=True)
                    except (OSError, ValueError):
                        self.update(storageError=STORAGE_ERROR)
        finally:
            if dispenses is not None:
                try:
                    self.update(dispenseDiagnostics=dispenses.close(self.status["state"]))
                except Exception:
                    self.update(dispenseDiagnostics=dict(attempted=dispenses.attempted, saved=0, issues=1))
            if captured:
                try:
                    if observer is not None:
                        observer.save(self.record, self.app_version, project["hardware"], self.status, wire063)
                except Exception:
                    pass  # Terminal telemetry is never used for control, archive or handoff.
                try:
                    wire063.finish()
                except Exception:
                    pass
            if self.power is not None:
                try:
                    self.power.close()
                except RuntimeError as exc:
                    # The on-disk terminal event is already sealed. Expose this
                    # cleanup warning without appending to a finalized log.
                    self.update(powerWarning=str(exc))
                self.power = None
            self.update(sleepProtected=False)
            if self.app_version in ("0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0") and self.status.get("dispenseDiagnostics", {}).get("attempted"):
                try:
                    import bundle077
                    self.update(diagnosticsReady=bundle077.publish(
                        self.record, self.status["runId"], self.status["dispenseDiagnostics"]))
                except Exception:
                    self.update(diagnosticsReady=False)
            self._release()
