"""Diagnostic only. Never supply a new live position, motion, dose or release decision."""
from datetime import datetime, timezone

from zero064 import _word, _time, _reading


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _prior(s):
    r = s.get("postStopReadback")
    return (s.get("stopAcknowledged") is True and type(r) is dict
            and r.get("reportedStopped") is True and _word(r.get("samples"), 2, 2)
            and _word(r.get("pumpMotion"), 0, 0) and not r.get("error"))


class Mismatch(Exception):
    pass


def observe(driver, s, guard, pause, window, freshness):
    """Two agreeing pairs after STOP. No retry on any further fault.

    Use pump FC03 word counts 3 and 1 exclusively. A delayed reply to a
    missing 2-word position/motion or 5-word ID request cannot match them.
    Split identity checks include the original model, firmware and alarm.
    Both ports remain exclusive and reject queued bytes throughout.
    """
    tx = s.get("faultTransaction") or {}
    if not (s.get("faultDevice") == "pump" and s.get("interruptedMotion") in ("aspirate", "dispense")
            and tx.get("function") == 3 and tx.get("noReply") is True
            and (tx.get("register"), tx.get("count")) in ((3,2), (7,2), (27,5))):
        return {}
    port, target = s.get("interruptedPort"), s.get("requestedTargetUl")
    report = dict(state="unavailable", samples=0, time=_utc(), port=port, readings=[], target=target)
    status = dict(postStopPosition=report)
    if not (_prior(s) and _word(port, 1, 8) and _word(target, 0, 250)):
        return status
    start = driver._clock()
    end = start + window
    due = min(end, start+freshness)
    report.update(state="incomplete", budgetMs=round(1000*window, 3))
    previous, driver._cancel = driver._cancel, guard
    try:
        with driver.read_window(end), driver.stroke_sessions():
            for i in range(2):
                if i:
                    if driver._clock()+.06 >= due:
                        raise TimeoutError("Post-STOP observation expired.")
                    pause(.06)
                row = report["last"] = {}
                with driver.read_window(due):
                    with driver.client("pump") as bus:
                        def one(reg):
                            return driver._read(bus, reg, 1)[0]
                        identity = (*driver._read(bus, 27, 3), one(30), one(31))
                        if identity != driver._identity["pump"] or identity[-1]:
                            raise Mismatch("Pump identity changed or alarm reported.")
                        row["raw"] = one(3)
                        stamp = driver._clock()
                        row["pumpAt"] = _utc()
                        row["targetRaw"] = one(4)
                        row["motion"] = one(8)
                        if (row["motion"] != 0 or not _word(row["raw"], 0, 250)
                                or row["targetRaw"] != target
                                or (i and row["raw"] != report["readings"][0]["raw"])):
                            raise Mismatch("Post-STOP pump readings disagree.")
                    with driver.client("valve") as bus:
                        driver._check_identity(bus, "valve")
                        row["valvePort"], row["valveTarget"] = driver._read(bus, 1, 2)
                        row["valveAt"] = _utc()
                        if not row["valvePort"] == row["valveTarget"] == port:
                            raise Mismatch("Post-STOP valve readings disagree.")
                    driver._check_pairing()
                    for role in ("pump","valve"):
                        with driver.client(role) as bus:
                            bus.require_quiet()
                    if guard:
                        guard()
                report["readings"].append(row.copy())
                report["samples"] += 1
                due = min(end, stamp+freshness)
        if driver._clock() >= due:
            raise TimeoutError("Post-STOP observation expired.")
        report["state"] = "observed"
    except Exception as issue:
        report.update(error=str(issue)[:512], errorClass=type(issue).__name__,
                      state="mismatch" if isinstance(issue, Mismatch) else "incomplete")
        status["postStopWarning"] = "moving" if report.get("last",{}).get("motion") == 1 else "unknown"
    finally:
        driver._cancel = previous
    report["elapsedMs"] = round((driver._clock()-start)*1000, 3)
    return status


def restore(summary, result):
    """Sanitize history. A corrupt or contradictory record cannot imply new stop evidence."""
    item = summary.get("postStopPosition")
    if not isinstance(item, dict):
        return
    last = _reading(item.get("last"))
    state = item.get("state")
    if last.get("motion") == 1 or summary.get("postStopWarning") == "moving":
        result["postStopWarning"] = "moving"
    elif state != "unavailable" or summary.get("postStopWarning") == "unknown":
        result["postStopWarning"] = "unknown"
    n, port, target = item.get("samples"), item.get("port"), item.get("target")
    rows = item.get("readings")
    if not (state in ("observed","unavailable","mismatch","incomplete") and _word(n,0,2)
            and _word(port,1,8) and _word(target,0,250) and _time(item.get("time"))
            and type(rows) is list and len(rows) == n):
        return
    clean = dict(state=state, samples=n, port=port, target=target, time=item["time"],
                 readings=[_reading(r) for r in rows])
    if "last" in item:
        clean["last"] = last
    for k in ("error","errorClass"):
        if type(item.get(k)) is str and len(item[k]) <= 512:
            clean[k] = item[k]
    for k in ("elapsedMs","budgetMs"):
        if type(item.get(k)) in (int,float) and 0 <= item[k] <= 1e9:
            clean[k] = item[k]
    if state == "observed":
        if not (n == 2 and _prior(summary) and not summary.get("postStopWarning")
                and _word(summary.get("interruptedPort"),port,port)
                and _word(summary.get("requestedTargetUl"),target,target)
                and summary.get("interruptedMotion") in ("aspirate","dispense")
                and last == clean["readings"][-1] and _word(last.get("raw"),0,250)
                and "error" not in item and "errorClass" not in item
                and 0 <= clean.get("elapsedMs",-1) <= clean.get("budgetMs",-1) <= 750):
            return
        for row in clean["readings"]:
            if not (row.get("motion") == 0 and row.get("raw") == last["raw"]
                    and row.get("targetRaw") == target and "pumpAt" in row and "valveAt" in row
                    and row.get("valvePort") == row.get("valveTarget") == port):
                return
        result.pop("postStopWarning", None)
    elif state == "unavailable" and (n or last):
        return
    result["postStopPosition"] = clean
