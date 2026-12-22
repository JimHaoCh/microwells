"""History-only projections of saved evidence. No serial access or release API.

A matching recovery receipt proves the original check succeeded at that
time. It was written *before* clearing the latch. Neither the receipt nor
absence of a marker proves the physical state or the volume delivered.
"""
from hashlib import sha256
import re

from run_record import RunRecord, validate_run_id
import manual034
import service_guard
from desktop import resume060 as journal
from desktop import progress070
from desktop.widgets import AMBER, RED, MUTED, TEAL

_require, _same = journal._require, journal._same


def version(source):
    value = source.get("appVersion")
    if type(value) is str and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){2}",value):
        return value
    return ""


def _dir(path):
    return path.is_dir() and not path.is_symlink() and not getattr(path,"is_junction",lambda:False)()


def _store(app):
    record = app.runner.record
    _require(isinstance(record, RunRecord) and not getattr(app,"preview",False)
             and record.directory==app.path.parent.parent and _dir(record.directory)
             and record.runs==record.directory/"runs" and record.marker==record.directory/"interrupted.run")
    return record


def lock_state(app):
    """Live local software interlock only, completely independent of selected row."""
    try:
        record = _store(app)
        status = app.status
        if status.get("recoveryRequired") is True:
            return "held"
        for name in ("interrupted.run", manual034.PENDING, manual034.PUMP_PENDING, service_guard.PENDING):
            try:
                (record.directory/name).lstat()
            except FileNotFoundError:
                continue
            return "held"  # includes partial, linked and malformed markers
        if (status.get("recoveryRequired") is False and not status.get("storageError")
                and status.get("state") in ("idle","completed","stopped","fault")):
            return "clear"
    except journal._BAD:
        pass
    return "unknown"


def lock_text(T, state):
    if state=="held":
        return T("目前本機控制   ·   已鎖定，請先檢查與復原",
                 "Local control now   ·   Locked. Open Check & recovery."),RED
    if state=="clear":
        return T("目前本機控制   ·   未見待核對鎖定，實際機況請另行確認",
                 "Local control now   ·   No pending lock detected. Verify physical state separately."),TEAL
    return T("目前本機控制   ·   鎖定狀態待查，無法由歷史紀錄推定",
             "Local control now   ·   Lock status unknown. Run history cannot establish it."),AMBER


def _native(record, rid):
    """Small, read-only local files. Never use exported or cached recoveryEvents."""
    validate_run_id(rid)
    _require(_dir(record.runs))
    def read(ext, limit):
        return journal._read(record.runs/(rid+ext),limit)
    saved = read(".snapshot.json",3*1024*1024)
    _require(read(".snapshot.sha256",64)==sha256(saved).hexdigest().encode())
    snapshot = journal._parse(saved)
    _require(snapshot["runId"]==rid and snapshot["format"]=="microwell-run-archive"
             and snapshot["mode"]=="hardware-position-derived" and not snapshot.get("offlinePreview")
             and snapshot["version"]==1 and type(snapshot["version"]) is int and version(snapshot))
    return snapshot, read


def _interrupted(record, rid, snapshot, read):
    """Older versions had no interrupted log seal. Check all complete journal
    lines and the terminal event, but never promote it to a completed archive.
    """
    _require(not (record.runs/(rid+".manifest.json")).exists()
             and not (record.runs/(rid+".manifest.json")).is_symlink())
    if version(snapshot) in ("0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0"):
        view=progress070.inspect(record,rid)
        _require(view["sealed"] and _same(view["original"],snapshot["projectSnapshot"])
                 and view["started"]==snapshot["startedAt"])
        return view["summary"]
    _require(re.fullmatch(r"0\.(?:5\.2|6\.(?:[0-9]|10))",version(snapshot)))
    buf=read(".jsonl",4*1024*1024)
    _require(buf.endswith(b"\n") and buf.count(b"\n")<=20000)
    events=buf.splitlines(keepends=True)
    for i,line in enumerate(events):
        entry=journal._parse(line)
        if i+1<len(events):
            _require(not entry.get("interrupted") and not entry.get("summary"))
    _require(entry.get("interrupted") is True)
    return entry["summary"]


def _recovery(record, rid, snapshot, read, summary):
    """A display-only positive result requires an intact, matching final receipt.
    A later failed attempt always supersedes any preceding success.
    """
    _require(summary["state"] in ("stopped","fault"))
    previous=journal._stamp(summary["endedAt"])
    _require(previous>=journal._stamp(snapshot["startedAt"]))
    source=snapshot["projectSnapshot"]["hardware"]
    connection={k:source[k] for k in ("pump","valve","usbPairing") if k in source}
    _require(all(type(connection[k]) is dict and connection[k] for k in ("pump","valve")))
    raw=read(".recovery.jsonl",1024*1024)
    _require(raw.endswith(b"\n") and raw.count(b"\n")<=1024)
    for line in raw.splitlines(keepends=True):
        wrapper=journal._parse(line)
        event=wrapper["entry"]
        _require(set(wrapper)=={"entry","sha256"} and event["runId"]==rid
                 and wrapper["sha256"]==sha256(journal.encoded(event)).hexdigest())
        instant=journal._stamp(event["time"])
        _require(instant>=previous)
        previous=instant
    automatic = "verification" in event and event["verification"]=="startup-readonly-6"
    if automatic:
        from desktop import startup081
        import outcome080
        _require(raw.count(b"\n")==1 and version(snapshot) in ("0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0")
                 and outcome080.classify(snapshot["projectSnapshot"],summary)==outcome080.ENDED
                 and startup081.valid_receipt(event,summary,snapshot["deviceIdentities"]))
    _require(event["kind"]=="recovery_verified" and (automatic or event["operatorConfirmed"] is True)
             and event["originalAvailable"] is True and event["connectionChanged"] is False
             and event["wiring"] in ("shared","isolated") and _same(event["connection"],connection)
             and journal._zero(event["pumpPositionUl"]) and type(event["valvePort"]) is int
             and 0<=event["valvePort"]<=8)
    result = instant.astimezone().strftime("%Y-%m-%d %H:%M:%S"), event["valvePort"]
    return result+("startup",) if automatic else result


def local_review(app, row):
    """Only call for the selected row. The return value is never serialized.
    Cache, import and hardware summary JSON cannot independently confer a pass.
    """
    release=None
    report=None
    ver=""
    try:
        _require(row.get("origin") in ("history","disk") and row.get("mode")=="hardware"
                 and not row.get("offlinePreview") and row.get("archiveState")!="unavailable")
        record=_store(app)
        rid=row["id"]
        saved,read=_native(record,rid)
        _require(not row.get("startedAt") or row["startedAt"]==saved["startedAt"])
        ver=version(saved)
        _require(row.get("status")!="completed" and
                 not (record.runs/(rid+".manifest.json")).exists())
        result=_interrupted(record,rid,saved,read)
        _require(result["state"] in ("fault","stopped") and
                 (not row.get("endedAt") or row["endedAt"]==result["endedAt"])
                 and row.get("status") in (result["state"],"unknown","interrupted")
                 and journal._stamp(result["endedAt"])>=journal._stamp(saved["startedAt"]))
        report=result
        release=_recovery(record,rid,saved,read,report)
    except journal._BAD:
        pass
    return ver,report if isinstance(report,dict) else None,release


def recovery_text(T, receipt):
    if receipt is not None:
        stamp,port=receipt[:2]
        if receipt[2:]==("startup",):
            return T(f"啟動唯讀核對 6／6  ·  {stamp}  P{port} 回零，已自動核對",
                     f"Automatic startup checks 6/6  ·  {stamp}  P{port} at zero"),TEAL
        return T(f"該次復原   ·   {stamp}  核對通過，P{port}，柱塞回讀 0 µL",
                 f"Recovery check   ·   Passed on {stamp} at P{port}, piston reading 0 µL"),TEAL
    return T("該次復原   ·   無可核實的通過紀錄",
             "Recovery check   ·   No verified pass available"),MUTED


def transfer_text(T,row):
    if row.get("status") not in ("fault","interrupted","stopped"):
        return ""
    port=row.get("interruptedPort")
    route=f"P{port} " if type(port) is int and 1<=port<=8 else ""
    if row.get("interruptedMotion")=="aspirate":
        return T(route+"實際抽液量未確認，請勿依差值補抽。",
                 route+"Actual draw unconfirmed. Do not top up based on the estimate.")
    if row.get("positionAnomaly") or row.get("interruptedMotion")=="dispense":
        return T(route+"實際輸送量未確認，請勿依差值補液。",
                 route+"Actual delivery unconfirmed. Do not compensate based on the estimate.")
    return ""
