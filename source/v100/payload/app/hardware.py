"""Read-only commissioning plus an explicit, single pump STOP command.

Finite-volume workflow execution lives in executor.py. Read-only diagnostics
do not establish calibrated flow or physical completion on their own.
"""
from __future__ import annotations

from datetime import datetime, timezone

from modbus import ModbusError, NoResponse, RTUClient

HardwareError = ModbusError

PUMP_MODEL = "HC-ZS-2-250-A-P2-1-4-R"
VALVE_MODEL = "HC-JYF-X1-1.6-8-4-R"

_USB_FIELDS = ("serial_number", "vid", "pid", "location")
_PAIRING_FAILED = "USB pairing failed. Check the two adapters, device addresses and baud rates."
_PAIRING_CHANGED = "USB pairing changed. Pair the adapters again before starting."


def enumerate_ports() -> list[dict]:
    try:
        from serial.tools import list_ports
    except ImportError as exc:
        raise HardwareError("Serial communication requires pyserial. Install requirements-hardware.txt first.") from exc
    try:
        return [{"port": item.device, "description": item.description,
                 "hardware_id": item.hwid,
                 **{key: getattr(item, key, None) for key in _USB_FIELDS}}
                for item in list_ports.comports()]
    except Exception as exc:
        raise HardwareError(f"Could not enumerate serial ports: {exc}") from exc


def _validate_ports(ports: list[str]) -> None:
    if (not isinstance(ports, list) or len(ports) != 2
            or not all(isinstance(p, str) and p.strip() for p in ports)
            or ports[0].strip().casefold() == ports[1].strip().casefold()):
        raise ValueError("Select two different serial ports for the USB adapters.")


def _adapter_on(available: list[dict], port: str) -> dict:
    """Resolve one user-selected port only, never a free-form serial path."""
    matches = [p for p in available if p["port"].casefold() == port.strip().casefold()]
    if len(matches) != 1:
        raise HardwareError("A selected serial port is missing or duplicated. Refresh the port list.")
    return matches[0]


def _binding(adapter: dict, device: dict) -> dict:
    return {"port": adapter["port"], "address": device["address"],
            "baudrate": device.get("baudrate", 9600),
            **{key: adapter.get(key) for key in (*_USB_FIELDS, "hardware_id")}}


def _verify_adapter(available: list[dict], role: str, device: dict, pairing: dict) -> None:
    try:
        adapter = _adapter_on(available, device["port"])
        if (not isinstance(pairing, dict) or "address" not in device
                or pairing.get(role) != _binding(adapter, device)):
            raise HardwareError(_PAIRING_CHANGED)
    except HardwareError as exc:
        exc.device = role  # The other adapter can disappear during a write.
        raise


def verify_pairing(config: dict) -> None:
    """Compare both saved USB bindings with one fresh enumeration."""
    if "usbPairing" not in config:
        return  # Older projects and manual connections have no pairing record.
    pairing = config["usbPairing"]
    if not isinstance(pairing, dict) or not all(isinstance(config.get(k), dict) for k in ("pump", "valve")):
        raise HardwareError(_PAIRING_CHANGED)
    roles = ("pump", "valve")
    _validate_ports([config[role].get("port") for role in roles])
    available = enumerate_ports()
    for role in roles:
        _verify_adapter(available, role, config[role], pairing)


def pair_adapters(pump: dict, valve: dict, ports: list[str]) -> dict:
    """Match exactly one pump and one valve by read-only RTU identity on two ports.

    Both adapters can have the same VID/PID or lack a serial number. Never
    infer the device role from USB descriptors, port order or old COM names.
    """
    _validate_ports(ports)
    available = enumerate_ports()
    adapters = [_adapter_on(available, port) for port in ports]
    devices = {"pump": pump, "valve": valve}
    endpoints = {}
    for role, device in devices.items():
        if not isinstance(device, dict):
            raise ValueError("Check the pump and valve addresses and baud rates.")
        address, baudrate = device.get("address"), device.get("baudrate", 9600)
        # Validate both settings before opening either adapter.
        RTUClient(adapters[0]["port"], address, baudrate)
        endpoints.setdefault((address, baudrate), set()).add(role)

    pairing = {}
    for adapter in adapters:
        matches = []
        for (address, baudrate), roles in endpoints.items():
            with RTUClient(adapter["port"], address, baudrate) as client:
                try:
                    reported, _, kind, _, error = client.read_registers(0x001B, 5)
                except NoResponse:
                    # The other configured address may not exist on this bus.
                    continue
            if kind >> 8 == 2:
                role = "pump"
            elif kind == 8:
                role = "valve"
            elif kind == 1 and reported == address and not error:
                raise HardwareError("Type 1 cannot be paired as an 8-port valve. Use Manual tests with assigned ports.")
            else:
                role = None
            if reported != address or role not in roles or error:
                raise HardwareError("Unexpected device identity or device error. Check each device separately.")
            matches.append(role)
        if len(matches) != 1 or matches[0] in pairing:
            raise HardwareError(_PAIRING_FAILED)
        role = matches[0]
        pairing[role] = _binding(adapter, devices[role])
    # An unplug/replug during the two reads must not produce a stale binding.
    verify_pairing({**pairing, "usbPairing": pairing})
    return pairing


def read_snapshot(port: str, address: int, device: str, baudrate: int = 9600) -> dict:
    """Read only. Never change address/baud, home, select a port, or start motion."""
    if device not in ("pump", "valve"):
        raise ValueError("device must be pump or valve.")
    with RTUClient(port, address, baudrate) as client:
        identity = client.read_registers(0x001B, 5)
        if device == "pump":
            positions = client.read_registers(0x0003, 2)
            speed_state = client.read_registers(0x0007, 2)
            values = dict(zip(("current_position_raw", "target_position_raw"), positions))
            values.update(dict(zip(("speed_raw", "motion_state_raw"), speed_state)))
            pairs = [(0x0003, positions[0]), (0x0004, positions[1]),
                     (0x0007, speed_state[0]), (0x0008, speed_state[1])]
        else:
            positions = client.read_registers(0x0001, 2)
            values = dict(zip(("current_port_raw", "target_port_raw"), positions))
            pairs = [(0x0001, positions[0]), (0x0002, positions[1])]
    values.update(dict(zip(("reported_address", "baud_code_raw", "type_raw",
                            "version_raw", "error_raw"), identity)))
    pairs.extend(zip(range(0x001B, 0x0020), identity))
    warnings = ["A successful read does not verify the fluid path, physical stop state, or low-flow performance."]
    if identity[0] != address:
        warnings.append("The reported address differs from the requested address. Connect each device separately to verify it.")
    type_matches = (identity[2] >> 8 == 2) if device == "pump" else (identity[2] == 8)
    if not type_matches:
        warnings.append("The reported type does not match the documented 250 µL pump or eight-port valve. Check the firmware version.")
    if identity[4] != 0:
        warnings.append("The error register is nonzero. Keep the raw value for the manufacturer; no automatic reset is performed.")
    if device == "pump":
        warnings.append("Speed and motion state are shown as raw values. Fractional speed scaling and completion flags have not been verified.")
    else:
        warnings.append("Matching current and target ports alone does not confirm a physical stop.")
    return {"device": device, "port": port, "address": address, "baudrate": baudrate,
            "observed_at": datetime.now(timezone.utc).isoformat(), "values": values,
            "registers": {f"0x{register:04X}": value for register, value in pairs},
            "address_matches": identity[0] == address, "type_matches_expected": type_matches,
            "physical_state_confirmed": False, "hardware_execution_ready": False,
            "warnings": warnings}


def stop_pump(port: str, address: int, baudrate: int = 9600, *, usb_pairing: dict | None = None, isolate_missing_echo=False) -> dict:
    """Identify this 250 µL pump, then send FC06 0008=0000 once.

    This only addresses the pump. The valve manual supplies no independent stop
    command. A disconnected bus cannot guarantee delivery of this command.
    """
    with RTUClient(port, address, baudrate) as client:
        try:
            identity = client.read_registers(0x001B, 3)
        except ModbusError as err:
            # Only this precise phase proves the STOP write was not reached.
            # Do not infer this from an absent echo or a missing trace row.
            err.stop_identity_read_failed = True
            raise
        if identity[0] != address:
            raise HardwareError("The reported address does not match. STOP was not sent; check the pump serial port and address.")
        if identity[2] >> 8 != 2:
            raise HardwareError("The reported type does not match the 250 µL pump. STOP was not sent to avoid writing to a valve or another device model.")
        if usb_pairing is not None:
            # A disconnected valve must not prevent stopping the original pump.
            # Check after opening this handle and reading the RTU identity.
            device = {"port": port, "address": address, "baudrate": baudrate}
            _verify_adapter(enumerate_ports(), "pump", device, usb_pairing)
        try:
            client.write_register(0x0008, 0)
        except NoResponse as err:
            # Neither a generic error nor a partial FC06 can reach this path.
            # Keep attribution to this one request, never a previous stroke.
            if (isolate_missing_echo and type(err) is NoResponse
                    and err.command_may_have_executed is True
                    and client.tx_bytes==8 and client.rx_bytes==0):
                from modbus import write_request
                try:
                    spare=client.quarantine()
                except ModbusError as isolation_error:
                    isolation_error.command_may_have_executed=True
                    raise
                if not spare or spare==write_request(address,8,0):
                    err.silent_stop=dict(function=6,register=8,value=0,txBytes=8,
                                          rxBytes=0,errorClass="NoResponse")
                    err.late_echo=bool(spare)
            raise
    return {"device": "pump", "port": port, "address": address,
            "command": "STOP", "command_acknowledged": True,
            "physical_stop_confirmed": False,
            "message": "STOP acknowledged. Physical stop is unconfirmed; check the pump and fluid path.",
            "observed_at": datetime.now(timezone.utc).isoformat()}
