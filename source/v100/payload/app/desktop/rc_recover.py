"""Two read-only samples followed by an explicitly confirmed recovery action.

No Tk dependencies in the worker API. A reading is a comparison baseline, not
permission to move. The service and normal strokes are separately locked. Only Runner.recover
can close an automatic interruption. Neither path resumes the old workflow.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from uuid import uuid4
from copy import deepcopy
from dataclasses import dataclass, field, replace
import json
from pathlib import Path
import re

import executor
import hardware
import manual034
import pump036
import service_guard
from desktop import VERSION, position063
import sys
from run_record import RunRecord, encoded, write_new


@dataclass(frozen=True)
class _Evidence:
    runner: executor.Runner
    check: pump036.Check
    markers: tuple
    offline: bool
    speed: int
    service_token: tuple = ()
    locked_record: RunRecord | None = field(default=None, compare=False, repr=False)
    route_token: str | None = None
    p0_token: tuple | None = None


def service_token(folder):
    """Bind onscreen consent to the exact service episode, including after restart."""
    def digest(name):
        file = Path(folder) / name
        if file.is_symlink():
            raise ValueError("Invalid recovery file. 復原檔案異常，保留鎖定。")
        try:
            stat = file.stat()
        except FileNotFoundError:
            return None
        if not file.is_file() or stat.st_size > 65536:
            raise ValueError("Invalid recovery file. 復原檔案異常，保留鎖定。")
        return sha256(file.read_bytes()).hexdigest()
    return digest(service_guard.PENDING), digest("recovery051.epoch")


@dataclass(frozen=True)
class Reading:
    kind: str                 # run, manual, drain (interrupted recovery stroke), idle
    position: int
    target: int
    port: int | None
    motion: int
    alarm: int
    x1: bool
    detail: str = field(compare=False)
    trace: str = field(compare=False)
    can_drain: bool = False
    can_unlock: bool = False
    _evidence: _Evidence | None = field(default=None, repr=False)
    original_port: int | None = None
    can_close_reset: bool = False


def _scope(folder, runner, tr):
    # Only the source tests can install an in-memory rig.
    bench040 = sys.modules.get("desktop.bench040")
    offline = bool(bench040 and bench040.offline_only())
    name = "MicrowellFlowPreview040" if offline else "MicrowellFlow"
    if (folder.name != name or folder.is_symlink() or folder.resolve().name != name
            or getattr(folder, "is_junction", lambda: False)()
            or (not offline and (folder / "bench040-offline.json").exists())
            or runner.record is None or runner.record.directory != folder or
            (offline and bench040._current().path != folder / bench040._FILE)):
        raise ValueError(tr("工作區與設備模式不符，已阻擋操作。", "Workspace and device mode do not match."))
    return offline


def _markers(folder, tr):
    """Compare complete marker bytes. A malformed marker never implies idle."""
    if (folder / manual034.PENDING).exists() or (folder / manual034.PENDING).is_symlink():
        raise ValueError(tr("切閥結果未確認。請至「單獨測試」核對兩台設備。",
                            "Unconfirmed valve selection. Verify both devices in Manual."))
    def read(name):
        path = folder / name
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_size > 65536)):
            raise ValueError(tr("中斷紀錄無效，保留鎖定。", "Invalid interruption record. Lock retained."))
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None
    run = read("interrupted.run")
    # Two successive strokes may have exactly the same parameters. Never accept
    # the review of an earlier file just because the replacement has equal bytes.
    pending = folder / pump036.PENDING
    def generation():
        try:
            attr = pending.lstat()
        except FileNotFoundError:
            return None
        return (attr.st_dev, attr.st_ino, attr.st_ctime_ns, attr.st_mtime_ns, attr.st_size)
    first = generation()
    stroke = read(pump036.PENDING)
    if first != generation() or (first is None) != (stroke is None):
        raise ValueError(tr("手動紀錄已變動，請重新檢查。", "Manual record changed. Recheck."))
    return run, stroke, first


def _pending(raw, run_id, tr):
    if raw is None:
        return None
    try:
        def unique(items):
            result = dict(items)
            if len(result) != len(items):
                raise ValueError
            return result
        data = json.loads(raw, object_pairs_hook=unique)
        single, port = data["standalone"], data["port"]
        if (type(single) is not bool or (single and (run_id or port is not None)) or
                (not single and (type(port) is not int or not 1 <= port <= 8)) or
                data["run_id"] != run_id or not isinstance(data["binding"], dict) or
                data["rate"] not in (60, 120) or data["start"] == data["target"] or
                any(type(data[k]) is not int or not 0 <= data[k] <= 250 for k in ("start","target"))):
            raise ValueError
        return data
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise ValueError(tr("無法核對原手動行程，保留鎖定。", "Invalid manual stroke. Lock retained.")) from exc


def _sample(pump, valve, tr):
    # _identity compares separate and block reads and rejects device alarms.
    pid = manual034._identity(pump, True, tr)
    vid = port = None
    if valve is not None:
        vid = manual034._identity(valve, False, tr)
        if vid == manual034.TYPE_ONE and (pid != executor.X1_PUMP or pump.baudrate != 9600):
            raise ValueError(executor.IDENTITY_CHANGED)
        port, goal = valve.read_registers(1, 2)
        if port != goal or not 0 <= port <= 8:
            raise ValueError(tr("切換閥位置不穩定，請確認現場。", "Valve port unstable. Inspect the valve."))
    pos, target = pump.read_registers(3, 2)
    speed, motion = pump.read_registers(7, 2)
    return pid, vid, port, pos, target, speed, motion


def _shared_sample(driver, report):
    # Same single-port, station-addressed reads as the original Runner.
    # Each state() opens and closes the adapter before the next station.
    pos, target = driver.state("pump")
    port, goal = driver.state("valve")
    if port != goal or not 0 <= port <= 8:
        raise ValueError(report.tr("切換閥位置不穩定，請確認現場。", "Valve port unstable. Inspect the valve."))
    status = dict(pumpPositionUl=pos, pumpTargetUl=target)
    reading = position063.short_notice(status, report.tr) or f"{pos} → {target} µL"
    report.log(f"{reading}   P{port}   0x0008={driver.pump_motion}")
    return (driver._identity["pump"], driver._identity["valve"], port, pos, target,
            driver.pump_speed, driver.pump_motion)


def _advice(kind, pos, target, port, motion, tr):
    if motion != 0:
        return tr("尚未確認停止，請立即檢查幫浦。", "Stop unconfirmed. Inspect the pump now."), False, False
    if pos != target:
        return tr("位置與目標不同。保留中斷紀錄，勿續跑或補液。", 
                  "Position and target differ. Keep the record. No resume or compensation."), False, False
    if port == 0 and not (kind == "run" and pos == 0):
        return tr("閥在復位位置 P0，禁止退液。", "Valve at P0. Draining blocked."), False, False
    if kind in ("manual","drain"):
        return tr("位置一致。確認後可結束這次手動行程，保留現在位置。",
                  "Positions match. Close this manual stroke without moving."), False, True
    if pos:
        return tr("柱塞有餘量。退液前須將目前孔位與晶片、試劑隔離並改接廢液。",
                  "Nonzero position. Isolate the current line from chip and stock, then route to waste."), True, False
    if kind == "run":
        return tr("目前與目標均為零。確認後可解除自動流程鎖定。",
                  "Current and target are zero. Verify to release the run lock."), False, True
    return tr("目前與目標均為零，沒有待解除的鎖定。", "Zero confirmed. No pending lock."), False, False


def inspect(config, wiring, folder, runner, cancel, lang):
    """Compare two read-only samples. A stopped motor does not cancel its target."""
    with _checked_reading(config, wiring, folder, runner, cancel, lang, service=True) as reading:
        return reading


@contextmanager
def _checked_reading(config, wiring, folder, runner, cancel, lang, *, service=False, diagnostic=None):
    """Keep the workspace lock until a caller has finished comparing its evidence."""
    config, folder = deepcopy(config), Path(folder)
    report = pump036.Report(lang) if diagnostic is None else diagnostic.report
    tr = report.tr
    manual034._wait(cancel, tr)
    offline = _scope(folder, runner, tr)
    cap = pump036._capacity(config, tr)
    with runner.lock:
        runner._require_inactive()
        status = runner.snapshot()
    record = RunRecord(folder)
    record.acquire()
    try:
        if not service:
            service_guard.require_clear(folder, tr)
        episode = service_token(folder)
        markers = _markers(folder, tr)
        run_mark, stroke_mark = markers[:2]
        run_id = status.get("runId") if status.get("recoveryRequired") else None
        if ((run_mark is not None) != bool(status.get("recoveryRequired")) or
                (run_mark is not None and (not run_id or run_mark.strip() != run_id.encode("ascii")))):
            raise ValueError(tr("中斷紀錄已變動，請重新核對。", "Interruption changed. Check again."))
        saved = _pending(stroke_mark, run_id, tr)
        single = saved is not None and saved["standalone"]
        shared = wiring == "shared"
        if diagnostic is not None and (not service or offline or single or wiring != "isolated"):
            raise ValueError(tr("嚴重異常核對需要原本的兩個獨立 USB。",
                                "Incident review requires both original independent USB adapters."))
        if shared:
            executor.validate_connection(config, wiring)
            if (offline or not run_id or saved or config.get("valveModel") != hardware.VALVE_MODEL or
                    not re.fullmatch(r"COM[1-9][0-9]{0,3}", config["pump"]["port"].strip().upper()) or
                    record.read_connection(run_id) != executor.connection_details(config) or
                    record.read_identities(run_id) is not None):
                raise ValueError(tr("共用匯流排僅可使用原始連線唯讀核對非 X1 相容模式的自動中斷。",
                                    "Shared bus review requires the original non-Type-1 run and serial settings."))
        elif single:
            if wiring != "isolated" or not re.fullmatch(r"COM[1-9][0-9]{0,3}", config["pump"]["port"].strip().upper()):
                raise ValueError(tr("請核對原幫浦接線。", "Verify the original pump connection."))
        else:
            manual034._validate(config, wiring, tr)
            executor.validate_connection(config, wiring)
        binding = pump036._bind(config, single)
        if any((role["hardware_id"] in ("SIM-PUMP","SIM-VALVE")) != offline for role in binding.values()):
            raise ValueError(hardware._PAIRING_CHANGED)
        if (saved and saved["binding"] != binding) or (run_id and
                status.get("interruptedConnection") != executor.connection_details(config)):
            raise ValueError(hardware._PAIRING_CHANGED)
        if not shared and pump036._origin(record, config, binding, bool(run_id), tr) != run_id:
            raise ValueError(executor.IDENTITY_CHANGED)

        def guard(write=False):
            if write:
                raise ValueError(tr("僅允許讀取。", "Read-only check."))
            manual034._wait(cancel, tr)

        guard()
        if shared:
            driver = executor.SerialDriver(config)
            driver.monitor(driver._clock, guard)
            first = _shared_sample(driver, report)
            manual034._wait(cancel, tr, .08)
            second = _shared_sample(driver, report)
        else:
            with ExitStack() as stack:
                pump = stack.enter_context(pump036._Bus(config["pump"], report, guard))
                valve = None if single else stack.enter_context(pump036._Bus(config["valve"], report, guard))
                if diagnostic is None:
                    first = _sample(pump, valve, tr)
                    manual034._wait(cancel, tr, .08)
                    second = _sample(pump, valve, tr)
                else:
                    first, second = diagnostic.collect(pump, valve, cancel)
        guard()
        if (first != second or _scope(folder, runner, tr) != offline or
                binding != pump036._bind(config, single) or markers != _markers(folder, tr)):
            raise ValueError(tr("兩次回讀或紀錄不一致，請重新核對。", "Readings or records changed. Recheck."))
        pid, vid, port, pos, target, speed, motion = second
        # Ordinary readers never see an out-of-range position. A raw observation
        # carries NO ordinary motion or unlock permissions, even when repeated.
        raw_only = not (0 <= pos <= cap and 0 <= target <= cap)
        if raw_only and diagnostic is None:
            raise ValueError(tr("位置超出可用容量。", "Pump position outside usable capacity."))
        ids = [list(pid), list(vid) if vid else None]
        if saved and json.dumps(saved.get("identities")) != json.dumps(ids):
            raise ValueError(executor.IDENTITY_CHANGED)
        changed = saved is not None and saved["port"] != port
        confirmed_waste_selection = False
        if run_id:
            original = record.read_identities(run_id)
            if original is not None or vid == manual034.TYPE_ONE:
                if original != {"pump": ids[0], "valve": ids[1]}:
                    raise ValueError(executor.IDENTITY_CHANGED)
            old_port = status.get("valvePort")
            # If the P8 select echo was lost, both fresh readbacks must match
            # the intended waste port. Never infer arrival from a sent command.
            confirmed_waste_selection = (old_port not in (8,None) and port == 8
                     and status.get("interruptedMotion") == "select"
                     and status.get("interruptedPort") == 8
                     and status.get("phase") == "select" and not shared)
        kind = ("drain" if saved else "run") if run_id else ("manual" if saved else "idle")
        detail, drain_ok, unlock_ok = _advice(kind, pos, target, port, motion, tr)
        if confirmed_waste_selection and drain_ok:
            detail = tr("切往 P8 時中斷，兩次均回讀 P8。請現場核實 P8 確實通往廢液。",
                        "Interrupted while selecting P8. Both checks read P8. Verify the physical waste line.")
        if shared and drain_ok:
            detail = tr("共用匯流排僅可讀取。幫浦尚未歸零，禁止退液與解除鎖定。",
                        "Shared bus is read-only. Nonzero position blocks draining and release.")
            drain_ok = False
        close_ok = False
        if changed:
            # A changed route is never accepted as an ordinary stroke review.
            # P8 selection and archive require separate, per-stroke proof in rc_route.
            drain_ok = unlock_ok = False
            close_ok = (not offline and not single and wiring == "isolated"
                        and kind == "manual" and run_id is None and run_mark is None
                        and port == 0 and pos == target == motion == 0 and pid[4] == vid[4] == 0
                        and config.get("valveModel") == hardware.VALVE_MODEL
                        and max(saved["start"], saved["target"]) <= cap
                        and json.dumps(saved["binding"], sort_keys=True) == json.dumps(binding, sort_keys=True))
            was = saved["port"]
            where = tr("P0（復位位置）", "P0 (reset)") if port == 0 else f"P{port}"
            detail = tr(f"原行程在 P{was}，目前閥位是 {where}。",
                        f"Saved stroke at P{was}. Current valve at {where}.")
            if motion:
                detail += tr("幫浦尚未回報停止。", " Pump stop unconfirmed.")
            elif pos != target:
                detail += tr("停止後仍有舊目標，禁止續跑或退液。",
                             " Target still present. Do not resume or drain.")
            elif close_ok:
                detail += tr("兩次均回報 0 µL，請確認實際零點。",
                             " Both readings at zero. Check the physical reference.")
            else:
                detail += tr("保留中斷紀錄，禁止退液及解鎖。",
                             " Interruption retained. Drain and unlock blocked.")
        check = pump036.Check(pos, port, single, binding, pid, vid, run_id, cap)
        guard()
        if episode != service_token(folder):
            raise ValueError(tr("復原紀錄已變動，請重新檢查。", "Recovery file changed. Recheck."))
        if episode[0] is not None:
            drain_ok = unlock_ok = close_ok = False
            detail = tr("先前的復原動作仍待核對。請確認停機及實際位置，勿重送。",
                        "Verify physical stop and position after the previous recovery. Do not repeat the command.")
        result = Reading(kind, pos, target, port, motion, pid[4], vid == manual034.TYPE_ONE,
                      detail, report.text(lang), drain_ok, unlock_ok,
                      _Evidence(runner, check, markers, offline, speed, episode, record),
                      saved["port"] if changed else None, close_ok)
        from desktop import waste052 as waste
        route = waste.token(folder, result)
        if route:
            result = replace(result, _evidence=replace(result._evidence, route_token=route))
        current = waste.stage(folder, result) if route else ""
        if (run_id and pos and old_port != port and not confirmed_waste_selection and not changed
                and (shared or port != 8 or current not in ("home","empty","review"))):
            raise ValueError(tr("孔位與中斷紀錄不同，禁止退液。", "Port differs from the interrupted run. Drain blocked."))
        if route:
            # No legacy drain or ordinary closure through a changed route.
            ok = (kind=="run" and not shared and wiring=="isolated" and waste.completed(folder,result))
            if current == "blocked":
                detail = tr("無法核實 P8 切換紀錄或設備狀態。保留鎖定，勿重送。",
                            "P8 evidence or device state changed. Lock retained. Do not retry.")
            elif current == "review":
                detail = tr("P8 到位紀錄待補核。只可重新讀取，勿重送切閥。",
                            "Verify P8 using read-only review. Do not select again.")
            elif not episode[0]:
                detail = tr("閥已回報 P8。請核對實際廢液通路，原行程不會續跑。",
                            "Valve reports P8. Verify the actual waste line. No resume.")
            result = replace(result, detail=detail, can_drain=False, can_unlock=ok, can_close_reset=False)
        if kind == "run" and port == 0 and episode[0] is not None and route is None:
            from desktop import p0_review062
            result = replace(result, _evidence=replace(result._evidence, p0_token=p0_review062.bind(folder,result)))
        if raw_only:
            result = replace(result, can_drain=False, can_unlock=False, can_close_reset=False,
                             detail=tr("位置原始值超出量程。", "Raw position is out of range."))
        yield result
    finally:
        record.release()


def _archive_reset(folder, reading, guard, tr, *, p8=False, external=None):
    """An archive exists only when both files are present and their hashes agree.

    The review is an intent, never authority to move. A crash before rename
    leaves the original pending marker intact. No overwritten or deleted marker.
    """
    evidence = reading._evidence
    raw = evidence.markers[1]
    stem = ("manual-waste-" if p8 else "manual-reset-") + str(uuid4())
    dest = folder / (stem + ".pending.json")
    review = folder / (stem + ".review.json")
    details = dict(
        version=VERSION, event="manual_p8_review" if p8 else "manual_reset_review", outcome="interrupted",
        reviewedUtc=datetime.now(timezone.utc).isoformat(),
        pendingFile=dest.name, pendingSHA256=sha256(raw).hexdigest(),
        originalPort=reading.original_port if not p8 else json.loads(raw)["port"],
        readback=dict(positionUl=reading.position, targetUl=reading.target,
                      port=reading.port, valveTarget=reading.port,
                      motion=reading.motion, speedRegister=evidence.speed,
                      pumpIdentity=evidence.check.pump, valveIdentity=evidence.check.valve),
        samplesAfterConfirmation=2, confirmedByOperator=dict(
            stopped=True, reference=True, routeAndPort=True, x1=reading.x1),
        deviceWrites=0, resumed=False)
    if external is not None:
        details.update(event="manual_p8_external_review", externalReview=external)
        details["confirmedByOperator"].update(
            externalControlClosed=True, positionVerified=True, primed=True)
    info = encoded(details)
    guard()
    write_new(review, info)
    if review.read_bytes() != info or dest.exists() or dest.is_symlink():
        raise OSError(tr("封存檔核對失敗，保留鎖定。", "Archive check failed. Lock retained."))
    guard()
    (folder / pump036.PENDING).rename(dest)


def close_reset(config, wiring, folder, runner, cancel, lang, previous, *, confirmed=False,
                zero_known=False, port_confirmed=False, allow_x1=False):
    """Archive a manually interrupted stroke after a separately verified reset.

    No STOP, homing, valve selection, continuation or other hardware writes.
    Do not release a run, a drain, a standalone pump or a simulator record.
    """
    tr = pump036.Report(lang).tr
    config, folder = deepcopy(config), Path(folder)
    if (wiring != "isolated" or type(previous) is not Reading
            or previous.can_close_reset is not True or previous.kind != "manual"
            or not previous._evidence or previous._evidence.runner is not runner
            or previous._evidence.offline or previous.can_unlock or previous.can_drain
            or confirmed is not True or zero_known is not True or port_confirmed is not True
            or allow_x1 is not previous.x1):
        raise ValueError(tr("須先核對原設備、停機、實際零點與 P0，並確認結束中斷行程。",
                            "Confirm the original devices, physical stop, reference, P0 and closure."))
    # Reopen and sample twice under the same file lock as the archive.
    with _checked_reading(config, wiring, folder, runner, cancel, lang) as latest:
        if latest != previous or not latest.can_close_reset:
            raise ValueError(tr("設備或中斷狀態已變動，請重新檢查。",
                                "Device or interruption changed. Recheck."))
        evidence = latest._evidence
        def guard():
            runner._require_inactive()
            if (_scope(folder, runner, tr) or runner.snapshot().get("recoveryRequired")
                    or pump036._bind(config, False) != evidence.check.binding
                    or _markers(folder, tr) != evidence.markers):
                raise ValueError(tr("連線或中斷紀錄已變動，保留鎖定。",
                                    "Connection or interruption changed. Lock retained."))
            manual034._wait(cancel, tr)
        # Serial reads above run outside the runner mutex to keep the UI responsive.
        with runner.lock:
            _archive_reset(folder, latest, guard, tr)
            return runner.snapshot()


def _confirmed(config, wiring, folder, runner, cancel, lang, previous, confirmed, zero_known,
               allow_x1, *, draining, isolated=False):
    tr = pump036.Report(lang).tr
    service_guard.require_clear(folder, tr)
    if (type(previous) is not Reading or not previous._evidence or
            not (previous.can_drain if draining else previous.can_unlock) or
            confirmed is not True or zero_known is not True or allow_x1 is not previous.x1 or
            (draining and isolated is not True)):
        raise ValueError(tr("請核對設備與流路，確認已停機、機械零點有效及本次操作。",
                            "Verify the devices, stop, reference and routing before confirming this action."))
    # Never reuse just the displayed position. Compare two new samples, marker
    # bytes, USB pair, station identity, original route and storage context.
    latest = inspect(config, wiring, folder, runner, cancel, lang)
    if latest != previous:
        raise ValueError(tr("設備或中斷狀態已改變，請重新核對。", "Device or interruption changed. Recheck."))
    manual034._wait(cancel, tr)
    return latest._evidence


def drain(config, wiring, folder, runner, cancel, lang, previous, *, confirmed=False,
          isolated=False, zero_known=False, allow_x1=False, rate=60, progress=None):
    """One fixed-port stroke to zero. A drain cannot close the automatic latch."""
    if wiring != "isolated":
        raise ValueError(pump036.Report(lang).tr("退液須使用獨立接線。", "Draining requires separate adapters."))
    config = deepcopy(config)
    evidence = _confirmed(config, wiring, folder, runner, cancel, lang, previous,
                          confirmed, zero_known, allow_x1, draining=True, isolated=isolated)
    check = evidence.check
    return pump036.run(config, wiring, folder, cancel, lang, action="dispense",
                       volume=check.position, rate=rate, previous=check, confirmed=True,
                       progress=progress, recovery=check.recovery)


def unlock(config, wiring, folder, runner, cancel, lang, previous, *, confirmed=False,
           zero_known=False, allow_x1=False, quick_receipt=None):
    """A stroke review never consumes a second, automatic lock."""
    config, folder = deepcopy(config), Path(folder)
    tr = pump036.Report(lang).tr
    def require_receipt():
        # The shortcut can only add a veto. Revalidate the original proof
        # under the recovery lock after the last read and before release.
        if quick_receipt is not None:
            from desktop import quick070
            if (not quick_receipt or type(previous) is not Reading or previous.kind != "run"
                    or wiring != "isolated" or allow_x1 is not True
                    or not previous._evidence
                    or previous._evidence.speed != (runner.snapshot().get("postStopReview") or {}).get("speed")
                    or quick070.proof(runner.snapshot(),runner) != quick_receipt):
                raise ValueError(tr("中斷紀錄或復原歷程無法核對，請保留鎖定。",
                                    "Interruption or recovery history cannot be verified. Keep locked."))
    require_receipt()
    evidence = _confirmed(config, wiring, folder, runner, cancel, lang, previous,
                          confirmed, zero_known, allow_x1, draining=False)
    check = evidence.check
    if previous.kind in ("manual", "drain"):
        report = pump036.run(config, wiring, folder, cancel, lang, standalone=check.standalone,
                             action="verify", review=True, recovery=check.recovery,
                             previous=check, expected_pending=evidence.markers[1])
        if not report.passed or report.check != check:
            raise ValueError(report.summary)
        return runner.snapshot()

    def before_release(driver, port):
        from desktop import waste052 as waste
        manual034._wait(cancel, tr)
        if ((evidence.route_token or waste.token(folder, previous))
                and not waste.completed(folder,previous)):
            raise ValueError(executor.IDENTITY_CHANGED)
        if (port != check.port or _markers(folder, tr) != evidence.markers or
                _scope(folder, runner, tr) != evidence.offline or
                pump036._bind(config, False) != check.binding or
                runner.record.read_connection(check.run_id) != executor.connection_details(config) or
                getattr(driver, "_identity", None) != {"pump": check.pump, "valve": check.valve}):
            raise ValueError(executor.IDENTITY_CHANGED)
        require_receipt()
        manual034._wait(cancel, tr)

    with runner.lock:
        if not check.run_id or runner.status.get("runId") != check.run_id:
            raise ValueError(tr("自動流程已變更，請重新核對。", "Run changed. Check again."))
        return runner.recover(config, wiring, True, allow_x1=allow_x1, before_release=before_release,
                              **({"expected_speed":evidence.speed} if quick_receipt is not None else {}))

def close_waste(config, wiring, folder, runner, cancel, lang, previous, *, confirmed=False,
                zero_known=False, port_confirmed=False, allow_x1=False):
    """Archive only an evidenced P8 arrival plus a reconciled, stationary pump.

    Never change the pump target, infer a cancellation or remove a run latch.
    A remaining stroke is kept at its actual position for a separate drain.
    """
    from desktop import rc_route, waste052
    config, folder = deepcopy(config), Path(folder)
    tr = pump036.Report(lang).tr

    def valid(r):
        return (type(r) is Reading and r._evidence and r._evidence.runner is runner
                and r.kind == "manual" and r.port == 8 and r.position == r.target
                and r.motion == r.alarm == 0 and allow_x1 is r.x1
                and (waste052.completed(folder,r) if r._evidence.route_token else
                     rc_route.receipt_bound(folder, r) if r.position == 0
                     else rc_route.stationary_bound(folder, r)))

    if (wiring != "isolated" or confirmed is not True or zero_known is not True or
            port_confirmed is not True or config.get("valveModel") != hardware.VALVE_MODEL
            or not valid(previous)):
        raise ValueError(tr("請核對 P8 到位紀錄、實際停機、機械零點與位置。",
                            "Verify P8 arrival, stop, physical reference and position."))
    return _finish_p8(config, wiring, folder, runner, cancel, lang, previous, valid)


def _external_proof(folder, r):
    """Return evidence for a distinct external position, never a movement permit.

    Positions inside the interrupted stroke (including its target) might be
    drift or completion. A speed change or a missing P8 receipt is ambiguous.
    Neither a vendor log nor an echoed Set Pos command is a live reading.
    """
    from desktop import rc_route
    if (type(r) is not Reading or r.kind != "manual" or not r._evidence
            or r.x1 is not True or r.original_port not in range(1, 8) or r.port != 8
            or r.can_unlock or r.can_drain or r.can_close_reset or r.motion or r.alarm
            or type(r.position) is not int or type(r.target) is not int
            or r.position != r.target or not 0 < r.position <= r._evidence.check.capacity <= 250
            or r._evidence.check.pump != executor.X1_PUMP
            or r._evidence.check.valve != manual034.TYPE_ONE
            or type(r._evidence.speed) is not int or r._evidence.speed not in (1, 2)
            or not rc_route.receipt_bound(folder, r)):
        return None
    try:
        saved = _pending(r._evidence.markers[1], None, rc_route._english)
        lo, hi = sorted((saved["start"], saved["target"]))
        if lo <= r.position <= hi or saved["rate"] != 60 * r._evidence.speed:
            return None
        intent_path, receipt_path = rc_route._paths(folder, r)
        intent = rc_route._read(intent_path)
        receipt = rc_route._read(receipt_path)
        arrival = json.loads(intent)
        if (arrival["speed"] != r._evidence.speed
                or not rc_route.receipt_bound(folder, r)):
            return None
        return dict(p8IntentSHA256=sha256(intent).hexdigest(),
                    p8ReceiptSHA256=sha256(receipt).hexdigest(),
                    positionAtP8Ul=arrival["position"], targetAtP8Ul=arrival["target"],
                    originalStartUl=saved["start"], originalTargetUl=saved["target"])
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None


def can_external(folder, r):
    """UI eligibility only. Closure requires confirmation and fresh live evidence."""
    return _external_proof(folder, r) is not None


def close_external(config, wiring, folder, runner, cancel, lang, previous, *, confirmed=False,
                   zero_known=False, port_confirmed=False, allow_x1=False, primed=False):
    """Read-only review after a separately completed, operator-verified stroke."""
    config, folder = deepcopy(config), Path(folder)
    tr = pump036.Report(lang).tr
    proof = _external_proof(folder, previous)
    if (proof is None or previous._evidence.runner is not runner
            or wiring != "isolated" or config.get("valveModel") != hardware.VALVE_MODEL
            or confirmed is not True or zero_known is not True or port_confirmed is not True
            or allow_x1 is not True or primed is not True):
        raise ValueError(tr("請結束原廠程式並核對停機、充液、零點、實際位置及 P8 接管。",
                            "Close the vendor program. Verify stop, priming, reference, position and P8."))
    def valid(r):
        return r._evidence.runner is runner and _external_proof(folder, r) == proof

    return _finish_p8(config, wiring, folder, runner, cancel, lang, previous, valid, external=proof)


def _finish_p8(config, wiring, folder, runner, cancel, lang, previous, valid, *, external=None):
    """Lock the workspace from the fresh two-sample check through marker archival."""
    tr = pump036.Report(lang).tr
    with _checked_reading(config, wiring, folder, runner, cancel, lang) as latest:
        def guard():
            runner._require_inactive()
            if (latest != previous or runner.snapshot().get("recoveryRequired")
                    or not valid(latest)
                    or pump036._bind(config, False) != latest._evidence.check.binding):
                raise ValueError(tr("設備、位置或中斷紀錄已變動。請重新檢查。",
                                    "Devices, position or records changed. Recheck."))
            manual034._wait(cancel, tr)

        with runner.lock:
            guard()
            _archive_reset(folder, latest, guard, tr, p8=True, external=external)
            return runner.snapshot()
