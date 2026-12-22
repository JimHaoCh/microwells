"""One operator-requested valve selection. No pump writes or automatic pairing."""
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
import json
import re
from time import monotonic

import hardware
import service_guard
from desktop import VERSION
from modbus import NoResponse, RTUClient
from run_record import RunRecord, encoded, write_new, invalidate_drafts

PENDING = "manual-valve.pending"
PUMP_PENDING = "manual-pump.pending"
TYPE_ONE = (128, 4, 1, 256, 0)
TIMEOUT = 8.0
FIRST_POLL = 0.30
POLL_INTERVAL = 0.06
RECHECK_DELAY = 0.25


def _expired(tr):
    return hardware.HardwareError(tr("8 秒內未完成到位核對。", "Target not confirmed within 8 seconds."))


@dataclass(frozen=True)
class Check:
    pump: tuple
    valve: tuple
    position: int
    binding: dict

    @property
    def compatibility(self):
        return self.valve == TYPE_ONE


@dataclass
class Report:
    lang: str
    lines: list = field(default_factory=list)
    check: Check | None = None
    sent: bool = False
    acknowledged: bool = False
    missed_reads: int = 0
    passed: bool = False
    summary: str = ""

    def log(self, line):
        now = (datetime.now().strftime("%H:%M:%S.%f")[:-3] if self.lines else
               datetime.now().astimezone().isoformat(timespec="milliseconds"))
        self.lines.append(f"{now}  {line}")

    def text(self, lang):
        return "\n".join(self.lines)

    def tr(self, zh, en):
        return zh if self.lang == "zh" else en


class TestBus(RTUClient):
    """Trace actual bytes using the existing controller's RTU codec and timeouts."""
    def __init__(self, settings, report, cancel, *, pump=False, folder=None):
        self.folder = folder
        super().__init__(settings["port"].strip(), settings["address"], settings.get("baudrate", 9600))
        self.report = report
        self.cancel = cancel
        self.pump = pump
        self.readback_deadline = None

    def exchange(self, request):
        if request[1] != 3:
            if self.pump or self.report.sent or request[1:5] != b"\x06\x00\x02\x00" or not 1 <= request[5] <= 8:
                raise ValueError("Blocked unexpected write.")
        def before_send():
            if request[1] == 6:
                service_guard.require_clear(self.folder, self.report.tr)
            if self.cancel.is_set():
                raise hardware.HardwareError(self.report.tr("通訊已取消。", "I/O cancelled."))
            # Handled after the RTU silent interval, including the final pump checks.
            if self.readback_deadline is not None:
                remaining = self.readback_deadline - monotonic()
                if remaining <= 0:
                    raise _expired(self.report.tr)
                self.timeout = min(self.timeout, remaining)
            self.report.log(f"{self.port} TX  {request.hex(' ').upper()}")
            if request[1] == 6:
                self.report.sent = True

        self.received = bytearray()
        self.incomplete = False
        try:
            return super().exchange(request, before_send=before_send)
        finally:
            suffix = self.report.tr("（未讀完）", " (incomplete)") if self.incomplete else ""
            self.report.log(f"{self.port} RX  {self.received.hex(' ').upper() or '—'}{suffix}")

    def _read_exact(self, size, deadline, **kw):
        try:
            data = super()._read_exact(size, deadline, **kw)
        except NoResponse:
            raise
        except Exception:
            self.incomplete = True
            raise
        self.received.extend(data)
        return data


def _validate(config, wiring, tr):
    if wiring != "isolated":
        raise ValueError(tr("手動切閥需兩個獨立轉接器。", "Manual selection requires two separate adapters."))
    if (config.get("pumpModel") != hardware.PUMP_MODEL or config.get("valveModel") != hardware.VALVE_MODEL):
        raise ValueError(tr("請確認 250 µL 幫浦與 X1 八通閥的型號。", "Verify the 250 µL pump and 8-port X1 models."))
    ports = [config[role]["port"].strip().upper() for role in ("pump", "valve")]
    if len(set(ports)) != 2 or not all(re.fullmatch(r"COM[1-9][0-9]{0,3}", s) for s in ports):
        raise ValueError(tr("請在設備設定指定兩個不同的 COM 埠。", "Set two distinct COM ports in Devices."))


def _bindings(config):
    found = hardware.enumerate_ports()
    pair = {}
    for role in ("pump", "valve"):
        device = config[role]
        adapter = hardware._adapter_on(found, device["port"])
        pair[role] = hardware._binding(adapter, device)
    if "usbPairing" in config and config["usbPairing"] != pair:
        raise hardware.HardwareError(hardware._PAIRING_CHANGED)
    return pair


@contextmanager
def _locked(folder, tr):
    record = RunRecord(folder)
    record.acquire()
    try:
        service_guard.require_clear(folder, tr)
        if record.marker.exists():
            raise ValueError(tr("請先在設備設定核對中斷紀錄。", "Review the interrupted run in Devices first."))
        yield
    finally:
        record.release()


def _identity(bus, pump, tr):
    address, baud, kind, version, alarm = identity = tuple(bus.read_registers(0x1B, 5))
    if address != bus.address or alarm:
        raise ValueError(tr(f"{bus.port} 回報站號 {address}，錯誤碼 0x{alarm:04X}，已中止。",
                            f"{bus.port} reported ID {address}, alarm 0x{alarm:04X}. Aborted."))
    if bus.read_registers(0x1D, 1) != [kind]:
        raise ValueError(tr("類型單讀與連讀不一致。", "Single and block type readings differ."))
    if pump:
        if kind >> 8 != 2:
            raise ValueError(tr("幫浦類型不符。", "Unexpected pump type."))
    elif kind != 8 and not (identity == TYPE_ONE and bus.baudrate == 9600):
        raise ValueError(tr(f"閥類型 {kind} 或版本 0x{version:04X} 不符合測試條件。",
                            f"Valve type {kind} or version 0x{version:04X} is outside the test profile."))
    return identity


def _pump_idle(bus, tr):
    positions = bus.read_registers(3, 2)
    motion = bus.read_registers(7, 2)[1]
    if positions != [0, 0] or motion != 0:
        raise ValueError(tr(f"幫浦目前／目標 {positions}，運動值 {motion}。請先確認已停止並歸零。",
                            f"Pump current/target {positions}, motion {motion}. Verify stop and zero first."))


def _sample(pump, valve, binding, tr):
    pump_id = _identity(pump, True, tr)
    valve_id = _identity(valve, False, tr)
    _pump_idle(pump, tr)
    current, goal = valve.read_registers(1, 2)
    if current != goal or not 0 <= current <= 8:
        raise ValueError(tr(f"閥位 P{current} → P{goal} 尚未穩定或超出範圍。",
                            f"Valve P{current} → P{goal} is unstable or out of range."))
    return Check(pump_id, valve_id, current, binding)


def _wait(cancel, tr, seconds=0):
    if cancel.wait(seconds):
        raise InterruptedError(tr("已取消後續通訊。", "Further communication cancelled."))


def _confirm_target(pump, valve, check, target, cancel, tr):
    """Only after a validated write echo. Never retry writes or malformed data."""
    deadline = monotonic() + TIMEOUT
    valve.readback_deadline = pump.readback_deadline = deadline
    report = valve.report
    report.acknowledged = True
    report.log(tr(f"P{target} 切換指令已收到相符回覆，等待閥位回報。",
                  f"Matching P{target} write echo received. Waiting for position."))
    consecutive = 0
    delay = FIRST_POLL
    while (remaining := deadline - monotonic()) > 0:
        _wait(cancel, tr, min(delay, remaining))
        if monotonic() >= deadline:
            break
        # Restart a whole sample on silence. A partial frame, CRC error,
        # exception, alarm or wrong ID is never treated as a busy valve.
        register = 0x1B
        try:
            if tuple(valve.read_registers(register, 5)) != check.valve:
                raise ValueError(tr("切換期間閥識別或警報改變。", "Valve identity or alarm changed during selection."))
            register = 1
            current, goal = valve.read_registers(register, 2)
        except NoResponse:
            consecutive = 0
            report.missed_reads += 1
            report.log(tr(f"閥 0x{register:04X} 未回應。期限內只重查狀態，不重送切換指令。",
                          f"No reply at 0x{register:04X}. Only status checks may repeat within the deadline."))
            delay = RECHECK_DELAY
            continue
        if not 0 <= current <= 8 or goal != target:
            raise ValueError(tr(f"非預期閥位 P{current} → P{goal}。", f"Unexpected ports P{current} → P{goal}."))
        delay = POLL_INTERVAL
        consecutive = consecutive + 1 if current == target else 0
        report.log(tr(f"目前 P{current}，目標 P{goal}，連續相符 {consecutive}/2。",
                      f"Current P{current}, target P{goal}, consecutive matches {consecutive}/2."))
        if consecutive >= 2:
            _pump_idle(pump, tr)
            _wait(cancel, tr)
            if monotonic() < deadline:
                return
    raise _expired(tr)


def run(config, wiring, folder, cancel, lang, *, target=None, previous=None,
        confirmed=False, allow_one=False, review=False):
    """Verify with two fresh samples, or issue at most one unicast FC06.

    The pending marker outlives a crash or an ambiguous reply. Only an explicit
    operator review plus fresh readings on the original adapters can clear it.
    """
    report = Report(lang)
    tr = report.tr
    marker = folder / PENDING
    report.log(f"Microwell Flow {VERSION} | {hardware.VALVE_MODEL} | " +
               ("FC03" if target is None else f"FC03 + single selection P{target}"))
    try:
        _validate(config, wiring, tr)
        if target is not None:
            if type(target) is not int or not 1 <= target <= 8 or confirmed is not True or not isinstance(previous, Check):
                raise ValueError(tr("請先唯讀核對兩台設備並確認單次切換。", "Verify both devices and confirm one selection."))
            if previous.compatibility and allow_one is not True:
                raise ValueError(tr("類型 1 需要單次相容測試確認。", "Type 1 requires one-time confirmation."))
            if target == previous.position:
                raise ValueError(tr("已在所選閥位，請選擇其他孔位。", "Already at the selected port. Choose a different port."))
        _wait(cancel, tr)
        with _locked(folder, tr):
            if (folder / PUMP_PENDING).exists():
                raise ValueError(tr("請先到幫浦單次測試核對上次行程。", "Review the pending pump stroke in Manual tests."))
            binding = _bindings(config)
            pending = marker.exists()
            if pending:
                if target is not None:
                    raise ValueError(tr("請先核對上次未確認的切換。", "Review the previous selection first."))
                if json.loads(marker.read_bytes())["binding"] != binding:
                    raise ValueError(tr("請接回上次測試的轉接器。", "Reconnect the original test adapters."))
            with TestBus(config["pump"], report, cancel, pump=True) as pump, TestBus(config["valve"], report, cancel, folder=folder) as valve:
                first = _sample(pump, valve, binding, tr)
                _wait(cancel, tr, 0.06)
                fresh = _sample(pump, valve, binding, tr)
                if fresh != first or _bindings(config) != binding:
                    raise ValueError(tr("兩次核對不一致，請重新檢查設備。", "Readings or adapters changed. Check both devices."))
                _wait(cancel, tr)
                service_guard.require_clear(folder, tr)
                if target is None:
                    if pending:
                        if review is not True:
                            raise ValueError(tr("請核對實體閥位後解除待確認狀態。", "Verify the physical port before clearing the pending selection."))
                        marker.unlink()
                    report.check = fresh
                    pos = tr("P0 復位位置", "P0 reset") if fresh.position == 0 else f"P{fresh.position}"
                    report.summary = tr(f"幫浦 0 → 0，運動值 0。閥 {pos}，類型 {fresh.valve[2]}。兩台錯誤碼均為 0。",
                                        f"Pump 0 → 0, motion 0. Valve {pos}, type {fresh.valve[2]}. Alarms 0.")
                else:
                    if previous != fresh:
                        raise ValueError(tr("連線、識別或閥位已變更，請重新核對。", "Connection, identity or position changed. Verify again."))
                    _pump_idle(pump, tr)
                    if tuple(valve.read_registers(0x1B, 5)) != fresh.valve or valve.read_registers(1, 2) != [fresh.position] * 2:
                        raise ValueError(tr("閥狀態已變更。", "Valve state changed."))
                    if _bindings(config) != binding:
                        raise ValueError(tr("USB 轉接器已變更。", "USB adapters changed."))
                    _wait(cancel, tr)
                    invalidate_drafts(marker.parent)
                    write_new(marker, encoded({"binding": binding, "from": fresh.position, "target": target}))
                    try:
                        valve.write_register(2, target)
                    finally:
                        if not report.sent:
                            marker.unlink()
                    _confirm_target(pump, valve, fresh, target, cancel, tr)
                    if _bindings(config) != binding:
                        raise ValueError(tr("USB 轉接器已變更。", "USB adapters changed."))
                    _wait(cancel, tr)
                    service_guard.require_clear(folder, tr)
                    marker.unlink()
                    report.summary = tr(f"P{target} 目前與目標連續兩次相符。請核對實體孔位與導通路徑。",
                                        f"Both readings matched P{target} twice. Check physical port and routing.")
                    if report.missed_reads:
                        report.summary += tr(f"\n曾有 {report.missed_reads} 次查詢未回應，已恢復。切換指令僅送出一次。",
                                             f"\nRecovered after {report.missed_reads} missed read(s). Only one write was sent.")
        report.passed = True
    except Exception as exc:
        from desktop.errors import message
        report.check = None
        report.summary = message(lang, exc)
        if report.acknowledged:
            report.summary += tr(f"\n已收到 P{target} 切換回覆，核對未完成。請確認實體位置，程式不會重送。",
                                 f"\nP{target} write acknowledged. Verification incomplete. Check the physical port. No write retry.")
        elif report.sent:
            report.summary += tr("  指令可能已執行。請確認實體位置，不會自動重送。",
                                 "  Selection may have occurred. Check physically. No retry.")
    report.log(report.summary)
    return report
