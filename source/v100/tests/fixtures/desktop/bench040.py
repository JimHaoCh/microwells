"""Isolated in-memory HC pair for the Windows *preview* only.

The same application checks, RTU codec and stop path run against two virtual
wires. No serial library, Windows device discovery, or fallback transport.
The fixture helpers below are not commands and never clear a controller lock.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
from threading import RLock
from time import monotonic

import hardware
import modbus


PUMP, VALVE = "COM904", "COM905"
_FILE = "bench040-offline.json"
_MODES = {"normal", "stale"}
_CASES = {
    "normal": dict(position=0, target=0),
    "stopped": dict(target=36),
    "stale": {},
    "offline": dict(connected=False),
    "alarm": dict(alarm=1),
    "power": dict(position=0, target=0, power_loss=True),
    "moving": dict(motion=1),
    "identity": dict(identity_ok=False),
}


def example(key):
    """Detached teaching fixture. Does not touch the operational simulator."""
    if key not in _CASES:
        raise ValueError("Unknown rehearsal scenario.")
    data = dict(position=36, target=100, motion=0, speed=1, port=2,
                valve_target=2, alarm=0, connected=True, identity_ok=True,
                power_loss=False, scenario=key, writes=0)
    data.update(_CASES[key])
    return data


def configure(config):
    """Bind a preview project to fictional endpoints, never to saved USB IDs."""
    config.pop("usbPairing", None)
    for key, port in (("pump", PUMP), ("valve", VALVE)):
        config[key] = dict(port=port, address=128, baudrate=9600)
    return config


class _Wire:
    def __init__(self, rig, port, timeout):
        self.rig, self.port, self.timeout = rig, port, timeout
        self.closed = False
        self._buffer = bytearray()

    @property
    def in_waiting(self):
        return len(self._buffer)

    def reset_input_buffer(self):
        self._buffer.clear()

    def write(self, data):
        if self.closed:
            raise modbus.ModbusError("Closed simulator.")
        self._buffer.extend(self.rig.reply(self.port, bytes(data)))
        return len(data)

    def read(self, n):
        if self.closed:
            raise modbus.ModbusError("Closed simulator.")
        data = bytes(self._buffer[:n])
        del self._buffer[:n]
        return data

    def close(self):
        self.closed = True
        self._buffer.clear()


class _Bench:
    def __init__(self, folder):
        self.lock = RLock()
        self.path = Path(folder) / _FILE if folder is not None else None
        self.reading = example("normal")
        self.stop_mode = "stale"
        self.stroke = None
        if self.path is not None:
            if self.path.parent.name.casefold() == "microwellflow":
                raise ValueError("Use a separate preview workspace.")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists():
                self._load()

    def _load(self):
        saved = json.loads(self.path.read_bytes())
        data, mode = saved["reading"], saved["stop_mode"]
        valid = (isinstance(data, dict) and data.keys() == self.reading.keys()
                 and all(type(data[k]) is type(v) for k, v in self.reading.items())
                 and data["scenario"] in _CASES and mode in _MODES
                 and data["motion"] in (0, 1) and data["speed"] in (1, 2)
                 and 1 <= data["port"] == data["valve_target"] <= 8
                 and 0 <= data["position"] <= 250 and 0 <= data["target"] <= 250
                 and data["alarm"] in (0, 1) and data["writes"] >= 0)
        if not valid:
            raise ValueError("Invalid offline simulator state.")
        self.reading, self.stop_mode = data, mode
        # A closed simulated process cannot continue to move a simulated pump.
        # Keep the last recorded position and uncompleted target for review.
        if data["motion"] and data["scenario"] != "moving":
            data.update(motion=0, scenario="stale" if data["position"] != data["target"] else "stopped")
            self.save()

    def save(self):
        if self.path is not None:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(reading=self.reading, stop_mode=self.stop_mode)), encoding="utf-8")
            tmp.replace(self.path)

    def _pending(self):
        return self.path is not None and any((self.path.parent / name).exists() for name in
                                             ("manual-pump.pending", "manual-valve.pending", "interrupted.run"))

    def update(self):
        if self.stroke is None:
            return
        start, when = self.stroke
        data = self.reading
        # Accelerated demonstration, ~12 s for a 100 µL stroke at 60 µL/min.
        distance = min(abs(data["target"] - start), int((monotonic() - when) * data["speed"] * 8))
        pos = start + (distance if data["target"] > start else -distance)
        data["position"] = pos
        if pos == data["target"]:
            self.stroke = None
            data.update(motion=0, scenario="normal")
            self.save()

    def snapshot(self):
        with self.lock:
            self.update()
            return self.reading.copy()

    def ports(self):
        with self.lock:
            if not self.reading["connected"]:
                return []
            out = []
            for name, port in (("PUMP", PUMP), ("VALVE", VALVE)):
                unit = "OTHER" if name == "PUMP" and not self.reading["identity_ok"] else name
                out.append(dict(port=port, serial_number="SIM-" + unit, location="OFFLINE-" + unit,
                                description="Microwell SIM " + unit, vid=0, pid=0, hardware_id="SIM-" + unit))
            return out

    def open(self, *, port, baudrate, timeout=0.75, **kwargs):
        with self.lock:
            if (not isinstance(port, str) or port.upper() not in (PUMP, VALVE)
                    or baudrate != 9600 or not self.reading["connected"]):
                raise modbus.ModbusError("Offline preview only. Use SIM COM904 / COM905 at 9600 Bd.")
            if self.reading["power_loss"]:
                raise modbus.ModbusError("Power interruption during motion. Zero reference unverified.")
            return _Wire(self, port.upper(), timeout)

    def _read(self, pump, register, count):
        d = self.reading
        kind = (512 if d["identity_ok"] else 0) if pump else 1
        fields = {27:128, 28:4, 29:kind, 30:256, 31:d["alarm"] if pump else 0}
        if pump:
            fields.update({3:d["position"], 4:d["target"], 7:d["speed"], 8:d["motion"]})
        else:
            fields.update({1:d["port"], 2:d["valve_target"]})
        full = register == 1 and count == 31 and not pump
        keys = range(register, register + count)
        if not 1 <= count <= 31 or not (full or all(k in fields for k in keys)):
            raise modbus.ModbusError("Unsupported simulator register.")
        return b"".join(fields.get(k, 0).to_bytes(2, "big") for k in keys)

    def _write(self, pump, register, value):
        d = self.reading
        if not d["identity_ok"] or d["power_loss"]:
            raise modbus.ModbusError("Simulator identity or reference not verified.")
        if pump and register == 8 and value == 0:
            self.stroke = None
            d["motion"] = 0
            # Two educational profiles. The linked run exercises recovery
            # with a stopped, matched reading. The manual rehearsal defaults
            # to a retained target. Both leave the app's own markers intact.
            automatic = self.path is not None and (self.path.parent / "interrupted.run").is_file()
            if automatic or self.stop_mode == "normal":
                d["target"] = d["position"]
            d["scenario"] = "stopped" if d["target"] == d["position"] else "stale"
        elif (d["alarm"] or d["motion"] or d["position"] != d["target"] or
              d["port"] != d["valve_target"]):
            raise modbus.ModbusError("Simulator not ready for movement.")
        elif pump and register == 7 and value in (1, 2):
            d["speed"] = value
        elif pump and register == 4 and 0 <= value <= 250 and value != d["position"]:
            self.stroke = (d["position"], monotonic())
            d.update(target=value, motion=1, scenario="normal")
        elif not pump and register == 2 and 1 <= value <= 8:
            # The automatic workflow may select an outlet with a loaded, stopped pump.
            d.update(port=value, valve_target=value)
        else:
            raise modbus.ModbusError("Unsupported simulator command.")
        d["writes"] += 1
        self.save()

    def reply(self, port, request):
        with self.lock:
            if (not self.reading["connected"] or self.reading["power_loss"] or
                    len(request) != 8 or modbus.frame(request[:-2]) != request):
                raise modbus.ModbusError("Invalid or unavailable simulator frame.")
            self.update()
            address, fn = request[:2]
            register = int.from_bytes(request[2:4], "big")
            arg = int.from_bytes(request[4:6], "big")
            if fn == 3 and address in (127, 128):
                data = self._read(port == PUMP, register, arg)
                return modbus.frame(bytes((address, 3, len(data))) + data)
            if fn == 6 and address == 128:
                self._write(port == PUMP, register, arg)
                return request
            raise modbus.ModbusError("Unsupported simulator function or station.")

    def intervene(self, action, confirmed):
        with self.lock:
            d = self.reading
            if (confirmed is not True or self.stroke is not None or d["motion"] or d["alarm"] or
                    not d["identity_ok"] or not d["connected"] or d["port"] != d["valve_target"]):
                raise ValueError("Simulator recovery not confirmed or blocked.")
            if action == "cancel":
                if d["power_loss"] or d["scenario"] != "stale" or d["position"] == d["target"]:
                    raise ValueError("No cancellable simulated target.")
                d.update(target=d["position"], scenario="stopped")
            else:
                if self._pending() or d["position"] != d["target"]:
                    raise ValueError("Complete the outstanding review first.")
                if action == "home" and d["power_loss"]:
                    d.update(position=0, target=0, power_loss=False, scenario="normal")
                elif action == "empty" and not d["power_loss"] and d["position"] > 0:
                    d.update(position=0, target=0, scenario="normal")
                else:
                    raise ValueError("Simulation prerequisite not met.")
            self.save()
            return d.copy()


_bench = None


def _deny(*args, **kwargs):
    raise modbus.ModbusError("Preview hardware transport unavailable.")


def install(state=None):
    """Call before creating any ports or clients. Fail closed on invalid state."""
    global _bench
    modbus._serial_factory = hardware.enumerate_ports = _deny
    _bench = _Bench(state)
    modbus._serial_factory = _bench.open
    hardware.enumerate_ports = _bench.ports
    return sys.modules[__name__]


def offline_only():
    return (_bench is not None and modbus._serial_factory == _bench.open
            and hardware.enumerate_ports == _bench.ports)


def _current():
    if not offline_only():
        raise ValueError("Offline simulator has not been installed.")
    return _bench


def snapshot():
    return _current().snapshot()


def stop_mode(key):
    if key not in _MODES:
        raise ValueError("Unknown simulation stop mode.")
    rig = _current()
    with rig.lock:
        rig.stop_mode = key
        rig.save()


def scenario(key):
    rig = _current()
    with rig.lock:
        if rig.stroke is not None or rig._pending():
            raise ValueError("Cannot reset while a rehearsal requires review.")
        rig.reading = example(key)
        rig.save()
        return rig.reading.copy()


def simulate_home(*, confirmed=False):
    return _current().intervene("home", confirmed)


def simulate_empty(*, confirmed=False):
    return _current().intervene("empty", confirmed)


def simulate_cancel(*, confirmed=False):
    return _current().intervene("cancel", confirmed)
