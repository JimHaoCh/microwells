"""Single, operator-confirmed pump strokes on a fixed route.

HC manual D.3.3, D.4.1 and D.4.3: integer µL/s, absolute µL, STOP.
No valve commands, relative moves, resumption, homing or write retries.
"""
from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime
import json
from pathlib import Path
import re
from time import monotonic

import hardware
import service_guard
import tails077
import manual034
from modbus import RTUClient, ModbusError, write_request
from desktop import VERSION
from desktop.errors import message
from executor import X1_PUMP
from power_guard import PowerGuard
from run_record import RunRecord, encoded, write_new, invalidate_drafts

PENDING = manual034.PUMP_PENDING


@dataclass(frozen=True)
class Check:
    position: int
    port: int | None
    standalone: bool
    binding: dict
    pump: tuple
    valve: tuple | None
    run_id: str | None
    capacity: float

    @property
    def recovery(self):
        return self.run_id is not None


@dataclass
class Report:
    lang: str
    lines: list = field(default_factory=list)
    check: Check | None = None
    sent: bool = False
    target_sent: bool = False
    stop_acknowledged: bool | None = None
    passed: bool = False
    summary: str = ""

    def tr(self, zh, en):
        return zh if self.lang == "zh" else en

    def log(self, text):
        ts = datetime.now().astimezone().isoformat(timespec="milliseconds")
        self.lines.append(f"{ts}  {text}")

    def text(self, lang):
        return "\n".join(self.lines)


def _capacity(config, tr):
    usable = config.get("usableCapacityUl")
    if (config.get("pumpModel") != hardware.PUMP_MODEL or config.get("capacityUl") != 250
            or type(usable) not in (int, float) or not 0 < usable <= 250):
        raise ValueError(tr("請核對 250 µL 幫浦型號與可用容量。", "Verify the 250 µL pump model and usable capacity."))
    return usable


def target_for(config, check, action, volume, rate, lang):
    """Validate the same relative input in the UI and again against fresh readings."""
    tr = Report(lang).tr
    cap = _capacity(config, tr)
    if not isinstance(check, Check) or check.capacity != cap or not 0 <= check.position <= cap:
        raise ValueError(tr("請重新核對幫浦位置與容量。", "Verify pump position and capacity again."))
    if action not in ("aspirate", "dispense"):
        raise ValueError(tr("請選擇抽液或排液。", "Choose aspiration or dispensing."))
    if type(volume) is not int or not 1 <= volume <= 250:
        raise ValueError(tr("體積須為 1 至 250 µL 的整數。", "Use a whole volume from 1 to 250 µL."))
    if type(rate) not in (int, float) or rate not in (60, 120):
        raise ValueError(tr("流量限 60 或 120 µL/min。", "Rate must be 60 or 120 µL/min."))
    target = check.position + (volume if action == "aspirate" else -volume)
    if check.recovery and (action != "dispense" or target != 0):
        raise ValueError(tr("中斷核對期間只能將目前餘量全數排至廢液，目標為 0 µL。",
                            "During recovery, dispense the entire remaining stroke to waste, targeting 0 µL."))
    if target < 0:
        raise ValueError(tr(f"排液量超過目前的 {check.position} µL。", f"Dispense volume exceeds {check.position} µL."))
    if target > cap:
        raise ValueError(tr(f"抽液後位置會超過可用容量 {cap:g} µL。", f"Aspiration would exceed {cap:g} µL usable capacity."))
    return target


def _bind(config, standalone):
    if not standalone:
        return manual034._bindings(config)
    pump = config["pump"]
    adapter = hardware._adapter_on(hardware.enumerate_ports(), pump["port"])
    pair = {"pump": hardware._binding(adapter, pump)}
    if "usbPairing" in config and (not isinstance(config["usbPairing"], dict)
                                  or config["usbPairing"].get("pump") != pair["pump"]):
        raise hardware.HardwareError(hardware._PAIRING_CHANGED)
    return pair


def _origin(record, config, binding, recovery, tr):
    if not recovery:
        if record.marker.exists():
            raise ValueError(tr("有中斷的自動流程。請先核對中斷狀態。", "An interrupted run requires review."))
        return None
    try:
        run_id = record.marker.read_text(encoding="ascii").strip()
        original = record.read_connection(run_id)
        if original and original.get("usbPairing") == binding and all(
            original[k] == config[k] for k in ("pump", "valve")
        ):
            return run_id
    except (OSError, ValueError, KeyError):
        pass
    raise ValueError(tr("無法核實中斷時的兩個原始轉接器。請依原廠說明處理。",
                        "Cannot verify both original adapters. Follow the manufacturer's recovery instructions."))


class _Bus(RTUClient):
    """The write allowlist is consumed at the transport boundary, before TX."""
    def __init__(self, settings, report, guard):
        super().__init__(settings["port"], settings["address"], settings.get("baudrate", 9600))
        self.report, self.guard = report, guard
        self.writes = []

    def exchange(self, request, *, before_send=None):
        def check():
            if before_send:
                before_send()
            is_write = request[1] == 6
            if is_write and (not self.writes or self.writes[0] != request):
                raise ModbusError(self.report.tr("已阻擋非預期寫入。", "Unexpected write blocked."))
            remaining = self.guard(is_write)
            if remaining is not None:
                self.timeout = min(self.timeout, remaining)
            self.report.log(f"{self.port} TX  {request.hex(' ').upper()}")
            if is_write:
                self.writes.pop(0)
                self.report.sent = True
                self.report.target_sent = request[2:4] == b"\x00\x04"

        self.received = bytearray()
        self.incomplete = False
        original_timeout = self.timeout
        try:
            return super().exchange(request, before_send=check)
        finally:
            self.timeout = original_timeout
            suffix = self.report.tr("（未讀完）", " (incomplete)") if self.incomplete else ""
            self.report.log(f"{self.port} RX  {self.received.hex(' ').upper() or '—'}{suffix}")

    def _read_exact(self, size, deadline, **kw):
        try:
            data = super()._read_exact(size, deadline, **kw)
        except Exception:
            self.incomplete = True
            raise
        self.received.extend(data)
        return data


def _fixed_valve(valve, tr):
    if valve is None:
        return None, None
    identity = manual034._identity(valve, False, tr)
    current, target = valve.read_registers(1, 2)
    if current != target or not 1 <= current <= 8:
        raise ValueError(tr("閥須穩定在 P1–P8。手動抽排不會切閥。", "A stable P1–P8 is required. This test never selects a port."))
    return identity, current


def _sample(pump, valve, binding, run_id, cap, tr, *, expected_speed=None):
    pump_id = manual034._identity(pump, True, tr)
    valve_id, port = _fixed_valve(valve, tr)
    if valve_id == manual034.TYPE_ONE and (pump_id != X1_PUMP or pump.baudrate != 9600):
        raise ValueError(tr("X1 類型 1 須使用已核對的 250 µL 幫浦，兩台均為站號 128、9600 Bd 且設備識別相符。",
                            "Type 1 X1 requires the verified 250 µL pump, matching device identities and ID 128 at 9600 Bd on both adapters."))
    current, target = pump.read_registers(3, 2)
    speed, motion = pump.read_registers(7, 2)
    if motion != 0 or current != target or not 0 <= current <= cap:
        if not (0 <= current <= cap and 0 <= target <= cap):
            raise ValueError(tr(f"柱塞位置或目標超出可用量程（原始值 {current}／{target}，運動值 {motion}）。請核對停穩及零點，勿補液。",
                                f"Pump position or target outside usable range (raw {current}/{target}, motion {motion}). Check stop and zero. Do not compensate."))
        raise ValueError(tr(f"幫浦位置 {current} → {target} µL，運動值 {motion}。請確認已停止、位置穩定且在容量內。",
                            f"Pump {current} → {target} µL, motion {motion}. Verify stop, stable position and capacity."))
    if expected_speed is not None and speed != expected_speed:
        raise ValueError(tr("速度回讀不符，已阻擋位置寫入。", "Speed readback mismatch. Target write blocked."))
    return Check(current, port, valve is None, binding, pump_id, valve_id, run_id, cap)


def _monitor(pump, valve, snapshot, target, speed, guard, cancel, progress, tr):
    previous, count = snapshot.position, 0
    while count < 2:
        guard(True)
        if manual034._identity(pump, True, tr) != snapshot.pump:
            raise ValueError(tr("幫浦識別已變更。", "Pump identity changed."))
        if _fixed_valve(valve, tr) != (snapshot.valve, snapshot.port):
            raise ValueError(tr("閥位或閥識別已變更。", "Valve identity or port changed."))
        current, commanded = pump.read_registers(3, 2)
        actual_speed, motion = pump.read_registers(7, 2)
        if (commanded != target or actual_speed != speed
                or not min(previous, target) <= current <= max(previous, target)):
            raise ValueError(tr("幫浦目標、速度或方向不符。", "Unexpected pump target, speed or direction."))
        guard(False)
        if progress and current != previous:
            progress(current)
        previous = current
        count = count + 1 if current == target and motion == 0 else 0
        if count < 2:
            manual034._wait(cancel, tr, min(0.06, guard(False)))
    guard(True)
    return replace(snapshot, position=target)


def _stop(config, binding, report):
    """A failed valve connection must not preclude STOP on the original pump."""
    params = config["pump"]
    tr = report.tr
    report.stop_acknowledged = False
    try:
        result = hardware.stop_pump(params["port"], params["address"], params.get("baudrate", 9600),
                                    usb_pairing=binding)
        report.stop_acknowledged = result["command_acknowledged"] is True
    except Exception as error:
        report.log("STOP  " + message(report.lang, error))
    return (tr("STOP 已回覆，請核對實體停機。", "STOP acknowledged. Verify physical stop.")
            if report.stop_acknowledged else
            tr("STOP 未確認，請立即檢查實機。", "STOP unconfirmed. Check the pump immediately."))


def run(config, wiring, folder, cancel, lang, *, standalone=False, action="verify", volume=None,
        rate=None, previous=None, confirmed=False, review=False, progress=None, recovery=False,
        expected_pending=None, absolute_target=None):
    """Run in a worker thread. The UI must explicitly confirm the physical route.

    Standalone means a physically independent pump without a valve. In dual mode
    the verified port is held fixed. Recovery never releases the automatic latch.
    """
    report = Report(lang)
    tr = report.tr
    report.log(f"Microwell Flow {VERSION} | {hardware.PUMP_MODEL} | {action} | standalone={standalone}, recovery={recovery}")
    marker = Path(folder) / PENDING
    power = PowerGuard()
    deadline = None
    record = RunRecord(folder)
    armed = False
    audit_details = None
    tail = None
    moving = action != "verify"
    try:
        config = deepcopy(config)
        cap = _capacity(config, tr)
        if (wiring != "isolated" or type(standalone) is not bool or type(recovery) is not bool
                or (standalone and recovery)):
            raise ValueError(tr("請使用獨立接線。中斷復原須接回兩台設備。",
                                "Use isolated wiring. Recovery requires both devices."))
        if absolute_target is not None and (type(absolute_target) is not int or not moving or recovery):
            raise ValueError(tr("指定位置僅適用於正常手動行程。", "Set position is for normal manual strokes only."))
        if standalone:
            if not re.fullmatch(r"COM[1-9][0-9]{0,3}", config["pump"]["port"].strip().upper()):
                raise ValueError(tr("請選擇幫浦 COM 埠。", "Select the pump COM port."))
        else:
            manual034._validate(config, wiring, tr)
        if moving:
            if (confirmed is not True or review is not False or not isinstance(previous, Check)
                    or previous.standalone != standalone or previous.recovery != recovery):
                raise ValueError(tr("請先核對幫浦並確認本次操作及實體流路。",
                                    "Verify the pump and confirm this stroke and physical route."))
            target = target_for(config, previous, action, volume, rate, lang)
            if absolute_target is not None and target != absolute_target:
                raise ValueError(tr("指定位置與確認行程不符，請重新核對。", "Confirmed stroke does not match the requested position."))
            speed = int(rate // 60)
            report.log(f"{previous.position} → {target} µL | {rate:g} µL/min")
        manual034._wait(cancel, tr)
        record.acquire()
        service_guard.require_clear(record.directory, tr)
        if (record.directory / manual034.PENDING).exists():
            raise ValueError(tr("請先核對上次切閥結果。", "Review the pending selection first."))
        binding = _bind(config, standalone)
        run_id = _origin(record, config, binding, recovery, tr)
        pending = marker.exists()
        saved = None
        if pending:
            if moving or review is not True:
                raise ValueError(tr("請先核對上次手動抽排結果。", "Review the pending pump test first."))
            saved = json.loads(marker.read_bytes())
            if (saved["binding"] != binding or saved["standalone"] != standalone or saved["run_id"] != run_id):
                raise ValueError(tr("請接回原始轉接器並使用相同的核對模式。", "Reconnect the original adapters in the same mode."))
        if expected_pending is not None and (not pending or marker.read_bytes() != expected_pending):
            raise ValueError(tr("待確認紀錄已變動，請重新核對。", "Pending record changed. Check again."))
        if action == "dispense":
            tail = tails077.begin_action(folder, VERSION, "recovery_drain" if recovery else "manual_dispense",
                                          previous.port, previous.position, target, rate, run_id)
        if moving:
            power.start()

        def guard(recheck=False):
            if cancel.is_set():
                raise ModbusError(tr("已要求停止。", "Stop requested."))
            if recheck:
                service_guard.require_clear(record.directory, tr)
            if recheck and _bind(config, standalone) != binding:
                raise hardware.HardwareError(hardware._PAIRING_CHANGED)
            power.check()
            if cancel.is_set():
                raise ModbusError(tr("已要求停止。", "Stop requested."))
            if deadline is not None:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise ModbusError(tr("幫浦未在期限內確認到位。", "Pump position confirmation timed out."))
                return remaining
            return None

        with ExitStack() as sessions:
            pump = sessions.enter_context(_Bus(config["pump"], report, guard))
            valve = None if standalone else sessions.enter_context(_Bus(config["valve"], report, guard))
            first = _sample(pump, valve, binding, run_id, cap, tr)
            manual034._wait(cancel, tr, 0.06)
            fresh = _sample(pump, valve, binding, run_id, cap, tr)
            guard(True)
            if first != fresh or ((moving or expected_pending is not None) and previous != fresh):
                raise ValueError(tr("核對期間設備、流路或位置變更，請重新核對。",
                                    "Device, route or position changed. Verify again."))
            ids = [list(fresh.pump), list(fresh.valve) if fresh.valve else None]
            if run_id:
                origin_ids = record.read_identities(run_id)
                live_ids = dict(pump=ids[0], valve=ids[1])
                if (origin_ids != live_ids and
                        (origin_ids is not None or fresh.valve == manual034.TYPE_ONE)):
                    raise ValueError(tr("無法比對原流程的設備識別。已阻擋中斷退液，請依原廠說明處理。",
                                        "Cannot match original device identities. Recovery dispensing blocked. Follow the manufacturer's instructions."))
            if pending and (saved["identities"] != ids or saved["port"] != fresh.port):
                raise ValueError(tr("設備識別或閥位與上次操作不符。", "Device identities or valve port differ from the pending test."))
            if moving:
                target = target_for(config, fresh, action, volume, rate, lang)
                # Set Pos uses the speed already on the instrument when it matches.
                # The complete device/route sample below still verifies it before TX.
                set_speed = True
                if absolute_target is not None:
                    if target != absolute_target:
                        raise ValueError(tr("位置已變更，請重新核對。", "Position changed. Verify again."))
                    now_speed, now_motion = pump.read_registers(7, 2)
                    if now_motion:
                        raise ValueError(tr("幫浦回報運動中，已取消寫入。", "Motion reported. Write cancelled."))
                    set_speed = now_speed != speed
                invalidate_drafts(marker.parent)
                write_new(marker, encoded(dict(binding=binding, identities=ids, standalone=standalone, run_id=run_id,
                                               start=fresh.position, target=target, port=fresh.port, rate=rate)))
                armed = True
                if run_id:
                    audit_details = dict(operatorConfirmed=True, valvePort=fresh.port, fromUl=fresh.position,
                                         targetUl=target, flowUlMin=rate, appVersion=VERSION)
                    record.record_recovery(run_id, dict(kind="drain_intent", **audit_details,
                                                         time=datetime.now().astimezone().isoformat()))
                if set_speed:
                    pump.writes = [write_request(pump.address, 7, speed)]
                    pump.write_register(7, speed)
                if _sample(pump, valve, binding, run_id, cap, tr, expected_speed=speed) != fresh:
                    raise ValueError(tr("位置寫入前狀態改變，已中止。", "State changed before target write."))
                deadline = monotonic() + abs(target - fresh.position) / speed + 8
                pump.writes = [write_request(pump.address, 4, target)]
                pump.write_register(4, target)
                report.log(tr(f"已收到設定 {target} µL 的回覆，待確認到位。",
                              f"Target {target} µL acknowledged. Awaiting position confirmation."))
                fresh = _monitor(pump, valve, fresh, target, speed, guard, cancel, progress, tr)
        guard(True)
        if moving:
            power.close()
            if run_id:
                record.record_recovery(run_id, dict(kind="drain_position_confirmed", **audit_details,
                                                     time=datetime.now().astimezone().isoformat()))
        if pending or armed:
            service_guard.require_clear(record.directory, tr)
            if expected_pending is not None:
                if marker.read_bytes() != expected_pending:
                    raise ValueError(tr("待確認紀錄已變動，請重新核對。", "Pending record changed. Check again."))
                guard(True)
            marker.unlink()
        report.check = fresh
        route = tr("幫浦單接", "Standalone") if standalone else f"P{fresh.port} · X1 (Type {fresh.valve[2]})"
        report.summary = tr(f"{route}，目前與目標均為 {fresh.position} µL，運動值 0。",
                            f"{route}. Current and target both {fresh.position} µL. Motion 0.")
        if moving:
            report.summary += tr(" 位置回讀相符，實際液量仍須量測。", " Position confirmed. Verify liquid volume separately.")
        if recovery:
            report.summary += tr(" 自動流程仍鎖定，請至「檢查與復原」核對。", " Automatic run remains locked. Open Check & recovery.")
        report.passed = True
    except Exception as exc:
        extra = ""
        if report.sent:
            extra = _stop(config, binding, report)
            extra += tr(" 已保留待確認紀錄，不會重送。", " Pending review retained. No write retry.")
            if audit_details:
                try:
                    record.record_recovery(run_id, dict(kind="drain_interrupted", **audit_details,
                                                         time=datetime.now().astimezone().isoformat(),
                                                         targetSent=report.target_sent, error=str(exc),
                                                         stopAcknowledged=report.stop_acknowledged))
                except Exception as log_error:
                    report.log(message(lang, log_error))
        elif armed:
            try:
                marker.unlink()
            except OSError:
                extra = tr("請核對待確認紀錄。", "Review the pending record.")
        report.summary = (message(lang, exc) + " " + extra).strip()
    finally:
        try:
            power.close()
        except RuntimeError as exc:
            report.log(message(lang, exc))
        try:
            record.release()
        finally:
            tails077.end_action(tail, report, report.passed)
    report.log(report.summary)
    return report
