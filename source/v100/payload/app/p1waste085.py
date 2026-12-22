"""One live P1 discharge, one opt-in diversion. No entry point from a saved run."""
from copy import deepcopy
from uuid import uuid4
import json
import executor as ex
import comm083
from desktop import rc_steps
from p8home079 import AutomaticP8, rc, service, RECHECK_WINDOW


def eligible_project(project):
    return (rc_steps.mapped(project)
            and any(p["id"]==1 and p["role"]=="chip" for p in project["ports"])
            and any(s["type"] in ("infuse","chip_rinse") and s.get("chipPort")==1
                    and s.get("volumeUl",0)>0 for s in project["steps"]))


def require(x):
    if not x:
        raise ex.ExecutionError("P1 to P8 recovery incomplete. Check the route and pump. Do not repeat.")


def divert(w,d,hit,speed,receipt,journal,started,monitor,final_check):
    r,h,rec=w.runner,w.reviews,w.record
    recent=getattr(w,"persistent_rows",[])
    require(w.port==1 and w.phase in ("delivery","chip_rinse") and w.divert
            and h.key[-1]==1 and h.diverted is None and h.claimed==2
            and receipt["stopAcknowledged"] is True and receipt["interruptedPort"]==1
            and receipt["postStopReadback"].get("reportedStopped") is True
            and receipt["postStopReadback"].get("samples")==2
            and receipt["postStopReadback"].get("pumpMotion")==0
            and hit["movingAtTargetSamples"]>=2 and hit["raw"]==26844
            and hit["targetRaw"]==0 and w.proof["positionUl"]==w.proof["targetUl"]==0
            and w.proof["motion"]==1 and len(recent)==4
            and all((a["raw"],a["motion"],a["targetRaw"])==(26844,0,0) for a in recent)
            and started+RECHECK_WINDOW<=d._clock()<started+RECHECK_WINDOW+ex.MONITOR_INTERVAL
            and eligible_project(w.project))
    w.verify_snapshot()
    snap=json.loads((rec.runs/(h.run+".snapshot.json")).read_bytes())
    require(snap["appVersion"]==r.app_version in ("0.8.5","1.0.0") and snap["runId"]==h.run
            and snap["acknowledgements"].get("autoP1WasteRecovery") is True
            and snap["projectSnapshot"]==w.project)
    w.id=str(uuid4())
    common=dict(runId=h.run,stepId=h.key[2],strokeIndex=h.ordinal,phase=w.phase,
                portId=1,toPort=8,volumeConfirmed=False,serviceId=w.id)
    info=dict(fromPort=1,toPort=8,homeSent=False,homeCommand=None,
              monitor=deepcopy(monitor),serviceId=w.id,original=recent,rounds=[],
              reviewResets=[],reviewResetCount=0)
    w.require=require
    d._comm_context=d._comm_gap=None
    def owned():
        w.guard(d)
        require(not d.isolated_alert and not d._ambiguous_single and not d._split_pump)
    def persist(kind,message,**kw):
        owned()
        r.event(message,kind=kind,**common,**kw)
        r.check_cancel()
        rec.sync_stroke()
        w.verify_snapshot()
        owned()

    def read_pair(pump,valve,*,single=False):
        begin=d._clock()
        limit=begin+ex.MONITOR_INTERVAL
        row=w.sample(d,pump,valve,limit,speed)
        require(row["motion"]==row["targetRaw"]==0 and row["raw"] in (0,26844))
        if single:
            with d.read_window(limit):
                require([d._single_word(pump,k) for k in (3,4,7,8)]==[row["raw"],0,speed,0])
                pump.require_quiet()
                valve.require_quiet()
        owned()
        require(d._clock()<limit)
        return row,limit

    def write(bus,other,reg,value,limit):
        def before():
            owned()
            bus.require_quiet()
            other.require_quiet()
            require(d._clock()<limit)
        before()
        d._write(bus,reg,value,before)
        tx=deepcopy(d.trace[-1])
        require(tx.get("reply")=="echo" and tx.get("txBytes")==tx.get("rxBytes")==8
                and tx.get("register")==reg and tx.get("requestedValue")==value)
        return tx

    def clean_gap(err,role,bus,limit,tag):
        # Only an isolated FC03 query with no returned bytes may be repeated.
        # Do not let an expired per-round budget hide the original silence.
        gap=d._comm_gap
        d._comm_gap=None
        require(type(err) is ex.NoResponse and gap and gap[0] is err and
                gap[1]["device"]==role and gap[1]["isolated"] and d._clock()<limit)
        info.setdefault(tag,[]).append(dict(gap[1],at=ex.utc_time()))
        owned()
        bus.require_quiet()
        if gap[1]["count"]==5:
            with d.read_window(min(limit,d._clock()+ex.MONITOR_INTERVAL)):
                require(d._read(bus,29,1)==[d._identity[role][2]])
                bus.require_quiet()

    def arrive(pump,valve):
        # A valve move may suppress the first status query. A reported
        # pump zero irrevocably removes permission to HOME during this switch.
        end=d._clock()+ex.TIMEOUT
        delay,matched=ex.FIRST_POLL,0
        info["arrivalZeroObserved"]=False
        d._comm_context=(8,speed)
        for _ in range(32):
            owned()
            r.wait(delay)
            require(d._clock()<end)
            try:
                with d.read_window(min(end,d._clock()+ex.READ_WINDOW)):
                    d._check_pairing()
                    d._check_identity(pump,"pump",initial=True)
                    raw,target=d._read(pump,3,2)
                    d.position_excursion=None
                    require(raw in (0,26844) and target==0 and d._read(pump,7,2)==[speed,0])
                    if raw==0:
                        info["arrivalZeroObserved"]=True
                    d._check_identity(valve,"valve",initial=True)
                    current,goal=d._read(valve,1,2)
                    require(0<=current<=8 and goal==8)
                    matched=matched+1 if current==8 else 0
                    delay=ex.POLL_INTERVAL
                    if matched==2:
                        pump.require_quiet()
                        valve.require_quiet()
                        owned()
                        return
            except ex.NoResponse as exc:
                clean_gap(exc,"valve",valve,end,"selectionGaps")
                matched,delay=0,ex.RECHECK_DELAY
        raise ex.ExecutionError(ex.VALVE_TIMEOUT)

    def await_home(pump,valve):
        # One acknowledged HOME. Keep both handles, monitor P8 even if
        # the pump is silent during its optical return. No write path.
        end=d._clock()+service.HOME_WINDOW
        for _ in range(550):
            r.wait(.5)
            require(d._clock()<end)
            owned()
            try:
                with d.read_window(min(end,d._clock()+ex.MONITOR_INTERVAL)):
                    d._check_pairing()
                    d._check_identity(valve,"valve",initial=True)
                    require(d._read(valve,1,2)==[8,8])
                    d._check_identity(pump,"pump",initial=True)
                    pos,target=d._read(pump,3,2)
                    require((0<=pos<=250 or pos==26844) and target in (0,service.HOME_WORD))
                    try:
                        rate,moving=d._read(pump,7,2)
                    except ex.PositionExcursion:
                        hit=d.position_excursion or {}
                        require(pos==hit.get("raw")==26844 and target==hit["targetRaw"])
                        rate,moving=hit["speed"],hit["motion"]
                        d.position_excursion=None
                    require(rate==speed and moving in (0,1))
                    pump.require_quiet()
                    valve.require_quiet()
                    owned()
                    if not moving:
                        require(target==0 and pos in (0,26844))
                        return dict(raw=pos,targetRaw=0,motion=0,speed=rate,valvePort=8,
                                    valveTarget=8,pumpAlarm=0,valveAlarm=0,time=ex.utc_time())
            except ex.NoResponse as exc:
                require(d.position_excursion is None)
                clean_gap(exc,"pump",pump,end,"homeGaps")
        raise ex.ExecutionError(ex.READ_TIMEOUT)

    def verify_waste():
        # The one-way point. From here forward FC03 only, including relapse.
        d.position_excursion=None
        start=d._clock()
        d._comm_context=(8,speed)
        try:
            pt,vt,last=comm083._proof(r,d,info,start,owned,8,speed,None)
        finally:
            d._comm_context=d._comm_gap=None
        require(len(info["rounds"])==6)
        for row in info["rounds"]:
            row.update(time=row["at"],raw=row["positionRaw"],speed=row["speedRaw"],
                       pumpAlarm=row["pump"][-1],valveAlarm=row["valve"][-1])
        stamps=dict(pump=(pt,last["at"]),valve=(vt,last["at"]))
        limit=min(start+6.5,min(pt,vt)+ex.MONITOR_INTERVAL)
        owned()
        require(d._clock()<limit)
        result=dict(receipt,anomaly=deepcopy(hit),volumeConfirmed=False,p1Waste=info)
        result.pop(w.monitoring,None)
        confirmed=result,stamps,limit
        journal(confirmed,owned)
        w.verify_snapshot()
        owned()
        require(d._clock()<limit)
        if w.stamp[0]:
            path=service._file(w.folder,w.id,"reviewed" if info["homeSent"] else "not-sent")
            require(not path.exists() and not path.is_symlink())
            (w.folder/service.PENDING).rename(path)
            w.stamp=(None,w.stamp[1])
            require(path.read_bytes()==w.raw and rc.service_token(w.folder)==w.stamp)
            r.update(autoP8HomeUnconfirmed=False)
        return confirmed

    owned()
    # All data predating this point is eligibility evidence only.
    d.position_excursion=None
    early_zero=False
    try:
        with d.stroke_sessions(),d.client("pump") as pump,d.client("valve") as valve:
            before=[]
            for i in range(3):
                if i==1:
                    r.wait(.08)
                if i==2:
                    # Reserve only when diversion is imminent. No assumed liquid volume.
                    if "inventory" in w.project:
                        projected=w.usage.copy()
                        projected[8]+=w.proof["fromUl"]
                        ex._validate_inventory(w.project["inventory"],{p["id"]:p for p in w.project["ports"]},projected)
                    persist("automatic_p1_waste_intent","P1 persistent 26844. Reserving one P8 selection.",
                            before=before.copy(),original=recent,anomaly=deepcopy(hit))
                row,limit=read_pair(pump,valve,single=True)
                if row["raw"]==0:
                    early_zero=True
                    break
                before.append(row)
            if not early_zero:
                info["before"]=before
                r.update(p1WasteUnconfirmed=True,p1WasteActive=True)
                info["valveCommand"]=write(valve,pump,2,8,limit)
                arrive(pump,valve)
                w.port=8
                h.diverted=w.key
                r.update(valvePort=8)
                row,_=read_pair(pump,valve,single=True)
                info["arrival"]=row
                persist("automatic_p1_waste_selected","Verified P8 after P1. No dose repeated.",
                        valveCommand=info["valveCommand"],arrival=row)
                samples=[row]
                for _ in range(2):
                    if info["arrivalZeroObserved"] or samples[-1]["raw"]==0:
                        break
                    r.wait(.06)
                    row,_=read_pair(pump,valve)
                    samples.append(row)
                if len(samples)==3 and all(a["raw"]==26844 for a in samples):
                    persist("automatic_p1_home_intent","P8 still reports 26844. Reserving one optical return.",
                            samples=samples)
                    AutomaticP8.commit(w,d,speed)
                    w.verify_snapshot()
                    row,limit=read_pair(pump,valve,single=True)
                    if row["raw"]==26844:
                        if "inventory" in w.project:
                            w.usage.update(projected)
                        info["homeSent"]=True
                        info["homeCommand"]=write(pump,valve,4,service.HOME_WORD,limit)
                        info["afterHome"]=await_home(pump,valve)
                    info["atWrite"]=row
                info["p8Checks"]=samples
        if early_zero:
            # Late spontaneous zero, still at P1. No valve action, no HOME.
            receipt["p1RecoveredBeforeSwitch"]=receipt.pop(w.monitoring)
            confirmed=w.six(d,hit,speed,receipt,final_check,owned,d._clock()+2*ex.READ_WINDOW)
            require(confirmed is not None)
            journal(confirmed,owned)
            return confirmed
        return verify_waste()
    except Exception as exc:
        if w.stamp[0] or info["homeSent"]:
            r.update(autoP8HomeUnconfirmed=True)
        r.event("P1 recovery could not be verified. Do not repeat the action.",
                kind="automatic_p1_waste_unconfirmed",errorClass=type(exc).__name__,
                evidence=info,**common)
        raise
    finally:
        d._comm_context=d._comm_gap=None
        if r.status.get("autoP8Homing"):
            r.update(autoP8Homing=False)
