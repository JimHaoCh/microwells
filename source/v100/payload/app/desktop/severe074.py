"""Operator-controlled review of an interrupted X1 dispense.

Outliers remain register words. Diversion to P8, optical home at a verified
outlet, and release are separate, individually confirmed operations.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic
from uuid import uuid4

import executor
import manual034
import pump036
from desktop import VERSION, position063, progress070, quick070, rc_recover as rc
from desktop import recovery051 as svc
from desktop import bypass075, waste052 as waste, p8zero076
from run_record import encoded, write_new


class IncidentError(ValueError):
    def __init__(self, message, report=""):
        self.report = report
        super().__init__(message)


@dataclass(frozen=True)
class Snapshot:
    position: int
    target: int
    port: int
    motion: int
    speed: int
    alarm: int
    action: str
    note: str = field(compare=False)
    report: str = field(compare=False)
    _reading: rc.Reading = field(repr=False)
    _proof: str = field(repr=False)
    _digest: str = field(default="", repr=False, compare=False)
    p8: bool = False
    routed: bool = False
    _mapping: str = field(default="", repr=False)
    _history: str = field(default="", repr=False)
    # Only an in-process, successfully monitored return is offered for direct
    # closure. Comparison with the independent release sample is still exact.
    home_receipt: str = field(default="", repr=False, compare=False)


def _check(condition, tr):
    if not condition:
        raise ValueError(tr("核對資料不一致或已變動。保留鎖定，請重新檢查。",
                            "Inconsistent or changed evidence. Lock retained. Check again."))


def _folder(folder):
    root = Path(folder)
    path = root / "RecoveryReports"
    if root.is_symlink() or root.is_junction() or path.is_symlink() or path.is_junction():
        raise ValueError("Invalid report folder. 復原報告資料夾無效。")
    path.mkdir(exist_ok=True)
    if path.resolve().parent != root.resolve() or not path.is_dir():
        raise ValueError("Invalid report folder. 復原報告資料夾無效。")
    return path


def _save(folder, data):
    path = _folder(folder) / (str(uuid4()) + ".json")
    raw = encoded(dict(format="microwell-recovery-report", version=1, appVersion=VERSION,
                       savedUtc=svc._now(), volumeConfirmed=False, resumed=False, **data))
    write_new(path, raw)
    if path.read_bytes() != raw:
        raise OSError("Report verification failed.")
    return str(path.absolute()), sha256(raw).hexdigest()


def _verify_report(folder, snap, tr):
    path = Path(snap.report)
    _check(path.parent == _folder(folder).absolute() and not path.is_symlink()
           and path.is_file() and path.stat().st_size <= 1024*1024
           and sha256(path.read_bytes()).hexdigest() == snap._digest, tr)


def _single(pump):
    # Separate reads allow correlation with the OEM utility. Do not infer
    # agreement by using a split value collected in a different session.
    return tuple(pump.read_registers(i, 1)[0] for i in (3, 4, 7, 8))


class _Probe:
    def __init__(self, lang):
        self.report = pump036.Report(lang)
        self.rows = []
        self.p8 = self.settle = False
        self.power = None

    def collect(self, pump, valve, cancel):
        tr = self.report.tr
        start = monotonic()
        first = None
        consecutive = 0
        for i in range(16):
            manual034._wait(cancel, tr, .10 if i else 0)
            if self.power:
                self.power.check()
            if i >= 3:
                _check(monotonic() - start <= 8, tr)
            sample = rc._sample(pump, valve, tr)
            pid, vid, port, pos, target, speed, motion = sample
            entry = dict(at=svc._now(), pump=list(pid), valve=list(vid), valvePort=port,
                         positionRaw=pos, targetRaw=target, speedRaw=speed, motion=motion)
            self.rows.append(entry)
            single = _single(pump)
            entry["singles"] = list(single)
            if self.p8 and port == 8 and pos == target == 0:
                entry["valveSingles"] = [valve.read_registers(reg,1)[0] for reg in (1,2)]
                _check(entry["valveSingles"] == [8,8],tr)
            pump.require_quiet()
            valve.require_quiet()
            _check((pos, target, speed, motion) == single, tr)
            if first is None:
                first = sample
            elif self.settle and sample != first and port == 8 and pos == target == 0:
                # While displaying a fresh P8 inspection only, accept one
                # raw -> zero transition and a falling motion flag. Never
                # count a moving sample or carry any consent across a change.
                _check(first[:3] == sample[:3] and first[4:6] == sample[4:6]
                       and (first[3:] == (26844,0,speed,0) and motion in (0,1)
                            or first[3:] == (0,0,speed,1) and motion == 0),tr)
                first, consecutive = sample, 0
            _check(sample == first and monotonic() - start <= 8, tr)
            if self.settle and port == 8 and pos == target == 0 and motion == 1:
                continue
            consecutive += 1
            if consecutive == 3:
                return first, sample
        raise manual034._expired(tr)


def _classify(config, folder, r, tr, project=None):
    ev = r._evidence
    c = ev.check
    runner = ev.runner
    state = runner.snapshot()
    routed = bool(ev.route_token)
    mapping = waste.mapped(project, config)
    def result(action, zh, en, proof="", p8=False):
        return Snapshot(r.position, r.target, r.port, r.motion, ev.speed, r.alarm,
                        action, tr(zh, en), "", r, proof, p8=p8, routed=routed,
                        _mapping=sha256(encoded(project["ports"])).hexdigest() if mapping else "")

    if r.alarm or r.motion or not 1 <= r.port <= 8:
        return result("hold","請確認機台停穩、警報及實際閥位。不要補液或重送。",
                      "Check stop, alarms and physical port. Do not repeat a dose.")
    if (r.kind != "run" or not c.run_id or not r.x1 or c.pump != executor.X1_PUMP
            or c.valve != manual034.TYPE_ONE or ev.offline or ev.p0_token
            or ev.markers[1] is not None or (not routed and not svc._port_ok(folder, r))):
        return result("hold", "請回到一般復原核對原始紀錄與接線。本頁不會切閥。",
                      "Use standard recovery to check records and wiring. No valve switching here.")
    if routed:
        stage = waste.stage(folder,r)
        if not mapping or r.port != 8 or stage not in ("home", "review","zero"):
            return result("hold","請核對 P8 廢液設定和切閥紀錄。勿重送或切回原孔。",
                          "Verify the P8 waste mapping and route evidence. Do not retry or switch back.")
        bypass075.route(folder, r)
    if r.position == r.target == 0:
        if ev.service_token[0]:
            if "resolve" in svc.options(config, "isolated", folder, r):
                d = svc._load(folder, r)
                if d["action"] == "home":
                    return result("resolve", "已回報零點。先確認實際停機及機械零點，再結束復位核對。",
                                  "Zero reported. Confirm physical stop and reference before closing the return.")
            return result("hold", "另有待核對的復原操作。請返回一般復原，勿重送。",
                          "Another service action is pending. Use standard recovery. Do not retry.")
        if routed and not r.can_unlock and stage in ("home","zero"):
            proof = _dispense_proof(r,tr,spontaneous=True)
            events = p8zero076.evidence(folder,r)[2]
            return replace(result("p8_zero","P8 已到位，三輪均為 0／0 且停穩。請核對機械零點，無須強制復位。",
                          "P8 confirmed. Three stopped 0/0 readings. Verify the mechanical reference. No homing needed.",proof),
                           _history=sha256(encoded(events)).hexdigest())
        if r.can_unlock and state.get("recoveryRequired") is True:
            return result("unlock", "目前位置與目標均為零。若已在外部處理，也請先核對實際停機及機械零點。",
                          "Position and target are zero. Verify physical stop and reference even after external service.")
    if ev.service_token[0]:
        return result("hold","先前的復原尚未核實。保留鎖定，勿再次復位。確認完全停止後再讀取。",
                      "Earlier service is unconfirmed. Do not retry. Read again only after physical stop.")
    if quick070.home_pending(state):
        return result("hold","P8 光電復位結果尚未核實，請勿重送。確認停穩後再核對。",
                      "P8 Hard Return unverified. Do not resend. Review after confirming physical stop.")
    if max(r.position, r.target) <= c.capacity:
        if routed:
            return result("hold","切閥後柱塞讀值改變，保留鎖定。請查核原始紀錄。",
                          "Pump reading changed after selection. Review the record. Lock retained.")
        return result("standard","位置已在量程內。回一般復原重新核對，依原有條件處理排液或舊目標。",
                      "In range. Return to standard recovery for guarded draining or target review.")
    if (r.position != 26844 or r.target != 0 or ev.speed not in (1, 2)
            or not quick070.related(state)):
        return result("hold","讀值或原始紀錄不符合光電復位條件。保留報告，勿重送。",
                      "Readings or original records do not qualify for optical return. Keep the report. Do not retry.")
    proof = _dispense_proof(r, tr)
    if routed:
        if stage == "review":
            return result("p8_review", "切閥回覆或到位紀錄不完整。已讀到 P8，只能唯讀補核，勿重送。",
                          "P8 reported without a complete receipt. Verify read-only. Do not resend.", proof)
        return result("home", "已核實 P8，柱塞仍回報 26844。請確認實際廢液流路後再復位。",
                      "P8 verified. Position still reads 26844. Confirm actual waste routing before homing.", proof)
    if bypass075.offered(project,config,folder,r):
        return result("home","三輪均回報 26844，無法換算液量。",
                      "Three readings of 26844. Volume unknown.", proof, True)
    return result("home", "三輪均回報 26844，無法換算液量。只能在目前孔位已獨立接廢液時進行光電復位。",
                  "Three readings of 26844. Volume unknown. Optical return requires this port to be isolated to waste.",
                  proof)


def _dispense_proof(r, tr, *, issued=None, spontaneous=False):
    ev = r._evidence
    c = ev.check
    current = ev.runner.snapshot()
    record, rid = ev.runner.record, c.run_id
    if spontaneous:
        _check(issued is None and quick070.related(current),tr)
        route = p8zero076.evidence(record.directory,r)[0]
    else:
        route = bypass075.route(record.directory, r, exact=True) if ev.route_token else None
    source = route["source"] if route else r.port
    view = progress070.inspect(record, rid)
    if issued is not None:
        # The only permitted audit delta here is the just-created, unsent
        # valve reservation for this same dispense under the control lock.
        _check(route is None and not ev.route_token, tr)
        bypass075._journal(r, issued, arrived=False)
    _check(progress070.valid_epoch(record, view) and view["pending"] is not None
           and (route is not None or issued is not None or quick070.pending_archive(record, rid)), tr)
    row = view["rows"][view["pending"]]
    s = view["summary"]
    _check(not quick070.home_pending(current) and not quick070.home_pending(s), tr)
    a = position063.anomaly(s)
    x = s.get("postStopReadback") or {}
    _check(view["identities"] == {"pump":list(c.pump), "valve":list(c.valve)}
           and view["original"]["hardware"].get("usbPairing") == c.binding
           and pump036._capacity(view["original"]["hardware"], tr) == c.capacity
           and s.get("state") == "fault" and current.get("runId") == rid
           and s.get("faultDevice") == "pump" and s.get("interruptedMotion") == "dispense"
           and s.get("stopAttempted") is True and s.get("stopAcknowledged") is True
           and x.get("reportedStopped") is True and x.get("samples") == 2
           and x.get("pumpMotion") == 0 and not x.get("error")
           and not any(s.get(k) or current.get(k) for k in
                       ("stopError", "stopWritePrevented", "storageError", "powerWarning",
                        "faultTransaction", "postStopWarning", "recoveryEventsDamaged"))
           and row["direction"] == "dispense" and row["requested"] == s.get("requestedTargetUl") == 0
           and row["rate"] == s.get("requestedRateUlMin") == ev.speed * 60
           and row["port"] == s.get("valvePort") == s.get("interruptedPort") == source
           and row["index"] == s.get("strokeIndex") and row["stepId"] == s.get("stepId")
           and a and a["raw"] == 26844 and a["targetRaw"] in (None, 0)
           and a["stepId"] == row["stepId"] and a["strokeIndex"] == row["index"]
           and a["port"] == source and position063.anomaly(current) == a
           # Restored fault summaries may omit the live rate and speed.
           # The sealed rate must always match the new hardware readback.
           and current.get("requestedRateUlMin", row["rate"]) == row["rate"]
           and current.get("pumpSpeedUlSec", ev.speed) == ev.speed
           and current.get("stopAttempted") is True and current.get("stopAcknowledged") is True
           and all(current.get(k) == s.get(k) for k in
                   ("state","faultDevice","stepId","strokeIndex","requestedTargetUl",
                    "interruptedPort","interruptedMotion","valvePort",
                    "stopRequestedAt","stopResultAt","postStopReadback")), tr)
    proof = sha256(encoded([view["proof"],view["epoch"],view["manual"]])).hexdigest()
    _check(route is None or route["dispenseSHA256"] == proof, tr)
    return proof


def _verify_home(folder, reading, digest, tr):
    intent = svc._load(folder, reading)
    path = svc._file(folder, intent["id"], "result")
    _check(intent.get("action") == "home" and digest and not path.is_symlink()
           and path.is_file() and path.stat().st_size <= 131072, tr)
    raw = path.read_bytes()
    _check(sha256(raw).hexdigest() == digest, tr)
    result = json.loads(raw)
    sample = result["lastSample"]
    _check(result["intentSHA256"] == reading._evidence.service_token[0]
           and result["event"] == "readback" and result["targetAcknowledged"] is True
           and result["samples"] == result["verifiedSamples"] == 2
           and not result.get("errorClass") and not result.get("homeAnomaly")
           and sample["positionUl"] == sample["targetUl"] == sample["motion"] == 0
           and sample["speedUlSec"] == reading._evidence.speed, tr)


def _after_home(args, before, receipt, project, tr):
    """Use the already checked pair of zero readings only to offer a review."""
    config, _, folder, runner, cancel, _ = args
    ev, sample = before._evidence, receipt.sample
    position, target = sample["positionUl"], sample["targetUl"]
    _check(position == target == sample["motion"] == 0 and sample["speedUlSec"] in (1,2)
           and ev.check.port == before.port and ev.check.run_id and ev.runner is runner, tr)
    # Both monitor samples have checked identities, alarms and the fixed valve.
    # Preserve the exact binding / run markers, replace the service episode.
    evidence = replace(ev, check=replace(ev.check, position=position), speed=sample["speedUlSec"],
                       service_token=receipt.stamp)
    reading = replace(before, position=position, target=target, motion=sample["motion"],
                      detail="", trace="", can_unlock=False, can_drain=False, _evidence=evidence)
    svc._verify_scope(config, folder, runner, reading, cancel, tr, receipt.stamp)
    _verify_home(folder, reading, receipt.digest, tr)
    offer = _classify(config, folder, reading, tr, project)
    _check(offer.action == "resolve", tr)
    return replace(offer, home_receipt=receipt.digest,
                   note=tr("光電復位後連續兩次回報 0／0 且停止。無須再次復位。",
                           "Two stopped 0/0 readings after Hard Return. No further return needed."))


def _operate(args, previous, action, progress, project, power=None, *, prepare_home=False, startup=None):
    config, wiring, folder, runner, cancel, lang = args
    probe = startup if startup is not None else _Probe(lang)
    probe.power = power
    report, tr = probe.report, probe.report.tr
    info = dict(startedUtc=svc._now(), action=action or "read_only",
                rounds=probe.rows, transactions=report.lines)
    output = None
    linked = action == "resolve" and bool(previous.home_receipt)
    try:
        _check(not rc._scope(folder, runner, tr), tr)
        _folder(folder)
        state = runner.snapshot()
        probe.p8 = (quick070.related(state) and state.get("valvePort") in range(1,8)
                    and not svc.pending(folder))
        probe.settle = probe.p8 and previous is None
        if previous is not None:
            _verify_report(folder, previous, tr)
            info["inspection"] = Path(previous.report).name
            info["inspectionSHA256"] = previous._digest
        with rc._checked_reading(*args, service=True, diagnostic=probe) as fresh:
            ev = fresh._evidence
            info.update(runId=ev.check.run_id, valvePort=fresh.port, positionRaw=fresh.position,
                        targetRaw=fresh.target, motion=fresh.motion, speedRaw=ev.speed)
            snap = _classify(config, folder, fresh, tr, project)
            info.update(nextAction="p8" if snap.p8 else snap.action, note=snap.note,
                        routed=snap.routed, routeSHA256=ev.route_token)
            if snap._proof:
                info["sourceEvidenceSHA256"] = snap._proof
            if previous is None:
                if (startup is not None and action is None and snap.action=="unlock"
                        and not snap.routed and len(probe.rows)==6):
                    return startup.release(args, project, fresh, info)
                output = snap
            else:
                _check(previous == snap and (action == snap.action or action == "p8" and snap.p8), tr)
                manual034._wait(cancel, tr)
                info.update(operatorConfirmed=True, stoppedOnSite=True, verifiedZero=action in ("unlock","resolve","p8_zero"),
                            isolatedToWaste=action in ("home", "resolve","p8_zero"))
                if action == "p8_zero":
                    info.update(powerContinuous=True,deviceWrites=0,spontaneousZero=True)
                if linked:
                    info.update(homeResultSHA256=previous.home_receipt, deviceWrites=0)
                # Establish a durable audit trail before any operator action.
                before, _ = _save(folder, dict(info, stage="preflight"))
                info["preflight"] = Path(before).name
                if action == "p8_zero":
                    def verify_zero():
                        _verify_report(folder,previous,tr)
                        _check(_dispense_proof(fresh,tr,spontaneous=True) == snap._proof, tr)
                    verify_zero()
                    power.check()
                    review_digest = p8zero076.arm(folder,fresh,cancel,tr,snap._history)
                    power.check()
                elif action in ("p8", "p8_review"):
                    def verify(issued=None):
                        _check(_dispense_proof(fresh,tr,issued=issued) == snap._proof and waste.mapped(project,config), tr)
                    output = bypass075.perform(config,folder,fresh,cancel,report,snap._proof,
                                               action=="p8_review",verify,_single)
                elif action == "home":
                    def optical_check(pump, valve):
                        _check(_single(pump) == (26844, 0, ev.speed, 0), tr)
                        pump.require_quiet()
                        valve.require_quiet()
                    _check(_dispense_proof(fresh, tr) == snap._proof, tr)
                    # Fixed outlet only. No speed write, target arithmetic,
                    # automatic STOP, valve select or attempt to clear a lock.
                    output = svc._move(config, folder, runner, cancel, fresh, "home",
                                       report, progress, optical_check=optical_check,
                                       return_home_readback=prepare_home)
                    if isinstance(output, svc.HomeReadback):
                        info.update(homeResultSHA256=output.digest, homeLastSample=output.sample,
                                    homeStoppedZeroSamples=2, nextAction="resolve")
                        output = _after_home(args, fresh, output, project, tr)
                        info["note"] = output.note
                elif linked:
                    # The operator has now affirmed the physical reference.
                    # These three independent, paired + single read rounds are
                    # under the same exclusive workspace lock as _review.
                    # Do not reopen both ports for another pre-archive sample.
                    _verify_report(folder, previous, tr)
                    _verify_home(folder, fresh, previous.home_receipt, tr)
                    _check(len(probe.rows) == 3 and fresh.kind == "run"
                           and "resolve" in svc.options(config, wiring, folder, fresh)
                           and (not ev.route_token or waste.mapped(project, config)), tr)
                    svc._review(config, folder, runner, cancel, fresh, tr, samples=3)
        # Existing code acquires a fresh lock and fully rechecks the initial
        # evidence, identities and operator-confirmed reference before release.
        if action == "p8_zero":
            output = p8zero076.release(args,fresh,project,review_digest,verify_zero,tr,power)
        elif linked:
            # The post-archive checks and Runner.recover remain mandatory.
            output = svc._finish(args, fresh, tr)
        elif action == "resolve":
            output = svc.perform(*args, fresh, action="resolve", confirmed=True,
                                 zero_known=True, primed=True, allow_x1=True, waste_port=fresh.port,project=project)
        elif action == "unlock":
            rc.unlock(*args, fresh, confirmed=True, zero_known=True, allow_x1=True)
            output = tr("已核對零點並解除機台鎖定。原實驗保留中斷紀錄，未補液或續跑。",
                        "Reference reviewed. Hardware released. Run remains incomplete. No repeat or resume.")
        if action in ("unlock", "resolve", "p8_zero"):
            _check(not runner.snapshot().get("recoveryRequired") and not svc.pending(folder)
                   and not runner.record.marker.exists(), tr)
        info.update(stage="result", result=output if isinstance(output,str) else snap.action,
                    homeTransmissionPossible=action=="home" and report.sent,
                    valveTransmissionPossible=action=="p8" and report.sent, release=action in ("unlock","resolve","p8_zero"))
        try:
            path, digest = _save(folder, info)
        except Exception:
            if action != "p8_zero":
                raise
            # The independent audit and actual release already succeeded.
            # A supplemental report failure is not another device fault.
            return output + tr(" 結果報告未能儲存，請保留原實驗的核對紀錄。",
                               " Extra report unavailable. Keep the original run audit.")
        if isinstance(output, Snapshot):
            return replace(output, report=path, _digest=digest)
        return output
    except Exception as exc:
        # Persistence errors must never cause a second command. The service
        # intent and the hardware run lock remain authoritative even if the
        # auxiliary report folder becomes unwritable.
        message = str(exc) or tr("核對失敗。", "Review failed.")
        if action == "home" and report.sent:
            message = tr("光電復位可能已送出。勿重送，請現場確認停穩。 ",
                         "Return may have been sent. Do not repeat. Check physical stop. ") + message
        path = ""
        try:
            if not rc._scope(folder,runner,tr):
                path, _ = _save(folder, dict(info,stage="error",error=message[:1600],
                                errorClass=type(exc).__name__, homeTransmissionPossible=action=="home" and report.sent,
                                valveTransmissionPossible=action=="p8" and report.sent))
        except Exception:
            message = tr("無法儲存報告，請重新核對狀態。 ", "Report unavailable. Recheck status. ") + message
        raise IncidentError(message, path) from exc


def inspect(config, wiring, folder, runner, cancel, lang, *, project=None):
    """An explicit new read-only visit. Each visit reopens both connections."""
    return _operate((deepcopy(config), wiring, Path(folder), runner, cancel, lang), None, None, None, deepcopy(project))


def act(config, wiring, folder, runner, cancel, lang, previous, *, action, confirmed=False,
        physical_stop=False, zero_verified=False, waste_isolated=False, understood=False, progress=None,
        project=None, pressure_clear=False, primed=False, waste_clear=False, power_continuous=False,
        prepare_home=False):
    """One narrow action with distinct, affirmative on-site attestations."""
    tr = pump036.Report(lang).tr
    _check(type(previous) is Snapshot and (action == previous.action or
           action == "p8" and previous.p8 and previous.action == "home" and not previous.routed)
           and previous._reading._evidence.runner is runner
           and confirmed is True and physical_stop is True
           and (not previous.routed or action != "home" or
                (pressure_clear is True and primed is True and waste_clear is True))
           and ((action in ("p8", "p8_review") and pressure_clear is True and primed is True and waste_clear is True)
                or (action == "home" and waste_isolated is True and understood is True)
                or (action == "p8_zero" and previous.routed is True and previous.port == 8
                    and zero_verified is True and waste_isolated is True and power_continuous is True)
                or (action == "resolve" and zero_verified is True and waste_isolated is True)
                or (action == "unlock" and zero_verified is True)), tr)
    args = (deepcopy(config),wiring,Path(folder),runner,cancel,lang)
    if action == "p8_zero":
        return p8zero076.supervised(
            lambda power: _operate(args,previous,action,progress,deepcopy(project),power),tr)
    return _operate(args,previous,action,progress,deepcopy(project),prepare_home=prepare_home is True)
