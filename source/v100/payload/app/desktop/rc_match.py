"""One supervised Set Pos attempt after a specific interrupted manual stroke.

The vendor trace shows a write of the current position. It does not establish
that the plunger remains stationary. Treat this as motion, never as a read or
as a generic way to clear a lock. Closing the interruption is a separate task.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import monotonic

import executor
import hardware
import manual034
import pump036
from desktop import VERSION, rc_recover as rc, rc_route
from modbus import write_request
from power_guard import PowerGuard
from run_record import encoded, write_new


def _paths(folder, reading):
    _, raw, generation = reading._evidence.markers
    key = sha256(raw + encoded(generation)).hexdigest()
    return tuple(Path(folder) / f"manual-match-{key}.{suffix}.json"
                 for suffix in ("intent", "result"))


def attempted(folder, reading):
    if type(reading) is not rc.Reading or not reading._evidence or not reading._evidence.markers[1]:
        return False
    return any(p.exists() or p.is_symlink() for p in _paths(folder, reading))


def _confirmed_profile(folder, reading):
    # Only the original P1 stroke and P8 proof matching the supplied trace.
    if (type(reading) is not rc.Reading or reading.x1 is not True
            or reading.original_port != 1 or (reading.position, reading.target) != (34, 100)
            or not rc_route.verified(folder, reading)):
        return False
    ev = reading._evidence
    c = ev.check
    saved = rc._pending(ev.markers[1], None, rc_route._english)
    return (c.pump == executor.X1_PUMP and c.valve == manual034.TYPE_ONE
            and ev.speed == 1 and (saved["start"], saved["target"], saved["rate"]) == (0, 100, 60)
            and all(c.binding[role]["address"] == 128 and c.binding[role]["baudrate"] == 9600
                    for role in ("pump", "valve")))


def eligible(folder, reading):
    """A UI hint only. The worker reopens both links under the workspace lock."""
    return _confirmed_profile(folder, reading) and not attempted(folder, reading)


def _now():
    return datetime.now(timezone.utc).isoformat()


def match_current(config, wiring, folder, runner, cancel, lang, reading, *, confirmed=False,
                  zero_known=False, primed=False, route_clear=False, allow_x1=False):
    report = pump036.Report(lang)
    tr = report.tr
    folder, config = Path(folder), deepcopy(config)
    if (wiring != "isolated" or config.get("valveModel") != hardware.VALVE_MODEL
            or not all(v is True for v in (confirmed, zero_known, primed, route_clear, allow_x1))
            or not eligible(folder, reading) or reading._evidence.runner is not runner):
        raise ValueError(tr("請核實原設備、停穩、零點、充液與 P8 無壓暢通。不可重送。",
                            "Verify both devices, stop, reference, priming and clear vented P8. No retry."))
    changed = tr("設備、位置或中斷紀錄已變動。請重新核對。",
                 "Devices, positions or records changed. Recheck.")
    power = PowerGuard()
    try:
        power.start()
        with rc._checked_reading(config, wiring, folder, runner, cancel, lang) as fresh:
            if fresh != reading or not eligible(folder, fresh):
                raise ValueError(changed)
            ev, c = fresh._evidence, fresh._evidence.check
            intent, result = _paths(folder, fresh)
            pos = fresh.position
            request = write_request(c.pump[0], 4, pos)
            data = encoded(dict(version=VERSION, event="manual_match_intent", timeUtc=_now(),
                                pendingSHA256=sha256(ev.markers[1]).hexdigest(), generation=ev.markers[2],
                                pump=c.pump, valve=c.valve, port=8, speed=ev.speed, motion=0,
                                positionUl=pos, oldTargetUl=fresh.target, newTargetUl=pos,
                                request=request.hex(), operatorConfirmed=True, zeroKnown=True,
                                primed=True, routeClear=True, x1=True))
            deadline = None
            acknowledged = False

            def unchanged():
                with runner.lock:
                    runner._require_inactive()
                    if runner.snapshot().get("recoveryRequired"):
                        raise ValueError(changed)
                if (not _confirmed_profile(folder, fresh) or pump036._bind(config, False) != c.binding
                        or rc_route._read(intent) != data or result.exists() or result.is_symlink()):
                    raise ValueError(changed)

            def guard(write=False):
                manual034._wait(cancel, tr)
                power.check()
                if write:
                    if report.sent:
                        raise ValueError(changed)
                    unchanged()
                    power.check()
                    manual034._wait(cancel, tr)
                if deadline is not None:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise ValueError(tr("未在期限內確認位置。", "Position confirmation timed out."))
                    return remaining

            def finish(verified):
                proof = encoded(dict(event="manual_match_result", timeUtc=_now(),
                                     intentSHA256=sha256(data).hexdigest(), acknowledged=acknowledged,
                                     verified=verified, stopAcknowledged=report.stop_acknowledged,
                                     positionUl=pos if verified else None,
                                     targetUl=pos if verified else None, samples=2 if verified else None))
                write_new(result, proof)
                if rc_route._read(result) != proof:
                    raise ValueError(changed)

            def sample(expected_target):
                if rc._sample(pump, valve, tr) != (c.pump, c.valve, 8, pos, expected_target, 1, 0):
                    raise ValueError(changed)

            try:
                with pump036._Bus(config["pump"], report, guard) as pump, \
                        pump036._Bus(config["valve"], report, guard) as valve:
                    sample(fresh.target)
                    manual034._wait(cancel, tr, .08)
                    sample(fresh.target)
                    guard()
                    # Exclusive creation and fsync precede the only permitted target frame.
                    write_new(intent, data)
                    pump.writes = [request]
                    deadline = monotonic() + manual034.TIMEOUT
                    pump.write_register(4, pos)
                    acknowledged = True
                    # Check motion immediately before reading identities and the valve.
                    if pump.read_registers(7, 2) != [1, 0] or pump.read_registers(3, 2) != [pos, pos]:
                        raise ValueError(changed)
                    sample(pos)
                    manual034._wait(cancel, tr, min(.08, guard()))
                    sample(pos)
                unchanged()
                guard()
                finish(True)
            except Exception as exc:
                if not report.sent:
                    raise
                # Both handles have closed. Keep the workspace locked for STOP.
                stopped = pump036._stop(config, c.binding, report)
                try:
                    finish(False)
                except (OSError, ValueError):
                    # The exclusive intent alone blocks another attempt across restarts.
                    stopped += tr(" 結果紀錄未確認。", " Result log unconfirmed.")
                raise ValueError(tr("位置設定可能已執行，保留鎖定，不會重送。 ",
                                    "Set Pos may have executed. Lock retained. No retry. ")
                                 + stopped + " " + str(exc)) from exc
            return tr(f"P8 兩次回讀目前與目標均為 {pos} µL，運動值 0。請核實實際停穩，原行程仍鎖定。",
                      f"P8 confirmed twice at {pos}/{pos} µL, motion 0. Check physical stop. Stroke still locked.")
    finally:
        power.close()
