"""A one-time, operator-confirmed move to P8 with a stationary pump.

Only the valve bus ever receives a write permit here. A second confirmation
in recovery051 is required for the pump, even after a verified valve echo.
"""
from contextlib import contextmanager
from uuid import uuid4
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

import executor
import hardware
import manual034
import pump036
from desktop import VERSION, rc_recover as rc, rc_route, rc_steps, rc_match
from modbus import write_request
from power_guard import PowerGuard
from run_record import encoded, write_new

_read = rc_route._read
_en = rc_route._english
_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError)


def _hash(data):
    return sha256(data).hexdigest()


def _has(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _paths(folder, r):
    run, stroke, generation = r._evidence.markers
    # Do not include the selected button or current valve port in the key.
    key = _hash(encoded([_hash(run) if run else None, _hash(stroke) if stroke else None, generation]))
    return tuple(Path(folder)/f"waste052-{key}.{suffix}.json"
                 for suffix in ("intent", "issued", "arrival"))


def token(folder, r):
    """Bind onscreen confirmation to all three files, including missing receipts."""
    if r.kind not in ("manual", "run") or not r._evidence:
        return None
    try:
        files = [_hash(_read(p)) if _has(p) else None for p in _paths(folder, r)]
        return _hash(encoded(files)) if any(files) else None
    except _ERRORS:
        return "invalid"


def mapped(project, config):
    try:
        hw = project["hardware"]
        return (rc_steps.mapped(project) and config["valveModel"] == hardware.VALVE_MODEL
                and all(hw[k] == config[k] for k in ("pump","valve","pumpModel","valveModel",
                                                       "capacityUl","usableCapacityUl"))
                and ("usbPairing" not in hw or hw["usbPairing"] == config.get("usbPairing")))
    except _ERRORS:
        return False


def _origin(folder, r):
    ev, c = r._evidence, r._evidence.check
    if (ev.offline or c.standalone or not c.valve or r.kind not in ("run","manual")
            or c.port != r.port or c.position != r.position or c.pump[2] != 512 or c.pump[4] or c.valve[4]
            or c.valve[2] != 8 and c.valve != manual034.TYPE_ONE
            or r.x1 is not (c.valve == manual034.TYPE_ONE)
            or r.x1 and c.pump != executor.X1_PUMP
            or rc._markers(folder, _en) != ev.markers or rc._scope(folder, ev.runner, _en)):
        raise ValueError
    snapshot = None
    if r.kind == "run":
        record = ev.runner.record
        state = ev.runner.snapshot()
        source = state["valvePort"]
        if (not state["recoveryRequired"] or state["runId"] != c.run_id
                or state.get("interruptedMotion") == "select"
                or state.get("interruptedPort") not in (None, source)
                or ev.markers[1] is not None
                or record.read_identities(c.run_id) != {"pump":list(c.pump),"valve":list(c.valve)}):
            raise ValueError
        raw = (record.runs/(c.run_id+".snapshot.json")).read_bytes()
        snapshot = _hash(raw)
        original = json.loads(raw)["projectSnapshot"]
        if ((record.runs/(c.run_id+".snapshot.sha256")).read_bytes() != snapshot.encode("ascii")
                or not mapped(original, original["hardware"])
                or original["hardware"].get("usbPairing") != c.binding
                or pump036._capacity(original["hardware"], _en) != c.capacity):
            raise ValueError
    else:
        if (not rc_route._manual(r,r.port) or rc_route.attempted(folder,r)
                or rc_match.attempted(folder,r)):
            raise ValueError
        source = rc._pending(ev.markers[1],None,_en)["port"]
    if type(source) is not int or source not in range(1,8):
        raise ValueError
    return source,snapshot


def _intent(folder, r, mode, pos, target, speed, epoch):
    ev,c = r._evidence,r._evidence.check
    source,snapshot = _origin(folder,r)
    if (mode not in ("empty","home") or type(speed) is not int or speed not in (1,2)
            or type(pos) is not int or type(target) is not int or not 0 < pos <= c.capacity
            or not 0 <= target <= c.capacity
            or r.kind == "manual" and not rc_route._in_stroke(r,pos,target)):
        raise ValueError
    return encoded(dict(event="p8_selection",schema=1,source=source,destination=8,mode=mode,
                        runId=c.run_id,snapshot=snapshot,scope=_paths(folder,r)[0].stem,
                        pump=c.pump,valve=c.valve,binding=c.binding,capacity=c.capacity,
                        position=pos,target=target,speed=speed,epoch=epoch,x1=r.x1,
                        stopped=True,pressureClear=True,primed=True,wasteClear=True,
                        referenceConfirmed=mode=="empty"))


def _issued(raw):
    return encoded(dict(event="p8_valve_only",intentSHA256=_hash(raw),port=8,pumpWrites=0))


def _proof(folder,r):
    intent,sent,arrival = _paths(folder,r)
    raw = _read(intent)
    d = json.loads(raw)
    if r.port != 8 or r.motion or r.alarm or _read(sent) != _issued(raw):
        raise ValueError
    if d.get("event") == "p8_raw_selection":
        from desktop import bypass075
        bypass075.receipt(folder, r, raw, d, arrival)
    elif raw != _intent(folder,r,d["mode"],d["position"],d["target"],d["speed"],d["epoch"]):
        raise ValueError
    return raw,d,arrival


def stage(folder,r):
    """No receipt, changed marker, another outlet or stale prompt never authorizes motion."""
    if type(r) is not rc.Reading or not r._evidence:
        return ""
    found = token(folder,r)
    if found != r._evidence.route_token or found == "invalid":
        return "blocked"
    if found is None:
        return ""
    try:
        raw,d,arrival = _proof(Path(folder),r)
        if _has(arrival):
            if d.get("event") == "p8_raw_selection":
                from desktop import p8zero076
                if _read(arrival) == p8zero076.zero_arrival(raw):
                    return "zero"
            if _read(arrival) in (rc_route._receipt(raw,False),rc_route._receipt(raw,True)):
                return d["mode"]
        elif ((r.position,r.target,r._evidence.speed) == (d.get("position",d.get("positionRaw")),
                  d.get("target",d.get("targetRaw")),d["speed"])
              and rc.service_token(folder) == r._evidence.service_token == (None,d["epoch"])):
            return "review"
    except _ERRORS:
        pass
    return "blocked"


def _reviewed(folder,r,action):
    """Require an operator-reviewed pump service belonging to this exact trip to P8."""
    from desktop import recovery051 as svc
    try:
        folder=Path(folder)
        epoch = _read(folder/svc.EPOCH)
        if (None,_hash(epoch)) != r._evidence.service_token or rc.service_token(folder)!=r._evidence.service_token:
            return False
        info=json.loads(epoch)
        key=info["id"]
        # A stopped, acknowledged normal stroke can have one explicitly
        # approved Hard Return. Never search for a loosely matching job.
        parent=None
        link=svc._file(folder,key,"reviewed-successor")
        if _has(link):
            if action!="empty" or _hash(_read(svc._file(folder,key,"intent")))!=info["digest"]:
                return False
            parent,info=info,json.loads(_read(link))
            key=info["id"]
            action="home"
        data=_read(svc._file(folder,key,"reviewed"))
        d=json.loads(data)
        return (d["id"]==key and d["action"]==action and info["digest"]==_hash(data)
                and d.get("predecessor")==parent
                and _read(svc._file(folder,key,"intent"))==data
                and d["p8Route"]==r._evidence.route_token
                and all(d[k]==v for k,v in svc._context(r).items())
                and r.position==r.target==svc._expected(d))
    except _ERRORS:
        return False


def completed(folder,r):
    mode=stage(folder,r)
    return mode in ("empty","home") and r.target==r.position==0 and _reviewed(folder,r,mode)


def pump_options(folder,r):
    """Authorize the chosen action only, from the original stationary readings."""
    from desktop import recovery051 as svc
    mode=stage(folder,r)
    if mode not in ("empty","home"):
        return ()
    _,d,_=_proof(folder,r)
    if d.get("event") == "p8_raw_selection":
        return ()  # Only the severe center can arm this return.
    ev=r._evidence
    if (r.position,ev.speed)!=(d["position"],d["speed"]):
        return ()
    if ev.service_token!=(None,d["epoch"]):
        return ("empty",) if mode=="empty" and _reviewed(folder,r,"align") else ()
    if r.target!=d["target"]:
        return ()
    if mode=="home" or r.position==r.target:
        return (mode,)
    if not svc._alignable(r):
        return ()
    # A nonzero old target at 1 uL/s can be replaced directly with zero.
    # Never replay a zero target or change speed under an unresolved target.
    return ("empty",) if r.target and ev.speed==1 else ("align",)


def choices(project,wiring,folder,r):
    from desktop import recovery051 as svc
    try:
        folder=Path(folder)
        hw=project["hardware"]
        if (type(r) is not rc.Reading or not r._evidence or wiring!="isolated"
                or not mapped(project,hw) or r.motion or r.alarm or r.original_port is not None
                or r.port not in range(1,8) or not r.position or stage(folder,r)
                or svc.pending(folder) or rc.service_token(folder)!=r._evidence.service_token
                or pump036._capacity(hw,_en)!=r._evidence.check.capacity
                or "usbPairing" in hw and hw["usbPairing"]!=r._evidence.check.binding):
            return ()
        _intent(folder,r,"home",r.position,r.target,r._evidence.speed,r._evidence.service_token[1])
        if _origin(folder,r)[0]!=r.port:
            return ()
        if r.position!=r.target and not svc._alignable(r):
            return ("p8_home",)
        return ("p8_empty","p8_home")
    except _ERRORS:
        return ()


@contextmanager
def _selection(intent,sent,arrival,raw,report):
    """Only this live owner can prove that the TX gate was never crossed."""
    write_new(intent,raw)
    try:
        yield
    except Exception:
        if not report.sent and not _has(sent) and not _has(arrival) and _read(intent)==raw:
            # Keep the audit trail. An uncertain send or a process crash never
            # enters this branch and still requires the original receipt.
            intent.rename(intent.with_name("waste052-"+str(uuid4())+".not-sent.json"))
        raise


def perform(config,wiring,folder,runner,cancel,lang,previous,*,project=None,action,
            confirmed=False,pressure_clear=False,waste_clear=False,allow_x1=False,
            primed=False,zero_known=False):
    folder,config,project=Path(folder),deepcopy(config),deepcopy(project)
    report=pump036.Report(lang)
    tr=report.tr
    review=action=="p8_review"

    def allowed(r):
        return stage(folder,r)=="review" if review else action in choices(project,wiring,folder,r)

    if (type(previous) is not rc.Reading or not previous._evidence or previous._evidence.runner is not runner
            or wiring!="isolated" or not mapped(project,config) or not allowed(previous)
            or not all(v is True for v in (confirmed,pressure_clear,waste_clear,primed))
            or allow_x1 is not previous.x1 or action=="p8_empty" and zero_known is not True):
        raise ValueError(tr("請核對原接線、停穩、已充液、無壓及 P8 廢液通路，重新確認。",
                            "Verify wiring, stop, priming, zero pressure and the P8 waste outlet."))
    power=PowerGuard()
    change=tr("P8 復原條件改變，已保留鎖定。","P8 conditions changed. Lock retained.")
    try:
        power.start()
        with rc._checked_reading(config,wiring,folder,runner,cancel,lang) as fresh:
            if fresh!=previous or not allowed(fresh):
                raise ValueError(change)
            ev,c=fresh._evidence,fresh._evidence.check
            intent,sent,arrival=_paths(folder,fresh)
            mode=action[3:]
            raw=(_proof(folder,fresh)[0] if review else
                 _intent(folder,fresh,mode,fresh.position,fresh.target,ev.speed,ev.service_token[1]))
            deadline=None

            def unchanged():
                with runner.lock:
                    runner._require_inactive()
                if (rc.service_token(folder)!=ev.service_token or pump036._bind(config,False)!=c.binding
                        or _origin(folder,fresh)[0]!=json.loads(raw)["source"]):
                    raise ValueError(change)
                power.check()
                manual034._wait(cancel,tr)

            def guard(write=False):
                manual034._wait(cancel,tr)
                power.check()
                if write:
                    if (review or report.sent or _read(intent)!=raw or _has(sent) or _has(arrival)):
                        raise ValueError(change)
                    unchanged()
                    write_new(sent,_issued(raw))
                    if _read(sent)!=_issued(raw) or _read(intent)!=raw or _has(arrival):
                        raise ValueError(change)
                    unchanged()
                if deadline is not None:
                    left=deadline-monotonic()
                    if left<=0:
                        raise manual034._expired(tr)
                    return left

            def audit(event):
                if c.run_id:
                    ev.locked_record.record_recovery(c.run_id,dict(kind=event,appVersion=VERSION,
                        time=datetime.now(timezone.utc).isoformat(),intentSHA256=_hash(raw),
                        mode=json.loads(raw)["mode"],fromPort=json.loads(raw)["source"],toPort=8,
                        positionUl=fresh.position,targetUl=fresh.target,pumpWrites=0,readOnly=review))

            unchanged()
            if not review:
                with pump036._Bus(config["pump"],report,guard) as pump, \
                        pump036._Bus(config["valve"],report,guard) as valve:
                    expected=(c.pump,c.valve,fresh.port,fresh.position,fresh.target,ev.speed,0)
                    if rc._sample(pump,valve,tr)!=expected:
                        raise ValueError(change)
                    manual034._wait(cancel,tr,.08)
                    unchanged()
                    with _selection(intent,sent,arrival,raw,report):
                        audit("p8_selection_intent")
                        if rc._sample(pump,valve,tr)!=expected:
                            raise ValueError(change)
                        valve.writes=[write_request(valve.address,2,8)]
                        valve.write_register(2,8)
                        deadline=monotonic()+manual034.TIMEOUT
                        rc_route._poll(pump,valve,expected,cancel,guard,tr)
            unchanged()
            guard()
            if (_read(intent)!=raw or _read(sent)!=_issued(raw) or _has(arrival)
                    or review and not allowed(fresh)):
                raise ValueError(change)
            proof=rc_route._receipt(raw,review)
            write_new(arrival,proof)
            if _read(arrival)!=proof:
                raise ValueError(change)
            audit("p8_selection_verified")
            return tr("P8 連續核對兩次，柱塞讀值未變。請確認實際流路後再操作幫浦。",
                      "P8 checked twice. Pump readings unchanged. Verify the outlet before pump motion.")
    except Exception as exc:
        if report.sent:
            raise ValueError(tr("切閥結果待核對，不會重送。請確認實際閥位後重新讀取。 ",
                                "Valve result unconfirmed. No retry. Verify the port and recheck. ")+str(exc)) from exc
        raise
    finally:
        power.close()
