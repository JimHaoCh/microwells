"""Read-only follow-up for an interrupted manual stroke. Never removes the latch."""
from contextlib import ExitStack
from dataclasses import dataclass
import json

import hardware
import manual034
import pump036
from desktop.errors import message
from run_record import RunRecord


@dataclass(frozen=True)
class Followup:
    detail: str
    trace: str
    position: int | None = None
    target: int | None = None
    port: int | None = None
    stopped: bool = False

    @property
    def mismatch(self):
        return self.stopped and self.position != self.target


def inspect(config, wiring, folder, cancel, lang, standalone=False, recovery=False):
    """Sample position twice on the *original* route, even if the old target remains.

    This does not return a pump036.Check, cannot enable strokes, and cannot
    acknowledge a pending action. Explicit confirmation still uses pump036.run.
    """
    report = pump036.Report(lang)
    tr = report.tr
    record = RunRecord(folder)
    marker = folder / pump036.PENDING
    report.log(tr("停止後唯讀核對", "Read-only check after stop"))
    try:
        record.acquire()
        if wiring != "isolated" or (standalone and recovery) or (folder / manual034.PENDING).exists():
            raise ValueError(tr("請核對原始接線與閥位。", "Verify original wiring and valve port."))
        if not standalone:
            manual034._validate(config, wiring, tr)
        cap = pump036._capacity(config, tr)
        saved = json.loads(marker.read_bytes())
        binding = pump036._bind(config, standalone)
        origin = pump036._origin(record, config, binding, recovery, tr)
        if saved["binding"] != binding or saved["standalone"] is not standalone or saved["run_id"] != origin:
            raise ValueError(tr("請接回原轉接器及設備。", "Reconnect the original adapters and devices."))

        def guard(write=False):
            if write:
                raise hardware.HardwareError(tr("禁止寫入。", "Writes are blocked."))
            manual034._wait(cancel, tr)
            if pump036._bind(config, standalone) != binding:
                raise hardware.HardwareError(hardware._PAIRING_CHANGED)

        with ExitStack() as stack:
            guard()
            pump = stack.enter_context(pump036._Bus(config["pump"], report, guard))
            valve = None if standalone else stack.enter_context(pump036._Bus(config["valve"], report, guard))

            def sample():
                pump_id = manual034._identity(pump, True, tr)
                valve_id, port = pump036._fixed_valve(valve, tr)
                identities = [list(pump_id), list(valve_id) if valve_id else None]
                if saved["identities"] != identities or port != saved["port"]:
                    raise ValueError(tr("原設備或流路不符。", "Device or route changed."))
                position, target = pump.read_registers(3, 2)
                motion = pump.read_registers(7, 2)[1]
                if not 0 <= position <= cap or not 0 <= target <= cap:
                    raise ValueError(tr("位置超出可用容量。", "Position outside usable capacity."))
                return position, target, motion, port

            first = sample()
            manual034._wait(cancel, tr, .08)
            second = sample()
            guard()
        if first != second or second[2] != 0 or json.loads(marker.read_bytes()) != saved:
            raise ValueError(tr("位置變化中或狀態不明。請立即確認現場。", "Position changing or unknown. Check the device now."))
        position, target, _, port = second
        if position != target:
            detail = tr(f"回報已停，柱塞 {position} µL，目標 {target} µL。位置不符，請檢查與復原。",
                        f"Stop reported at {position} µL, target {target} µL. Mismatch. Review recovery.")
        else:
            detail = tr(f"回報已停，柱塞與目標均為 {position} µL。請確認現場再重新核對。",
                        f"Stop reported. Position and target both {position} µL. Inspect the device, then recheck.")
        report.log(detail)
        return Followup(detail, report.text(lang), position, target, port, True)
    except Exception as exc:
        reason = message(lang, exc)
        report.log(reason)
        detail = tr("尚未確認停止。請立即檢查幫浦與接線，操作仍鎖定。", "Stop unconfirmed. Check pump and wiring now. Controls remain locked.")
        return Followup(detail, report.text(lang))
    finally:
        record.release()
