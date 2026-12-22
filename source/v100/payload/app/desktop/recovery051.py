"""Supervised HC 250 uL service on a fixed outlet. No resumption or valve writes.

Set position (manual D.4.1) replaces the target and can cause motion. Hard
Return (D.4.2) uses the optical reference. In that mode a software STOP is
not an emergency stop. Only a *new* operator review can retire an intent.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic
from uuid import uuid4

import executor
import hardware
import manual034
import pump036
import tails077
from desktop import VERSION, rc_recover as rc, rc_route, rc_match, waste052 as waste
from modbus import ModbusError, NoResponse, decode_response, read_request, write_request
from power_guard import PowerGuard
from run_record import encoded, write_new, validate_run_id
from service_guard import pending, PENDING

HOME_WORD = 0xffff
# Application observation limit, not a specification of the device's return time.
HOME_WINDOW = 270.0
EPOCH = "recovery051.epoch"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _hash(data):
    return sha256(data).hexdigest()


def _changed(tr):
    return ValueError(tr("復原條件或紀錄已變動。請確認實機狀態，重新檢查。",
                         "Recovery conditions or records changed. Verify the devices and recheck."))


def _context(r):
    ev = r._evidence
    c = ev.check
    run, stroke, gen = ev.markers
    return dict(kind=r.kind, runId=c.run_id, binding=c.binding, capacity=c.capacity,
                pumpId=list(c.pump), valveId=list(c.valve), port=r.port, originalPort=r.original_port,
                runHash=_hash(run) if run else None, strokeHash=_hash(stroke) if stroke else None,
                strokeSerial=list(gen) if gen else None)


def _file(folder, ident, suffix):
    validate_run_id(ident)
    return folder / ("recovery051-" + ident + "." + suffix + ".json")


def pending_home_port(folder):
    """Historical UI hint only. Never infer identity or authorization from this."""
    try:
        folder = Path(folder)
        raw = rc_route._read(folder / PENDING)
        d = json.loads(raw)
        port = d["port"]
        if (d["schema"] == 1 and d["action"] == "home"
                and type(port) is int and port in range(1, 9)
                and rc_route._read(_file(folder, d["id"], "intent")) == raw):
            return port
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    return None


class HomeReviewRequired(ValueError):
    """Two zero readbacks after a raw excursion still require a physical review."""


def _home_notice(info, tr):
    count = info["count"]
    first, last = info["first"]["positionRaw"], info["last"]["positionRaw"]
    if any(type(n) is not int or not 1 <= n <= 65535 for n in (count, first, last)):
        raise ValueError("Invalid anomaly record")
    values = str(first) if count == 1 else tr(f"首筆 {first}、末筆 {last}", f"first {first}, last {last}")
    note = tr(f"強制復位期間，位置原始值超出範圍 {count} 次（{values}）。不可換算為液量。",
              f"Hard Return raw position out of range on {count} reading(s) ({values}). Do not infer volume.")
    if info["outcome"] == "zero_readback" and info["zeroSamples"] == 2:
        note += tr("其後連續兩次回報零點及停止。", " Two subsequent readings reported zero and stopped.")
    else:
        note += tr("當時未核實零點及停止。", " Zero and stop were unverified at that time.")
    return note + tr("保留鎖定。請現場確認停穩、閥位及機械零點，再唯讀核對。勿重送。",
                     " Lock retained. Check physical stop, valve port and reference, then review read-only. Do not retry.")


def _legacy_home_anomaly(intent, result):
    """Display-only decoding of the last consecutive FC03 pairs from a legacy receipt."""
    trace = result["trace"]
    if not isinstance(trace, list) or len(trace) < 4:
        return None
    port, address = intent["binding"]["pump"]["port"], intent["pumpId"][0]
    values = []
    for register, tx, rx in ((3, trace[-4], trace[-3]), (7, trace[-2], trace[-1])):
        if not all(isinstance(line, str) and len(line) <= 256 for line in (tx, rx)):
            return None
        _, com, direction, request = tx.split(None, 3)
        _, source, reply, response = rx.split(None, 3)
        expected = read_request(address, register, 2)
        if ((com, source, direction, reply) != (port, port, "TX", "RX")
                or bytes.fromhex(request) != expected):
            return None
        values.extend(decode_response(expected, bytes.fromhex(response)))
    pos, target, speed, motion = values
    if pos <= intent["capacity"]:
        return None
    sample = dict(positionRaw=pos, targetRaw=target, speedRaw=speed, motion=motion)
    return dict(count=1, first=sample, last=sample, outcome="unverified", zeroSamples=0)


def pending_home_notice(folder, tr):
    """Historical hint only. A receipt never substitutes for a live check or authorizes motion."""
    try:
        folder = Path(folder)
        raw = rc_route._read(folder / PENDING)
        intent = json.loads(raw)
        key = intent["id"]
        validate_run_id(key)
        if intent["schema"] == 1 and intent.get("action") == "home":
            original = _file(folder, key, "intent")
            path = _file(folder, key, "result")
        elif intent["schema"] == "station-060" and intent.get("phase") == "home":
            original = folder / f"station060-{key}.home.json"
            path = folder / f"station060-{key}.home-monitor.json"
        else:
            return ""
        if (rc_route._read(original) != raw or path.is_symlink() or not path.is_file()
                or path.stat().st_size > 131072):
            return ""
        result = json.loads(path.read_bytes())
        if (result["intentSHA256"] != _hash(raw) or result.get("event") != "unconfirmed"
                or result.get("targetAcknowledged") is not True):
            return ""
        info = result.get("homeAnomaly")
        if info is None and intent["schema"] == 1:
            info = _legacy_home_anomaly(intent, result)
        return _home_notice(info, tr) if info else ""
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError, ModbusError):
        return ""


def _load(folder, r):
    """No permission inferred from an absent, changed or unreadable receipt."""
    raw = (folder/PENDING).read_bytes()
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError
    key = data["id"]
    path = _file(folder, key, "intent")
    epoch = dict(id=key,digest=_hash(raw))
    if "predecessor" in data:
        epoch = data["predecessor"]
        parent = _file(folder,epoch["id"],"intent")
        if (data["action"]!="home" or parent.is_symlink() or parent.stat().st_size>65536
                or _hash(parent.read_bytes())!=epoch["digest"]):
            raise ValueError
    if (path.is_symlink() or path.stat().st_size != len(raw) or path.read_bytes()!=raw
            or _hash(raw) != r._evidence.service_token[0]
            or _hash(encoded(epoch)) != r._evidence.service_token[1]
            or any(data[k] != v for k,v in _context(r).items())
            or data.get("p8Route") != r._evidence.route_token
            or data["action"] not in ("align","empty","home")
            or data["wastePort"] != r.port or data["operatorConfirmed"] is not True
            or data["primed"] is not True or data["x1"] is not r.x1):
        raise ValueError
    return data


def _expected(d):
    return d["startUl"] if d["action"]=="align" else 0


def _can_escalate(folder,r,d):
    """A stopped normal attempt can be followed only by a separately approved home.

    Never repeat a motion, accept a changed position after successful readback,
    or attempt another home after an uncertain Hard Return.
    """
    if d["action"] not in ("align","empty") or "predecessor" in d:
        return False
    report=_file(folder,d["id"],"result")
    if report.is_symlink() or not report.is_file() or report.stat().st_size>131072:
        return False
    proof=json.loads(report.read_bytes())
    if (proof.get("event")!="unconfirmed" or proof.get("stopReply") is not True or
            proof.get("intentSHA256")!=r._evidence.service_token[0] or
            (r._evidence.route_token and proof.get("targetAcknowledged") is not True)):
        return False
    if d["action"]=="empty":
        return (0<r.position<=d["startUl"] and r.target in (0,d["startUl"])
                and r._evidence.speed in (d["speed"],1))
    return (r.position==d["startUl"] and r.target==d["previousTargetUl"]
            and r._evidence.speed==d["speed"])


def _port_ok(folder,r):
    route = waste.stage(folder,r)
    if route:
        return route in ("empty","home") and r.port==8
    if r.original_port is not None:
        # An original manual P0 -> P8 selection must have its own durable proof.
        return r.port == 8 and rc_route.receipt_bound(folder,r)
    if r.kind in ("run","drain"):
        state = r._evidence.runner.snapshot()
        return (state.get("valvePort")==r.port or
                (r.port==8 and state.get("interruptedMotion")=="select" and
                 state.get("interruptedPort")==8 and state.get("phase")=="select"))
    return True


def _alignable(r):
    """Compare the interrupted target when a previous version recorded one."""
    ev=r._evidence
    if ev.speed not in (1,2):
        return False
    if ev.markers[1]:
        saved=rc._pending(ev.markers[1],ev.check.run_id,rc_route._english)
        lo,hi=sorted((saved["start"],saved["target"]))
        return lo<=r.position<=hi<=ev.check.capacity and saved["target"]==r.target
    if r.kind=="run":
        old=ev.runner.snapshot().get("requestedTargetUl")
        return old is None or old==r.target
    return r.kind=="idle"


def options(config, wiring, folder, r):
    """Compute safe UI choices. Any action requires a new locked double sample."""
    folder = Path(folder)
    if (type(r) is not rc.Reading or not r._evidence or wiring!="isolated"
            or r.port not in range(1,9) or r.alarm or r.motion or type(r.port) is not int
            or config.get("valveModel")!=hardware.VALVE_MODEL
            or r.kind not in ("run","drain","manual","idle")):
        return ()
    ev, c = r._evidence, r._evidence.check
    try:
        if (ev.offline or c.standalone or not c.valve or c.position!=r.position or c.port!=r.port
                or c.pump[2]!=512 or c.pump[4] or c.valve[4]
                or c.valve[2]!=8 and c.valve!=manual034.TYPE_ONE
                or r.x1 is not (c.valve==manual034.TYPE_ONE)
                or r.x1 and c.pump!=executor.X1_PUMP
                or pump036._capacity(config,rc_route._english)!=c.capacity
                or not all(type(v) is int and 0<=v<=c.capacity for v in (r.position,r.target))
                or rc.service_token(folder)!=ev.service_token or not _port_ok(folder,r)
                or rc._markers(folder,rc_route._english)!=ev.markers
                or rc._scope(folder,ev.runner,rc_route._english)):
            return ()
        if pending(folder):
            d = _load(folder,r)
            if r.position==r.target==_expected(d):
                return ("resolve",)
            return ("home",) if _can_escalate(folder,r,d) else ()
        if ev.route_token:
            return waste.pump_options(folder,r)
        if r.original_port is not None and not rc_route.verified(folder,r):
            return ()
        if r.kind=="manual" and rc_match.attempted(folder,r):
            # An old unmatched Set Pos attempt must not be tried again.
            return ("home",) if r.position!=r.target else ()
        if r.position!=r.target:
            return ("align","home") if _alignable(r) else ("home",)
        return ("empty","home") if r.position else ("home",)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,RecursionError):
        return ()


def _audit(r, key, kind, **details):
    ev = r._evidence
    if ev.check.run_id:
        ev.locked_record.record_recovery(ev.check.run_id,
            dict(time=_now(),kind="service_"+kind,serviceId=key,appVersion=VERSION,
                 valvePort=r.port,**details))


def _verify_scope(config,folder,runner,r,cancel,tr,stamp):
    manual034._wait(cancel,tr)
    with runner.lock:
        runner._require_inactive()
        status=runner.snapshot()
    c=r._evidence.check
    if (runner is not r._evidence.runner or rc._scope(folder,runner,tr)
            or (status.get("runId") if status.get("recoveryRequired") else None)!=c.run_id
            or rc._markers(folder,tr)!=r._evidence.markers or rc.service_token(folder)!=stamp
            or pump036._bind(config,False)!=c.binding or not _port_ok(folder,r)):
        raise _changed(tr)
    manual034._wait(cancel,tr)


def _commit(folder,r,action):
    """Exclusive write and fsync precede the single authorized command sequence."""
    key = str(uuid4())
    data = dict(schema=1,id=key,version=VERSION,timeUtc=_now(),action=action,**_context(r),
                startUl=r.position,previousTargetUl=r.target,speed=r._evidence.speed,
                x1=r.x1,operatorConfirmed=True,primed=True,wastePort=r.port,
                referenceConfirmed=action!="home",homeUnderstood=action=="home")
    raw_start = r.position > r._evidence.check.capacity
    if raw_start:
        if action != "home" or r.position != 26844 or r.target != 0:
            raise ValueError("Invalid optical return context.")
        data.update(startUl=None, startRaw=r.position, fixedWasteConfirmed=True,
                    physicalStopConfirmed=True,
                    recoveryMode="p8_optical075" if r._evidence.route_token else "optical074")
    if r._evidence.route_token:
        data["p8Route"]=r._evidence.route_token
    previous=r._evidence.service_token
    if previous[0] is not None:
        prior=_load(folder,r)
        if action!="home" or not _can_escalate(folder,r,prior):
            raise ValueError("Previous recovery must be reviewed.")
        data["predecessor"]=dict(id=prior["id"],digest=previous[0])
    raw=encoded(data)
    path=_file(folder,key,"intent")
    write_new(path,raw)
    _audit(r,key,"intent",action=action,fromUl=data["startUl"],oldTargetUl=r.target,
           requestedTargetUl=_expected(data),operatorConfirmed=True,
           **({"fromRaw":r.position, "recoveryMode":data["recoveryMode"]} if raw_start else {}))
    if rc.service_token(folder)!=previous:
        raise OSError("Recovery intent changed.")
    if "predecessor" in data:
        # Atomic handoff with no gap in the device interlock. Keep both intents.
        tmp=_file(folder,key,"handoff")
        write_new(tmp,raw)
        tmp.replace(folder/PENDING)
        stamp=(_hash(raw),previous[1])
    else:
        epoch=encoded(dict(id=key,digest=_hash(raw)))
        tmp=_file(folder,key,"epoch")
        write_new(tmp,epoch)
        tmp.replace(folder/EPOCH)
        write_new(folder/PENDING,raw)
        stamp=(_hash(raw),_hash(epoch))
    if rc.service_token(folder)!=stamp or path.read_bytes()!=raw:
        raise OSError("Recovery intent verification failed.")
    return data,stamp


def _record_excursion(stats, pos, target):
    """Capture register 3 before a separate register 7 transaction can fail."""
    sample = dict(timeUtc=_now(), positionRaw=pos, targetRaw=target, speedRaw=None, motion=None)
    info = stats.setdefault("homeAnomaly", dict(count=0, first=sample, reviewRequired=True, outcome="unverified"))
    info.update(count=info["count"]+1, last=sample, zeroSamples=0)
    return info


def _home_check(pump,valve,r,guard,cancel,tr,progress,*,acknowledged=False,stats=None,verify=None):
    """Only FC03 polling after the command. No resend or STOP in homing.

    D.4.2 permits a period of silence. Only a completely silent pump can
    be polled again. A partial response, changing route or alarm fails closed.
    """
    c = r._evidence.check
    matches=0
    anomaly = None
    # Also bound the number of polls if a transport returns prematurely.
    for _ in range(550):
        manual034._wait(cancel,tr,min(.5,guard()))
        if anomaly is not None:
            verify()
            guard()
        if pump036._fixed_valve(valve,tr)!=(c.valve,c.port):
            raise ValueError(tr("強制復位期間閥位或閥識別變動。", "Valve identity or port changed during Hard Return."))
        excursion = False
        try:
            if manual034._identity(pump,True,tr)!=c.pump:
                raise ValueError(tr("強制復位期間幫浦識別變動。", "Pump identity changed during Hard Return."))
            pos,target=pump.read_registers(3,2)
            excursion = not 0 <= pos <= c.capacity
            if excursion:
                if stats is None:
                    raise _changed(tr)
                anomaly = _record_excursion(stats, pos, target)
            speed,moving=pump.read_registers(7,2)
        except NoResponse as exc:
            if excursion:
                raise ValueError(tr("位置超限後未收到運動狀態，已停止核對。",
                                    "Motion status missing after an out-of-range position. Monitoring halted.")) from exc
            matches=0
            if anomaly is not None:
                anomaly["zeroSamples"] = 0
            continue
        if excursion:
            # Raw register ONLY. No volume, progress, or completion credit.
            anomaly["last"].update(speedRaw=speed, motion=moving)
            matches=0
            # An excursion can only keep a read-only monitor alive after an
            # acknowledged, authorized Hard Return. Reject possible sign/error
            # encodings including 0x7FFF, 0x8000 and 0xFFFF as position data.
            if (acknowledged is not True or verify is None
                    or not c.capacity < pos < 0x7FFF or speed >= 0x7FFF
                    or target not in (0, HOME_WORD) or moving != 1):
                raise ValueError(tr(f"位置原始值 {pos} 超限，目標碼 {target}，運動值 {moving}，停止核對。",
                                    f"Raw position {pos} out of range, target code {target}, motion {moving}. Monitoring halted."))
            verify()
            guard()
            continue
        if (moving not in (0,1) or not (0<=target<=c.capacity or target==HOME_WORD)
                or anomaly is not None and (target not in (0, HOME_WORD) or speed >= 0x7FFF)):
            raise ValueError(tr("強制復位回讀的目標、速度或運動狀態異常。",
                                "Unexpected target, speed or motion during Hard Return."))
        if progress is not None:
            progress(pos)
        matches=matches+1 if pos==target==moving==0 else 0
        if anomaly is not None:
            anomaly.update(zeroSamples=matches, latest=dict(timeUtc=_now(), positionRaw=pos,
                           targetRaw=target, speedRaw=speed, motion=moving))
        if matches==2:
            if anomaly is not None:
                verify()
                guard()
                anomaly["outcome"] = "zero_readback"
                raise HomeReviewRequired(_home_notice(anomaly, tr))
            guard()
            return
    raise ValueError(tr("復位後尚未核實零點。","Zero still unverified after return."))


class _ServiceBus(pump036._Bus):
    """Observe the existing guarded requests. Never initiate or retry a frame.

    Only paired FC03 reads made by the motion monitor count as observations.
    The original monitors remain the only authority for completion.
    """
    def __init__(self, settings, report, guard, device, stats):
        super().__init__(settings, report, guard)
        self.device, self.stats = device, stats
        self.expected = self.position_pair = None
        self.capacity = 250

    def exchange(self, request, *, before_send=None):
        started = monotonic()
        fn, reg = request[1], int.from_bytes(request[2:4], "big")
        tx = dict(device=self.device, function=fn, register=reg)
        self.stats["lastTransaction"] = tx
        try:
            values = super().exchange(request, before_send=before_send)
        except Exception as exc:
            tx["errorClass"] = type(exc).__name__
            if isinstance(exc, NoResponse) and self.device == "pump" and fn == 3:
                self.stats["pumpSilentReads"] += 1
                self.stats["verifiedSamples"] = 0
            self.position_pair = None
            raise
        finally:
            tx["elapsedMs"] = round(1000 * (monotonic() - started), 2)
        if self.expected is not None and fn == 3:
            if reg == 3 and len(values) == 2:
                self.position_pair = values
            elif reg == 7 and len(values) == 2 and self.position_pair is not None:
                pos, target = self.position_pair
                self.position_pair = None
                speed, motion = values
                expected, expected_speed = self.expected
                match = (pos == target == expected and motion == 0
                         and (expected_speed is None or speed == expected_speed))
                self.stats["samplesRead"] += 1
                if pos > self.capacity or target > self.capacity:
                    self.stats["lastSample"] = dict(timeUtc=_now(), positionRaw=pos, targetRaw=target,
                                                    speedRaw=speed, motion=motion)
                else:
                    self.stats["lastSample"] = dict(timeUtc=_now(), positionUl=pos, targetUl=target,
                                                    speedUlSec=speed, motion=motion)
                self.stats["matchingSamples"] += int(match)
                self.stats["verifiedSamples"] = self.stats["verifiedSamples"] + 1 if match else 0
        return values


@dataclass(frozen=True)
class HomeReadback:
    """A display baseline for one acknowledged return, never authority to unlock."""
    stamp: tuple
    digest: str
    sample: dict


def _move(config,folder,runner,cancel,r,action,report,progress,*,optical_check=None,
          return_home_readback=False):
    tr,ev=report.tr,r._evidence
    c,port=ev.check,r.port
    home=action=="home"
    pos=r.position
    diverted = bool(ev.route_token and pos > c.capacity)
    sample_start = None
    if not (0 <= pos <= c.capacity and 0 <= r.target <= c.capacity):
        if (not home or optical_check is None or pos != 26844 or r.target != 0
                or r.motion != 0 or r.alarm or ev.speed not in (1,2)
                or not r.x1 or r.kind != "run" or ev.service_token[0]):
            raise _changed(tr)
        if ev.route_token:
            from desktop import bypass075
            if waste.stage(folder,r) != "home" or r.port != 8:
                raise _changed(tr)
            bypass075.route(folder,r,exact=True)
    word={"home":HOME_WORD,"align":pos,"empty":0}[action]
    power=PowerGuard()
    stamp=ev.service_token
    deadline=None
    intent=None
    sent_target=False
    ack=False
    stats = dict(samplesRead=0, matchingSamples=0, verifiedSamples=0, pumpSilentReads=0)
    prior_epoch=None
    if ev.route_token and stamp[1] is not None:
        prior_epoch=rc_route._read(folder/EPOCH)
        if _hash(prior_epoch)!=stamp[1]:
            raise _changed(tr)

    def guard(write=False):
        manual034._wait(cancel,tr)
        power.check()
        if write:
            if not intent or sent_target:
                raise _changed(tr)
            _verify_scope(config,folder,runner,r,cancel,tr,stamp)
            power.check()
            if diverted and (sample_start is None or not
                             0 <= monotonic() - sample_start <= bypass075.MAX_FINAL_SAMPLE_AGE):
                raise _changed(tr)
        if deadline is not None:
            left=deadline-monotonic()
            if left<=0:
                raise ValueError(tr("未在監看期限內確認位置。","Position monitoring timed out."))
            return left

    def sample(speed):
        nonlocal sample_start
        if diverted:
            sample_start = monotonic()
        if optical_check is not None:
            optical_check(pump, valve)
        if rc._sample(pump,valve,tr)!=(c.pump,c.valve,port,pos,r.target,speed,0):
            raise _changed(tr)

    def verify_home():
        _verify_scope(config,folder,runner,r,cancel,tr,stamp)

    def result(ok,error=None):
        reason = str(error)[:768] if error is not None else ""
        detail = dict(stats, detail=reason, errorClass=type(error).__name__ if error is not None else None)
        trace = [line[:256] for line in report.lines[-160:]]
        raw=encoded(dict(event="readback" if ok else "unconfirmed",timeUtc=_now(),
                         intentSHA256=stamp[0],targetAcknowledged=ack,stopReply=report.stop_acknowledged,
                         samples=stats["verifiedSamples"],trace=trace,**detail))
        write_new(_file(folder,intent["id"],"result"),raw)
        if not ok:
            # Include evidence in the regular run export even if the operator
            # does not attach the per-action result file.
            detail["trace"] = trace[-20:]
        _audit(r,intent["id"],"readback" if ok else "unconfirmed",action=action,acknowledged=ack,
               stopReply=report.stop_acknowledged,**detail)
        return _hash(raw)

    readback = False
    tail = (tails077.begin_action(folder, VERSION, action, port, pos, word, None if home else 60,
                                  c.run_id) if action in ("home", "empty") else None)
    try:
        power.start()
        with _ServiceBus(config["pump"],report,guard,"pump",stats) as pump, \
                _ServiceBus(config["valve"],report,guard,"valve",stats) as valve:
            sample(ev.speed)
            manual034._wait(cancel,tr,.08)
            sample(ev.speed)
            _verify_scope(config,folder,runner,r,cancel,tr,stamp)
            guard()
            intent,stamp=_commit(folder,r,action)
            # Revalidate after flushing the durable marker. A slow file system
            # or device change must not turn the earlier sample into authority.
            sample(ev.speed)
            if action=="empty" and ev.speed!=1:
                pump.writes=[write_request(pump.address,7,1)]
                pump.write_register(7,1)
                sample(1)
            deadline=monotonic()+(HOME_WINDOW if home else pos+8 if action=="empty" else manual034.TIMEOUT)
            pump.writes=[write_request(pump.address,4,word)]
            pump.write_register(4,word)
            sent_target=ack=True
            if home:
                pump.expected = (0, None)
                pump.capacity = c.capacity
                _home_check(pump,valve,r,guard,cancel,tr,progress,acknowledged=ack,
                            stats=stats,verify=verify_home)
            else:
                if action=="align" and (pump.read_registers(7,2)!=[ev.speed,0]
                                           or pump.read_registers(3,2)!=[pos,pos]):
                    raise _changed(tr)
                def watch(check=False):
                    left=guard()
                    if check:
                        _verify_scope(config,folder,runner,r,cancel,tr,stamp)
                    return left
                pump.expected = (word, 1 if action=="empty" else ev.speed)
                pump036._monitor(pump,valve,c,word,1 if action=="empty" else ev.speed,
                                 watch,cancel,progress,tr)
        _verify_scope(config,folder,runner,r,cancel,tr,stamp)
        guard()
        digest = result(True)
        readback = True
        if (home and return_home_readback and ack and stats["verifiedSamples"] == 2
                and "homeAnomaly" not in stats and optical_check is not None):
            # Return the live monitor's evidence only after the result and audit
            # have been written. Never manufacture this object from a file.
            return HomeReadback(stamp, digest, dict(stats["lastSample"]))
        n=_expected(intent)
        return tr(f"P{port} 兩次回讀 {n}／{n} µL，回報停止。請現場核對位置與停機後結案。",
                  f"P{port} read {n}/{n} µL twice, motion 0. Verify physical position and stop to close.")
    except Exception as error:
        if intent is None:
            raise
        if not report.sent:
            # No frame passed the transport's before_send gate.
            if rc.service_token(folder)==stamp:
                if "predecessor" in intent:
                    before=intent["predecessor"]
                    parent=_file(folder,before["id"],"intent")
                    old=parent.read_bytes()
                    if _hash(old)==before["digest"]:
                        restore=_file(folder,intent["id"],"restore")
                        write_new(restore,old)
                        restore.replace(folder/PENDING)
                else:
                    if ev.route_token:
                        # A cancellation after committing, but strictly before
                        # TX, must not orphan the still-valid P8 arrival epoch.
                        path=_file(folder,intent["id"],"not-sent-epoch")
                        if prior_epoch is None:
                            (folder/EPOCH).rename(path)
                        else:
                            write_new(path,prior_epoch)
                            path.replace(folder/EPOCH)
                    (folder/PENDING).rename(_file(folder,intent["id"],"not-sent"))
            raise
        if home:
            extra=tr("強制復位可能仍在進行，軟體無法中止。請先現場確認停機。",
                     "Hard Return may still be moving. Software cannot stop it. Check physical stop.")
        else:
            extra=pump036._stop(config,c.binding,report)
        try:
            result(False,error)
        except (OSError,ValueError) as save_error:
            if "homeAnomaly" in stats:
                raise ValueError(_home_notice(stats["homeAnomaly"],tr) + tr(
                    " 異常紀錄寫入失敗。", " Could not save anomaly details.") + " " + str(error)) from save_error
        if isinstance(error, HomeReviewRequired):
            raise
        if "homeAnomaly" in stats:
            raise ValueError(_home_notice(stats["homeAnomaly"],tr)+" "+str(error)) from error
        raise ValueError(extra+tr(" 保留鎖定，勿重送。"," Lock retained. Do not retry.")+" "+str(error)) from error
    finally:
        try:
            power.close()
        finally:
            tails077.end_action(tail, report, readback)


def _review(config,folder,runner,cancel,r,tr,*,samples=2):
    """The operator independently attests actual stop and reference after motion."""
    _verify_scope(config,folder,runner,r,cancel,tr,r._evidence.service_token)
    intent=_load(folder,r)
    key=intent["id"]
    if (r.motion or r.alarm or not r.position==r.target==_expected(intent)):
        raise _changed(tr)
    record=dict(version=VERSION,serviceId=key,action=intent["action"],event="operator_review",
                intentSHA256=r._evidence.service_token[0],timeUtc=_now(),physicalStop=True,
                positionConfirmed=True,referenceConfirmed=True,port=r.port,positionUl=r.position,
                targetUl=r.target,samples=samples,resumed=False,deviceWrites=0)
    review=_file(folder,key,"review-"+str(uuid4()))
    write_new(review,encoded(record))
    _audit(r,key,"operator_review",action=intent["action"],physicalStop=True,
           positionUl=r.position,targetUl=r.target,referenceConfirmed=True)
    _verify_scope(config,folder,runner,r,cancel,tr,r._evidence.service_token)
    archive=_file(folder,key,"reviewed")
    if review.read_bytes()!=encoded(record) or archive.exists() or archive.is_symlink():
        raise _changed(tr)
    # Original workflow/manual markers survive any subsequent failure.
    if r._evidence.route_token and "predecessor" in intent:
        link=_file(folder,intent["predecessor"]["id"],"reviewed-successor")
        data=encoded(dict(id=key,digest=r._evidence.service_token[0]))
        if not link.exists():
            write_new(link,data)
        if rc_route._read(link)!=data:
            raise _changed(tr)
        _verify_scope(config,folder,runner,r,cancel,tr,r._evidence.service_token)
    (folder/PENDING).rename(archive)


def _finish(args,r,tr):
    """Never rewrite an interrupted job as complete or transfer clearance to a new job."""
    config,wiring,folder,runner,cancel,lang=args
    ev=r._evidence
    target=ev.markers
    for _ in range(2):
        now=rc.inspect(*args)
        if (now._evidence.check!=ev.check or now._evidence.markers!=target or
                now._evidence.route_token!=ev.route_token or
                now._evidence.service_token!=(None,ev.service_token[1]) or
                now._evidence.speed!=ev.speed or now.position!=now.target or now.alarm or now.motion):
            raise _changed(tr)
        if now.kind=="idle":
            break
        controls=dict(confirmed=True,zero_known=True,allow_x1=now.x1)
        if (now.kind=="run" or now._evidence.route_token) and now.position:
            return tr("已核對舊目標取消。原行程仍鎖定。請另行確認正常排空，未續跑。",
                      "Target reconciled. Run remains locked. Review normal emptying separately. No resume.")
        if now.original_port is not None:
            rc.close_waste(*args,now,port_confirmed=True,**controls)
        elif now.can_unlock:
            rc.unlock(*args,now,**controls)
        else:
            raise _changed(tr)
        if now.kind!="drain":
            break
        # An interrupted recovery stroke also carries an original run lock.
        target=(target[0],None,None)
    return tr(f"已核對 P{r.port}、{r.position} µL 並結案。未續跑或補液。",
              f"P{r.port}, {r.position} µL confirmed. Review closed. No resume or compensation.")


def perform(config,wiring,folder,runner,cancel,lang,previous,*,action,confirmed=False,
            allow_x1=False,waste_port=None,primed=False,zero_known=False,
            home_understood=False,progress=None,project=None):
    """Explicit authorization for one operation only. No implicit fallback actions."""
    report=pump036.Report(lang)
    tr=report.tr
    config,folder=deepcopy(config),Path(folder)
    args=(config,wiring,folder,runner,cancel,lang)
    if (type(previous) is not rc.Reading or not previous._evidence
            or previous._evidence.runner is not runner or action not in ("align","home","empty","resolve")
            or confirmed is not True or allow_x1 is not previous.x1 or primed is not True
            or type(waste_port) is not int or waste_port!=previous.port
            or (home_understood is not True if action=="home" else zero_known is not True)
            or previous._evidence.route_token and not waste.mapped(project,config)
            or action not in options(config,wiring,folder,previous)):
        raise ValueError(tr("請重新核對停機、原接線、固定孔位和無壓廢液流路，逐項確認本次操作。",
                            "Recheck physical stop, original adapters, fixed outlet and open waste route. Confirm this operation."))
    with rc._checked_reading(*args,service=True) as r:
        if (r!=previous or action not in options(config,wiring,folder,r)
                or r._evidence.route_token and not waste.mapped(project,config)):
            raise _changed(tr)
        if action!="resolve":
            return _move(config,folder,runner,cancel,r,action,report,progress)
        _review(config,folder,runner,cancel,r,tr)
    if r.kind=="idle":
        # A fresh, physically confirmed double sample was already held through
        # archive. There is no original lock to transfer to a later review.
        return tr(f"已核對 P{r.port}、{r.position} µL，復原結案。", 
                  f"P{r.port}, {r.position} µL confirmed. Review closed.")
    return _finish(args,r,tr)
