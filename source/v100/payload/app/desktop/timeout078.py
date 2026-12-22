"""Supervised read-only review of interrupted X1 endpoint queries.

A pair of zero-valued singleton replies may be ambiguous. They identify a
case for inspection only. No such word is credited to the new samples.
Only Runner.recover can release the original latch, after operator consent.
"""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from time import monotonic

import executor
import manual034
import pump036
from power_guard import PowerGuard
from run_record import encoded, validate_run_id
from zero064 import _word
from desktop import progress070, quick070, rc_recover as rc, recovery051 as svc
from desktop import severe074 as severe, verify064, waste052 as waste

_AMBIGUOUS = "Stopped state unconfirmed after an ambiguous single-register response."
_MATCH = ("state", "stepId", "phase", "strokeIndex", "faultDevice", "interruptedMotion",
          "requestedTargetUl", "interruptedPort", "valvePort", "pumpPositionUl",
          "pumpTargetUl", "pumpMotion", "stopRequestedAt", "stopResultAt",
          "faultTransaction", "postStopPosition", "stopAttempted", "stopAcknowledged",
          "stopError", "stopWritePrevented")


def _endpoint(s):
    return (isinstance(s, dict) and not quick070.home_pending(s)
            and s.get("state") == "fault" and s.get("recoveryRequired") is True
            and s.get("mode") == "hardware-position-derived" and s.get("faultDevice") == "pump"
            and s.get("interruptedMotion") == "dispense" and _word(s.get("requestedTargetUl"), 0, 0)
            and _word(s.get("pumpTargetUl"), 0, 0) and _word(s.get("pumpPositionUl"), 0, 3)
            and _word(s.get("pumpMotion"), 0, 1)
            and _word(s.get("strokeIndex"), 1, 10000) and isinstance(s.get("stepId"), str)
            and s["stepId"] and _word(s.get("interruptedPort"), 1, 8)
            and quick070._same_word(s.get("valvePort"), s["interruptedPort"])
            and s.get("stopAttempted") is True
            and not any(s.get(k) for k in ("storageError", "powerWarning", "postStopWarning",
                    "postStopReview", "positionAnomaly", "primeCount", "recoveryEventsDamaged",
                    "recoveryEvents", "level2Blocked")))


def candidate(s):
    """Legacy silent FC03 with an acknowledged STOP. Only this case may
    use the original three-round inspection.
    """
    if not (_endpoint(s) and s.get("stopAcknowledged") is True
            and not s.get("stopWritePrevented") and not s.get("stopError")):
        return False
    tx, r = s.get("faultTransaction"), s.get("postStopReadback")
    if not (type(tx) is dict and type(r) is dict and _word(tx.get("function"), 3, 3)
            and _word(tx.get("register")) and _word(tx.get("count"), 1, 2)
            and tx.get("errorClass") == "NoResponse" and tx.get("noReply") is True
            and "mayHaveExecuted" not in tx and _word(r.get("samples"), 2, 2)
            and _word(r.get("pumpMotion"), 0, 0) and "errorClass" not in r
            and quick070._ordered([s.get("stopRequestedAt"), s.get("stopResultAt"), r.get("time")])):
        return False
    if tx["count"] == 1:
        # Restored records omit the JSON null. Never reinterpret it as True.
        return (tx["register"] in (3, 4, 7, 8) and r.get("reportedStopped") is None
                and r.get("error") == _AMBIGUOUS and "postStopPosition" not in s)
    if tx["register"] not in (3, 7) or r.get("reportedStopped") is not True or "error" in r:
        return False
    block = verify064._record(s, "postStopPosition")
    return (block.get("state") == "observed" and block["last"]["raw"] == 0
            and block == s.get("postStopPosition") and not verify064.motion_risk(s))


def incident(s):
    """Route a near-zero communication incident to a new six-round check.

    A prevented STOP is strictly distinct from either a verified STOP or a
    write whose outcome is unknown. Never infer movement from a frame tail.
    This route cannot access startup release, the valve or optical home.
    """
    if not _endpoint(s) or verify064.motion_risk(s):
        return False
    tx = s.get("faultTransaction")
    if not (type(tx) is dict and _word(tx.get("function"), 3, 3)
            and _word(tx.get("register")) and _word(tx.get("count"), 1, 5)
            and "mayHaveExecuted" not in tx and tx.get("errorClass") in
                ("NoResponse", "ReadBudgetError", "ModbusError", "ProtocolError", "LineNotQuiet")
            and tx.get("noReply") is (tx["errorClass"] == "NoResponse")
            and (tx["register"], tx["count"]) in
                ((3, 2), (7, 2), (27, 5), (29, 1), (3, 1), (4, 1), (7, 1), (8, 1))
            and quick070._ordered([s.get("stopRequestedAt"), s.get("stopResultAt")])):
        return False
    if s.get("stopWritePrevented") is True:
        return (s.get("stopAcknowledged") is False and type(s.get("stopError")) is str
                and bool(s["stopError"].strip()) and "Modbus exception" not in s["stopError"]
                and "postStopReadback" not in s
                and "postStopPosition" not in s)
    # A missing STOP echo, a contradictory status or an outstanding ambiguous
    # single-register reply must stay in the original full recovery path.
    r = s.get("postStopReadback")
    if not (s.get("stopAcknowledged") is True and not s.get("stopError")
            and s.get("stopWritePrevented",False) is False and type(r) is dict
            and r.get("reportedStopped") is True and _word(r.get("pumpMotion"), 0, 0)
            and _word(r.get("samples"), 2, 2) and "error" not in r and "errorClass" not in r
            and quick070._ordered([s["stopResultAt"], r.get("time")])):
        return False
    if tx["errorClass"] == "NoResponse":
        # A paired timeout already has its own stricter position evidence.
        # Do not fall back here if the legacy validator rejected it.
        if (tx["register"], tx["count"]) != (27, 5):
            return False
        block = verify064._record(s, "postStopPosition")
        return (block.get("state") == "observed" and block["last"]["raw"] == 0
                and block == s.get("postStopPosition"))
    return "postStopPosition" not in s


def inspectable(s):
    return candidate(s) or incident(s)


def _require(ok, tr):
    if not ok:
        raise ValueError(tr("原始排液、接線或核對紀錄不符。請保留鎖定並開啟完整復原。",
                            "Dispense, wiring or review evidence differs. Stay locked and open full recovery."))


def _proof(args, project, history, tr):
    config, wiring, folder, runner, cancel, _ = args
    manual034._wait(cancel, tr)
    current = runner.snapshot()
    record, rid = runner.record, history["runId"]
    validate_run_id(rid)
    _require(not rc._scope(folder, runner, tr) and wiring == "isolated"
             and waste.mapped(project, config) and inspectable(history) and inspectable(current)
             and rid == current.get("runId") and quick070.pending_archive(record, rid)
             and rc._markers(folder, tr) == ((rid + "\n").encode(), None, None), tr)
    view = progress070.inspect(record, rid)
    _require(progress070.valid_epoch(record, view) and view["pending"] is not None
             and view["first"].get("x1Verified") is True
             and view["identities"] == {"pump": list(executor.X1_PUMP), "valve": list(manual034.TYPE_ONE)}
             and waste.mapped(view["original"], config), tr)
    hw = view["original"]["hardware"]
    conn = executor.connection_details(config)
    _require(hw.get("usbPairing") and hw.get("usbPairing") == pump036._bind(config, False)
             and record.read_connection(rid) == conn == executor.connection_details(hw)
             and conn == history["interruptedConnection"] == current["interruptedConnection"], tr)
    row = view["rows"][view["pending"]]
    saved = view["summary"]
    _require(inspectable(dict(saved, runId=rid, recoveryRequired=True, mode="hardware-position-derived"))
             and row["stepId"] == saved["stepId"] and row["index"] == saved["strokeIndex"]
             and row["phase"] == saved["phase"] and row["step"] == view["completed"] + 1
             and row["direction"] == "dispense" and row["requested"] == 0 and row["start"] > 0
             and row["port"] == saved["interruptedPort"] and _word(saved.get("pumpSpeedUlSec"), 1, 2)
             and row["rate"] == saved["requestedRateUlMin"] == saved["pumpSpeedUlSec"] * 60, tr)
    for s in (history, current):
        prior = s.get("postStopReadback")
        if isinstance(prior,dict):
            prior = {"reportedStopped": None} | prior
        _require(all(progress070._same(s.get(k), saved.get(k)) for k in _MATCH)
                 and progress070._same(prior, saved.get("postStopReadback"))
                 and s.get("requestedRateUlMin", row["rate"]) == row["rate"]
                 and s.get("pumpSpeedUlSec", saved["pumpSpeedUlSec"]) == saved["pumpSpeedUlSec"], tr)
    return sha256(encoded([view["proof"], view["epoch"], view["manual"]])).hexdigest(), saved["pumpSpeedUlSec"]


class _Probe:
    def __init__(self, lang, port, speed, power, *, issue=None):
        self.issue = issue
        self.report = pump036.Report(lang)
        self.rows = []
        self.port, self.speed, self.power = port, speed, power

    def collect(self, pump, valve, cancel):
        tr = self.report.tr
        # Reopened, dedicated ports. Never flush or credit stale data.
        for bus in (pump, valve):
            bus.reject_pending = bus.bound_query = True
            bus.timeout = min(bus.timeout, executor.MONITOR_INTERVAL)
        if self.issue:
            # Require a quiet connection before fresh checks. When the
            # interrupted request was itself a five-word identity query,
            # start with a different reply length. No credit for this fence.
            manual034._wait(cancel, tr, .05)
            pump.require_quiet()
            valve.require_quiet()
            self.power.check()
            if self.issue["count"] == 5:
                _require(pump.read_registers(29, 1) == [executor.X1_PUMP[2]], tr)
                pump.require_quiet()
        for i in range(6 if self.issue else 3):
            manual034._wait(cancel, tr, .10 if i else 0)
            self.power.check()
            end = monotonic() + executor.MONITOR_INTERVAL
            sample = rc._sample(pump, valve, tr)
            pid, vid, port, pos, target, speed, motion = sample
            self.rows.append(dict(at=svc._now(), pump=list(pid), valve=list(vid), valvePort=port,
                                  positionRaw=pos, targetRaw=target, speedRaw=speed, motion=motion))
            if self.issue:
                # rc._sample has checked the goal as well as the current port.
                self.rows[-1]["valveTarget"] = port
            pump.require_quiet()
            valve.require_quiet()
            self.power.check()
            if monotonic() >= end:
                raise ValueError(executor.READ_TIMEOUT)
            if sample != (executor.X1_PUMP, manual034.TYPE_ONE, self.port, 0, 0, self.speed, 0):
                raise ValueError(tr(f"未能確認兩機停穩、柱塞回零及原閥位 P{self.port}。請先檢查現場，勿重送。",
                                    f"Stop, zero or original P{self.port} not verified. Inspect on site. Do not resend."))
            if i == 0:
                first = sample
        return first, sample


def _rounds(snapshot, stage, info, tr):
    """Read the same verified report bytes, never a count supplied by the UI."""
    payload = progress070._read(Path(snapshot.report), 1024 * 1024)
    _require(sha256(payload).hexdigest() == snapshot._digest, tr)
    saved = progress070._parse(payload)
    _require(saved.get("stage") == stage and saved.get("release") is False
             and all(progress070._same(saved.get(k),info[k]) for k in (
                 "runId", "sourceEvidenceSHA256", "faultTransaction", "valvePort",
                 "stopWritePrevented", "stopAcknowledged", "stopError", "requiredRounds", "deviceWrites"))
             and type(saved.get("rounds")) is list and len(saved["rounds"]) == 6, tr)
    return saved["rounds"]


def review(args, project, history, previous=None, *, confirmed=False, physical_stop=False,
           zero_verified=False, power_continuous=False):
    """Opening a panel can only inspect. A click requires a second complete
    inspection plus the Runner's independent, two-sample release checks.
    """
    config, wiring, folder, runner, cancel, lang = args
    args = (deepcopy(config), wiring, Path(folder), runner, cancel, lang)
    config, folder = args[0], args[2]
    project, history = deepcopy(project), deepcopy(history)
    tr = pump036.Report(lang).tr
    release = previous is not None
    _require((not release and confirmed is False) or
             (type(previous) is severe.Snapshot and previous.action == "unlock" and previous._proof
              and previous._reading._evidence.runner is runner and confirmed is True and physical_stop is True
              and zero_verified is True and power_continuous is True), tr)
    power = PowerGuard()
    info = dict(startedUtc=svc._now(), action="timeout_unlock" if release else "timeout_read_only",
                deviceWrites=0, runId=history["runId"], release=False)
    released = False
    try:
        power.start()
        proof, speed = _proof(args, project, history, tr)
        port = history["interruptedPort"]
        extended = incident(history)
        blocked = history.get("stopWritePrevented") is True
        probe = _Probe(lang, port, speed, power,
                       issue=history["faultTransaction"] if extended else None)
        if extended:
            info.update(stopWritePrevented=blocked, stopAcknowledged=history["stopAcknowledged"],
                        stopError=history.get("stopError"), requiredRounds=6)
        info.update(rounds=probe.rows, transactions=probe.report.lines, sourceEvidenceSHA256=proof,
                    faultTransaction=history["faultTransaction"], valvePort=port)
        if release:
            severe._verify_report(folder, previous, tr)
            _require(previous._proof == proof and previous.port == port and previous.speed == speed, tr)
            info.update(inspection=Path(previous.report).name, inspectionSHA256=previous._digest)
            if blocked:
                inspection = _rounds(previous, "inspection", info, tr)
        power.check()
        with rc._checked_reading(*args, service=True, diagnostic=probe) as r:
            ev = r._evidence
            _require(len(probe.rows) == (6 if extended else 3) and not probe.report.sent
                     and r.can_unlock and r.x1 and r.kind == "run" and r.original_port is None
                     and not (ev.route_token or ev.offline or ev.p0_token or ev.service_token[0])
                     and ev.check.run_id == history["runId"] and r.port == port and ev.speed == speed
                     and r.position == r.target == r.motion == r.alarm == 0
                     and _proof(args, project, history, tr) == (proof, speed), tr)
            power.check()
            snap = severe.Snapshot(0, 0, port, 0, speed, 0, "unlock", "", "", r, proof,
                                   _mapping=sha256(encoded(project["ports"])).hexdigest())
            if not release:
                path, digest = severe._save(folder, dict(info, stage="inspection"))
                return replace(snap, report=path, _digest=digest)
            _require(previous == snap, tr)
            info.update(operatorConfirmed=True, stoppedOnSite=True, verifiedZero=True, powerContinuous=True)
            preflight, digest = severe._save(folder, dict(info, stage="preflight"))
            info["preflight"] = Path(preflight).name

        def verify():
            severe._verify_report(folder, previous, tr)
            severe._verify_report(folder, replace(snap, report=preflight, _digest=digest), tr)
            _require(_proof(args, project, history, tr) == (proof, speed)
                     and rc.service_token(folder) == ev.service_token and not waste.token(folder, r), tr)
            power.check()
            manual034._wait(cancel, tr)

        def veto(driver, actual):
            _require(actual == port and getattr(driver, "_identity", None) == {
                "pump": ev.check.pump, "valve": ev.check.valve}, tr)
            verify()

        options = {}
        if blocked:
            current = replace(snap, report=preflight, _digest=digest)
            repeated = _rounds(current, "preflight", info, tr)
            _require(progress070._same(repeated, probe.rows), tr)
            options.update(reviewed_no_stop=True, inspected_rounds=(inspection, repeated))
        with runner.lock:
            verify()
            runner.recover(config, wiring, True, allow_x1=True, strict_readback=True,
                           expected_speed=speed, before_release=veto, **options)
            released = True
        result = tr("唯讀核對完成，已解鎖。原實驗仍列中斷，未補液或續跑。",
                    "Read-only review passed. Unlocked. No repeat or resumption of the interrupted run.")
        try:
            severe._save(folder, dict(info, stage="result", release=True))
        except Exception:
            result += tr(" 結果報告未儲存，請保留實驗紀錄。", " Report unavailable. Keep the run archive.")
    except Exception as exc:
        path = ""
        if "transactions" in info:
            try:
                path, _ = severe._save(folder, dict(info, stage="error", error=str(exc)[:1600]))
            except Exception:
                pass
        raise severe.IncidentError(str(exc), path) from exc
    finally:
        try:
            power.close()
        except RuntimeError:
            if not released:
                raise
            result += tr(" 請檢查 Windows 睡眠設定。", " Check Windows sleep settings.")
    return result
