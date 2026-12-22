"""Read-only projection of stroke receipts; human-reviewed drafts, never commands.

An intent is not a receipt. A device review releases the hardware only.
A separate, affirmative decision on the interrupted transfer is required
before making an independent workflow with the remaining steps.
"""
from copy import deepcopy
from hashlib import sha256
import json

import executor, manual034, service_guard
from run_record import encoded, validate_run_id, write_new, manual_epoch
from desktop import model, quick070, rc_steps, rc_recover as rc, resume060 as handoff

_require = handoff._require
_same = handoff._same
_read = handoff._read
_parse = handoff._parse


def latest(record):
    p=max(record.runs.glob("*.snapshot.json"),
          key=lambda f:(f.stat().st_mtime_ns, f.name),default=None)
    return p.name.split(".",1)[0] if p is not None else None


def _file(record, rid, suffix):
    validate_run_id(rid)
    target = record.runs/(rid+suffix)
    _require(not record.runs.is_symlink() and not target.is_symlink())
    return target


def _check(path, key, limit):
    wrapper = _parse(_read(path,limit))
    _require(set(wrapper)=={key,"sha256"} and
             sha256(encoded(wrapper[key])).hexdigest()==wrapper["sha256"])
    return wrapper[key]


def _rows(project, events):
    # Include wait/confirmation steps in order. Selection intents and partial
    # writes must never promote an unverified transfer to a completed one.
    steps=project["steps"]
    actions=model.plan(project)["actions"]
    rows=[]
    by_step={s["id"]:idx for idx,s in enumerate(steps)}
    planned=[ac for ac in actions if ac["type"] in ("aspirate","dispense")]
    ordinal=0
    for ac in actions:
        if ac["type"]=="select":
            continue
        action=ac["type"]
        if action in ("aspirate","dispense"):
            ordinal+=1
        rows.append(dict(step=by_step[ac["stepId"]]+1, stepId=ac["stepId"], phase=ac["phase"],
                         index=ordinal if action in ("aspirate","dispense") else None, direction=action,
                         port=ac["portId"], nominal=ac.get("volumeUl"), rate=ac.get("flowUlMin"),
                         state="future", actual=None))
    physical=[r for r in rows if r["index"] is not None]
    nonmotion={r["stepId"]:r for r in rows if r["index"] is None}
    verified,completed,pos=0,0,0
    intent=adjustment=None
    roles={p["id"]:p["role"] for p in project["ports"]}
    used={p:0 for p in range(1,9)}
    for e in events:
        kind=e.get("kind")
        if kind=="motion_intent" and e.get("motion") in ("aspirate","dispense"):
            _require(intent is None and verified<len(planned) and completed<len(steps))
            a,r=planned[verified],physical[verified]
            _require(e["stepId"]==steps[completed]["id"]==a["stepId"] and e["phase"]==a["phase"]
                and e["motion"]==a["type"] and e["portId"]==e["valvePort"]==a["portId"]
                and e["pumpPositionUl"]==pos and e["requestedRateUlMin"]==a["flowUlMin"]
                and e["requestedTargetUl"]==a["pistonToUl"])
            r.update(state="pending",start=pos,requested=e["requestedTargetUl"])
            intent=e
        elif kind=="draw_reconciled":
            _require(intent and intent["motion"]=="aspirate" and not adjustment)
            adjustment=e["evidence"]
            handoff._warning(adjustment,verified+1,intent,e,
                           executor.endpoint066.tolerance(project["hardware"]),
                           project["hardware"]["usableCapacityUl"])
        elif kind=="stroke_verified":
            _require(intent and verified<len(physical))
            r=physical[verified]
            actual=adjustment["finalUl"] if adjustment else r["requested"]
            _require(e["stepId"]==r["stepId"] and e["phase"]==r["phase"] and
                     e["direction"]==r["direction"] and e["strokeIndex"]==verified+1
                     and e["portId"]==r["port"] and e["flowUlMin"]==r["rate"]
                     and e["requestedUl"]==r["requested"] and e["fromUl"]==pos
                     and e["positionUl"]==actual and type(e["positionUl"]) is int
                     and 0<=actual<=250 and type(e["reviewedZero"]) is bool)
            if r["direction"]=="aspirate":
                used[r["port"]]+=actual
            elif roles[r["port"]]=="waste":
                used[r["port"]]+=pos
            r.update(state="verified",actual=actual,reviewed=e["reviewedZero"])
            if e.get("commReviewed") is True or e.get("volumeConfirmed") is False:
                # The position receipt is valid for the schedule, not a liquid measurement.
                r["volumeUnverified"] = True
            pos=actual
            verified+=1
            intent=adjustment=None
        elif kind=="step_completed":
            _require(completed<len(steps) and steps[completed]["id"]==e["stepId"] and not intent
                     and not pos and (verified==len(physical) or physical[verified]["step"]>completed+1))
            if e["stepId"] in nonmotion:
                nonmotion[e["stepId"]]["state"]="verified"
            completed+=1
    if completed<len(steps):
        sid=steps[completed]["id"]
        if sid in nonmotion and events and events[-1].get("summary",{}).get("stepId")==sid:
            nonmotion[sid]["state"]="pending"
    return rows,completed,used


def inspect(record,rid):
    """Read the journal even if a crash left no terminal receipt.
    A torn *last* line is visible as missing evidence, never selectable.
    """
    path=lambda ext:_file(record,rid,ext)
    raw=_read(path(".snapshot.json"),3*1024*1024)
    snap_sha=sha256(raw).hexdigest()
    _require(_read(path(".snapshot.sha256"),64)==snap_sha.encode())
    snapshot=_parse(raw)
    _require(snapshot["appVersion"] in ("0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0") and snapshot["runId"]==rid
             and snapshot["format"]=="microwell-run-archive"
             and snapshot["mode"]=="hardware-position-derived" and snapshot["version"]==1)
    project=snapshot["projectSnapshot"]
    buf=_read(path(".jsonl"),32*1024*1024)
    _require(buf.count(b"\n")<=70000)
    events=[_parse(line) for line in buf.splitlines(keepends=True) if line.endswith(b"\n")]
    rows,complete,used=_rows(project,events)
    last=events[-1] if events else {}
    s=last.get("summary",{})
    log_hash=sha256(buf).hexdigest()
    proof=dict(runId=rid,eventCount=len(events),snapshotSHA256=snap_sha,eventsSHA256=log_hash)
    sealed=False
    epoch=manual=None
    complete_seal=False
    if path(".progress.json").exists():
        stamp=_check(path(".progress.json"),"progress",2048)
        epoch=stamp["serviceEpoch"]
        manual=stamp["manualEpoch"]
        _require(_same(stamp,dict(proof,serviceEpoch=epoch,manualEpoch=manual)) and buf.endswith(b"\n") and
                 not path(".manifest.json").exists() and last.get("interrupted") is True
                 and s.get("state") in ("fault","stopped"))
        sealed=True
    elif path(".manifest.json").exists():
        _require(_same(_parse(_read(path(".manifest.json"),2048)),proof)
                 and buf.endswith(b"\n") and s.get("state")=="completed" and complete==len(project["steps"]))
        complete_seal=True
    pending=next((i for i,r in enumerate(rows) if r["state"]=="pending"),None)
    if not sealed and not complete_seal:
        for row in rows:
            if row["state"]!="verified":
                row["state"]="unknown"
    return dict(id=rid, appVersion=snapshot["appVersion"], original=project, rows=rows, completed=complete, pending=pending,
                used=used, summary=s, proof=proof, sealed=sealed, epoch=epoch, manual=manual,
                completedSeal=complete_seal,
                first=events[0] if events else {}, identities=snapshot.get("deviceIdentities"),
                ack=snapshot["acknowledgements"], started=snapshot["startedAt"])


def valid_epoch(record,view):
    return (view["sealed"] and latest(record)==view["id"]
            and manual_epoch(record.directory)==view["manual"]
            and rc.service_token(record.directory)==(None,view["epoch"]))


def verify_boundary(record,rid,snapshot_sha,log_sha):
    view=inspect(record,rid)
    _require(valid_epoch(record,view) and view["proof"]["snapshotSHA256"]==snapshot_sha
             and view["proof"]["eventsSHA256"]==log_sha)


def _confirmed(record,view,current,wiring):
    """Strictly display-only until the old machine latch has been released."""
    rid,project,s=view["id"],view["original"],view["summary"]
    _require(wiring=="isolated" and valid_epoch(record,view)
             and view["pending"] is not None and view["first"].get("x1Verified") is True
             and rc_steps.mapped(project) and all(a["type"]!="prime" for a in project["steps"]))
    hw=project["hardware"]
    executor._x1_profile(hw,review=True)
    _require(view["identities"]=={"pump":list(executor.X1_PUMP),"valve":list(manual034.TYPE_ONE)})
    live=deepcopy(current)
    live["hardware"].setdefault("usbPairing",hw["usbPairing"])
    _require(handoff.unchanged(project,live))
    a=view["rows"][view["pending"]]
    role=next((r["role"] for r in project["ports"] if r["id"]==a["port"]),None)
    _require(a["direction"]=="dispense" and
             ((a["port"]==1 and role=="chip" and a["phase"] in ("delivery","chip_rinse")) or
              (a["port"]==8 and role=="waste" and a["phase"] in ("wash","conditioning"))) and a["step"]==view["completed"]+1
             and a["index"]==s["strokeIndex"] and a["stepId"]==s["stepId"]
             and s["phase"]==a["phase"] and s["interruptedPort"]==a["port"]==s["valvePort"]
             and a["rate"]==s["requestedRateUlMin"] and s["state"]=="fault"
             and s["positionAnomaly"]["raw"]==26844 and a["start"]>0)
    historic=dict(s,runId=rid,recoveryRequired=True,mode="hardware-position-derived")
    _require(quick070.level(historic)==quick070.REVIEW)
    tr=lambda zh,en:en
    folder=record.directory
    _require(rc._markers(folder,tr)==(None,None,None)
             and rc.service_token(folder)==(None,view["epoch"]))
    service_guard.require_clear(folder,tr)
    path=_file(record,rid,".recovery.jsonl")
    _require(path.stat().st_size<=1024*1024)
    recovery=record._read_recovery(rid)
    _require(not recovery.get("recoveryEventsDamaged") and len(recovery["recoveryEvents"])==1)
    row=recovery["recoveryEvents"][0]
    _require(row["kind"]=="recovery_verified" and row["operatorConfirmed"] is True
             and row["originalAvailable"] is True and row["connectionChanged"] is False
             and row["wiring"]=="isolated" and row["valvePort"]==a["port"]
             and handoff._zero(row["pumpPositionUl"])
             and _same(row["connection"],executor.connection_details(hw))
             and handoff._stamp(row["time"])>=handoff._stamp(s["endedAt"]))
    return a


def _remaining(view,a):
    # Only after independent operator acceptance of this one outflow.
    # Trim previously verified cycles and the human-reviewed cycle, not a
    # whole multi-cycle wash. Never manufacture an isolated dispense.
    draft=deepcopy(view["original"])
    steps=draft["steps"][view["completed"]:]
    step=steps[0]
    cycles=sum(r["step"]==a["step"] and r["direction"]=="dispense" and r["phase"]==a["phase"]
               for r in view["rows"][:view["pending"]+1])
    if step["type"] in ("wash","chip_rinse"):
        step["cycles"]-=cycles
        _require(step["cycles"]>=0)
        if not step["cycles"]:
            steps=steps[1:]
    elif step["type"]=="infuse" and a["phase"]=="conditioning":
        step["conditioningCycles"]-=cycles
        _require(step["conditioningCycles"]>=0)
        if not step["conditioningCycles"]:
            step["conditioningUl"]=0
    else:
        _require(step["type"]=="infuse" and a["phase"]=="delivery" and cycles==1)
        steps=steps[1:]
    draft["steps"]=steps
    used=dict(view["used"])
    if a["port"]==8:
        used[8]+=a["start"]
    for port in draft["ports"]:
        row=draft.get("inventory",{}).get(str(port["id"]))
        if row and row["availableUl"] is not None:
            _require(row["name"]==port["name"] and row["role"]==port["role"])
            row["availableUl"]-=used[port["id"]]
            _require(row["availableUl"]>=0)
    draft["name"]=("["+view["id"][:8]+"] "+draft["name"])[:120].rstrip()
    model.serialize(draft,allow_empty=True)
    if steps:
        executor.validate_project(draft,view["ack"])
    return draft


def propose(record,view,current,wiring):
    """Proposal is in memory only. Never serialize an unapproved candidate."""
    try:
        a=_confirmed(record,view,current,wiring)
        return _remaining(view,a)
    except handoff._BAD:
        return None


def _decision(record,view,draft):
    path=_file(record,view["id"],".review070.json")
    if not path.exists():
        return None
    approved=_check(path,"decision",4*1024*1024)
    _require(_same(approved["proof"],view["proof"]) and _same(approved["draft"],draft)
             and approved["verifiedByOperator"] is True and approved["noMovement"] is True
             and approved["stroke"]==view["summary"]["strokeIndex"] and
             approved["port"]==view["summary"]["valvePort"]
             and handoff._stamp(approved["at"])>=handoff._stamp(view["summary"]["endedAt"]))
    return approved


def reviewed(record,view,draft):
    return draft is not None and _decision(record,view,draft) is not None


def approve(runner,previous,current,wiring,*,observed=False,operator="",load_only=False):
    """Recheck all local evidence under the interprocess control lock.
    Only write a distinct decision file, not the log or a hardware marker.
    """
    _require(observed is True)
    with runner.lock:
        runner._require_inactive()
        _require(not runner.status.get("recoveryRequired"))
        runner._acquire()
        try:
            record=runner.record
            fresh=inspect(record,previous["id"])
            _require(_same(fresh,previous))
            stroke=_confirmed(record,fresh,current,wiring)
            draft=_remaining(fresh,stroke)
            prior=_decision(record,fresh,draft)
            _require(load_only is (prior is not None))
            if not prior:
                decision=dict(at=executor.utc_time(),operator=operator[:64],proof=fresh["proof"],
                           stroke=stroke["index"],port=stroke["port"],noMovement=True,
                           verifiedByOperator=True,measurement="unconfirmed_by_software",
                           outcome="waste_discharge" if stroke["port"]==8 else "chip_delivery",
                           draft=draft)
                path=_file(record,previous["id"],".review070.json")
                write_new(path,encoded(dict(decision=decision,sha256=sha256(encoded(decision)).hexdigest())))
                _require(_same(_decision(record,fresh,draft),decision))
            return deepcopy(draft)
        finally:
            runner._release()
