"""One explicitly authorized P8 / Hard Return at entry or exit, on an idle station.

Use the common recovery latch so *all* device writers also fail closed on an
uncertain station operation. This module never takes over a run/manual recovery.
The two allowed frames are armed separately, each after fresh checks. A restart
can only inspect an earlier command and review its result. No command replay.
"""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import monotonic
from uuid import uuid4
import json

import executor
import manual034
import pump036
import service_guard
import tails077
from desktop import VERSION, rc_recover as rc, rc_route, recovery051 as home, waste052
from modbus import write_request
from power_guard import PowerGuard
from run_record import encoded, validate_run_id, write_new

_SCHEMA = "station-060"
_PHASES = ("prepare", "select", "home")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _digest(raw):
    return sha256(raw).hexdigest()


def _file(folder, key, suffix):
    validate_run_id(key)
    return folder / f"station060-{key}.{suffix}.json"


def blocked(folder):
    """True only for a station latch. Other/unreadable latches stay with legacy recovery."""
    try:
        folder = Path(folder)
        raw = rc_route._read(folder / service_guard.PENDING)
        return json.loads(raw).get("schema") == _SCHEMA
    except (ValueError, AttributeError, OSError, RecursionError, TypeError):
        return False


def _changed(tr):
    return ValueError(tr("設備、孔位或復位紀錄已變更，請重新檢查。",
                         "Device, port or reset record changed. Check again."))


def _station(r, tr):
    ev = r._evidence
    c = ev.check
    if (r.kind != "idle" or ev.offline or c.standalone or ev.markers != (None, None, None)
            or ev.route_token is not None or c.run_id is not None or c.pump[2] != 512
            or c.pump[4] or not c.valve or c.valve[4] or r.port not in range(9)
            or c.valve[2] != 8 and c.valve != manual034.TYPE_ONE
            or r.x1 and c.pump != executor.X1_PUMP):
        raise ValueError(tr("請先核對原設備及未結案的操作。", "Review the original devices and any open operation first."))


def _identity(r):
    c = r._evidence.check
    return dict(binding=c.binding, capacity=c.capacity, pump=list(c.pump), valve=list(c.valve))


def _receipt(folder, r, tr):
    """Bind a review to both original devices and the exact durable command phase."""
    ev = r._evidence
    if ev.service_token[0] is None:
        return None
    if not blocked(folder):
        raise ValueError(tr(service_guard.REVIEW_ZH, service_guard.REVIEW))
    raw = rc_route._read(folder / service_guard.PENDING)
    data = json.loads(raw)
    key, phase = data["id"], data["phase"]
    if (phase not in _PHASES or _digest(raw) != ev.service_token[0]
            or rc_route._read(_file(folder, key, phase)) != raw
            or any(data.get(k) != v for k, v in _identity(r).items())
            or data.get("destination") != 8 or data.get("confirmed") is not True
            or rc.service_token(folder) != ev.service_token
            or _digest(encoded(dict(station=key))) != ev.service_token[1]):
        raise _changed(tr)
    return data


def _view(r, phase="idle", *, mapped=True):
    return dict(port=r.port, valve_target=r.port, position=r.position, target=r.target,
                alarm=r.alarm, moving=bool(r.motion), speed=r._evidence.speed,
                blocked=phase != "idle", phase=phase, trace=r.trace, _reading=r,
                kind=r.kind, detail=r.detail, x1=r.x1,
                can_reset=bool(phase == "idle" and mapped and not r.motion and not r.alarm))


def inspect_station(project, wiring, folder, runner, cancel, lang):
    """Read two independent matching FC03 samples. Invalid/unstable devices raise."""
    folder = Path(folder)
    tr = pump036.Report(lang).tr
    with rc._checked_reading(project["hardware"], wiring, folder, runner, cancel, lang, service=True) as r:
        _station(r, tr)
        data = _receipt(folder, r, tr)
        return _view(r, data["phase"] if data else "idle",
                     mapped=waste052.mapped(project, project["hardware"]))


def _check(previous, r, tr):
    _station(r, tr)
    if (not isinstance(previous, dict) or previous.get("_reading") != r or r.motion or r.alarm
            or any(previous.get(k) != v for k, v in _view(r).items()
                   if k not in ("trace", "blocked", "phase", "detail", "can_reset"))):
        raise _changed(tr)


def _archive(folder, data, token, event, r, verify):
    """Persist electronics evidence separately from any operator confirmation."""
    key = data["id"]
    record = encoded(dict(event=event, at=_now(), phase=data["phase"], intentSHA256=token[0],
                          port=r.port, position=r.position, target=r.target, motion=r.motion,
                          matches=2, controllerVersion=VERSION))
    path = _file(folder, key, "result-" + str(uuid4()))
    write_new(path, record)
    verify()
    archive = _file(folder, key, "reviewed")
    if archive.exists() or archive.is_symlink() or rc_route._read(path) != record:
        raise OSError("Station receipt conflict.")
    (folder / service_guard.PENDING).rename(archive)
    return _view(replace(r, _evidence=replace(r._evidence, service_token=(None, token[1]))))


def review_station(project, wiring, folder, runner, cancel, lang, previous, *, confirmed=False):
    """Read-only closure after a physical check. Never continue a partially sent sequence."""
    tr = pump036.Report(lang).tr
    folder = Path(folder)
    config = deepcopy(project["hardware"])
    if confirmed is not True or not blocked(folder) or not waste052.mapped(project, config):
        raise _changed(tr)
    with rc._checked_reading(config, wiring, folder, runner, cancel, lang, service=True) as r:
        _check(previous, r, tr)
        data = _receipt(folder, r, tr)
        if not data or previous.get("phase") != data["phase"] or previous.get("blocked") is not True:
            raise _changed(tr)
        phase = data["phase"]
        if phase == "home":
            ok = r.port == 8 and r.position == r.target == 0
        else:
            ok = (r.port == (8 if phase == "select" else data["source"]) and
                  (r.position, r.target, r._evidence.speed) == (data["position"], data["target"], data["speed"]))
        if not ok:
            raise ValueError(tr("無法核對復位結果，保留鎖定。請確認實際停機及位置，勿重送。",
                                "Reset not verified. Lock retained. Check physical stop and position. Do not retry."))

        def verify():
            home._verify_scope(config, folder, runner, r, cancel, tr, r._evidence.service_token)
            if _receipt(folder, r, tr) != data:
                raise _changed(tr)

        return _archive(folder, data, r._evidence.service_token, "operator_review", r, verify)


def reset_station(project, wiring, folder, runner, cancel, lang, previous, progress=None, *, confirmed=False):
    """Only the UI's affirmative confirmation authorizes this single operation."""
    report = pump036.Report(lang)
    tr = report.tr
    folder = Path(folder)
    config = deepcopy(project["hardware"])
    if confirmed is not True:
        raise ValueError(tr("未確認強制復位。", "Hard Return was not confirmed."))
    if wiring != "isolated" or not waste052.mapped(project, config):
        raise ValueError(tr("請核對兩個獨立轉接器及 P8 廢液指派。", "Verify two separate adapters and P8 waste assignment."))
    if (not isinstance(previous, dict) or previous.get("blocked") is not False
            or previous.get("phase") != "idle" or previous.get("can_reset") is not True):
        raise _changed(tr)
    power = PowerGuard()
    tail, readback = None, False
    try:
        power.start()
        with rc._checked_reading(config, wiring, folder, runner, cancel, lang) as r:
            _check(previous, r, tr)
            tail = tails077.begin_action(folder, VERSION, "station_home", 8, r.position, home.HOME_WORD,
                                         None, None)
            result = _execute(config, folder, runner, cancel, r, progress, power, report)
            readback = True
            return result
    finally:
        try:
            power.close()
        finally:
            tails077.end_action(tail, report, readback)


def _execute(config, folder, runner, cancel, r, progress, power, report):
    ev = r._evidence
    c, tr = ev.check, report.tr
    stamp = ev.service_token
    deadline = None
    allowed = None
    key = str(uuid4())
    marker = folder / service_guard.PENDING
    home_stats = {}
    history = dict(schema=_SCHEMA, id=key, version=VERSION, created=_now(), source=r.port,
                   position=r.position, target=r.target, speed=ev.speed, destination=8,
                   confirmed=True, **_identity(r))
    data = None
    selection = None

    def verify():
        home._verify_scope(config, folder, runner, r, cancel, tr, stamp)
        if data and rc_route._read(_file(folder, key, data["phase"])) != encoded(data):
            raise _changed(tr)
        power.check()

    def stage(phase):
        nonlocal stamp, data
        verify()
        state = dict(**history, phase=phase, at=_now())
        raw = encoded(state)
        write_new(_file(folder, key, phase), raw)
        if phase == "prepare":
            epoch = encoded(dict(station=key))
            tmp = _file(folder, key, "epoch")
            write_new(tmp, epoch)
            verify()
            tmp.replace(folder / home.EPOCH)
            write_new(marker, raw)
            stamp = (_digest(raw), _digest(epoch))
        else:
            tmp = _file(folder, key, "next")
            write_new(tmp, raw)
            verify()
            tmp.replace(marker)
            stamp = (_digest(raw), stamp[1])
        data = state
        verify()

    def guard(write=False):
        nonlocal allowed
        manual034._wait(cancel, tr)
        power.check()
        if write:
            if not data or not allowed or data["phase"] != allowed:
                raise _changed(tr)
            allowed = None
            verify()
        if deadline is not None:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ValueError(tr("復位程序核對逾時。", "Reset verification timed out."))
            return remaining

    def update(zh, en):
        if progress:
            progress(tr(zh, en))

    def sample(port):
        expected = (c.pump, c.valve, port, r.position, r.target, ev.speed, 0)
        if rc._sample(pump, valve, tr) != expected:
            raise _changed(tr)
        return expected

    try:
        verify()
        with pump036._Bus(config["pump"], report, guard) as pump, \
                pump036._Bus(config["valve"], report, guard) as valve:
            sample(r.port)
            stage("prepare")
            if r.port != 8:
                update("正在切換至 P8 廢液孔。", "Selecting P8 waste.")
                stage("select")
                selection = encoded(data)
                expected = sample(r.port)
                allowed = "select"
                valve.writes = [write_request(valve.address, 2, 8)]
                valve.write_register(2, 8)
                deadline = monotonic() + manual034.TIMEOUT
                rc_route._poll(pump, valve, expected, cancel, guard, tr)
                deadline = None
            # The plunger must still be exactly where the operator saw it.
            sample(8)
            manual034._wait(cancel, tr, .08)
            sample(8)
            update("已核對 P8，即將強制復位。請勿中斷或關閉電源。", "P8 verified. Hard Return starting. Do not interrupt or power off.")
            stage("home")
            sample(8)
            allowed = "home"
            deadline = monotonic() + home.HOME_WINDOW
            pump.writes = [write_request(pump.address, 4, home.HOME_WORD)]
            pump.write_register(4, home.HOME_WORD)
            at_waste = replace(r, port=8, _evidence=replace(ev, check=replace(c, port=8)))
            # Reached only after the one authorized Hard Return echo passed
            # RTU verification. A raw excursion always leaves the home latch.
            home._home_check(pump, valve, at_waste, guard, cancel, tr, None,
                             acknowledged=True, stats=home_stats, verify=verify)
            final = rc._sample(pump, valve, tr)
            if not 0 <= final[3] <= c.capacity:
                info = home._record_excursion(home_stats, final[3], final[4])
                info["last"].update(speedRaw=final[5], motion=final[6])
                raise ValueError(tr("最終核對時位置超出範圍。",
                                    "The final position check was out of range."))
            if final[:5] != (c.pump, c.valve, 8, 0, 0) or final[6] != 0:
                raise _changed(tr)
            guard()
        verify()
        result = replace(at_waste, position=0, target=0, trace=report.text(report.lang),
                         detail=tr("P8 已到位，位置和目標皆回報零。", "P8 confirmed. Position and target read zero."),
                         can_drain=False, _evidence=replace(ev, check=replace(c, port=8, position=0), speed=final[5]))
        return _archive(folder, data, stamp, "verified_readback", result, verify)
    except Exception as exc:
        if "homeAnomaly" in home_stats:
            # Archive the monitoring evidence separately. Only review_station
            # may retire this pending intent after a fresh physical check.
            notice = home._home_notice(home_stats["homeAnomaly"], tr)
            reason = str(exc)[:768]
            evidence = dict(event="unconfirmed", phase="home", timeUtc=_now(), controllerVersion=VERSION,
                            intentSHA256=stamp[0], targetAcknowledged=True, errorClass=type(exc).__name__,
                            detail=reason, trace=[s[:256] for s in report.lines[-160:]], **home_stats)
            try:
                write_new(_file(folder, key, "home-monitor"), encoded(evidence))
            except (OSError, ValueError) as err:
                raise ValueError(notice + tr(" 異常紀錄寫入失敗。", " Could not save anomaly details.")
                                 + " " + reason) from err
            if isinstance(exc, home.HomeReviewRequired):
                raise
            raise ValueError(notice + " " + reason) from exc
        if data and not report.sent and rc.service_token(folder) == stamp:
            # Only the still-alive worker can attest it never crossed the TX gate.
            marker.rename(_file(folder, key, "unsent"))
        if (report.sent and not report.target_sent and data and data["phase"] == "home"
                and selection is not None and rc.service_token(folder) == stamp
                and rc_route._read(_file(folder, key, "select")) == selection):
            # The valve moved, but a late I/O or guard failure happened strictly
            # before the pump transport gate. Preserve the selection for review
            # instead of demanding zero from an unsent Hard Return.
            restored = _file(folder, key, "home-unsent")
            write_new(restored, selection)
            if rc.service_token(folder) == stamp:
                restored.replace(marker)
        if report.sent:
            raise ValueError(tr("復位結果未確認，設備可能仍在動作。請現場確認停穩後唯讀核對，勿重送。 ",
                                "Reset unconfirmed. Motion may continue. Verify physical stop, then review read-only. Do not retry. ")
                             + str(exc)) from exc
        raise
