"""Explicit, review-only import of selected v0.2.1 and native JSON exports.

No profile scraping, device writes, workflow replacement or recovery changes.
Keep the submitted hardware summaries distinct from verified local archives.
"""
from datetime import datetime
from math import isfinite
import re
from tkinter import messagebox

from run_record import validate_run_id


def _check(condition):
    if not condition:
        raise ValueError("Invalid legacy export")


def _text(value, limit, required=False):
    _check(isinstance(value, str) and len(value.encode("utf-16-le")) <= 2 * limit
           and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", value)
           and (not required or value.strip()))
    return value


def _date(value):
    when = datetime.fromisoformat(_text(value, 48, True))
    _check(when.tzinfo is not None and 1900 <= when.year <= 9998)
    when.astimezone()
    return value


def _amount(n):
    if n is not None:
        _check(type(n) in (int, float) and isfinite(n) and n >= 0)
    return n


def _event(event):
    _check(isinstance(event, dict))
    stamp = event.get("at")
    seconds = event.get("seconds")
    out = dict(message=_text(event.get("message"), 4096),
               at=_date(stamp) if stamp else "",
               seconds=_amount(seconds))
    for key in ("kind", "stepId", "actionId", "actionType", "label"):
        if event.get(key) is not None:
            out[key] = _text(event[key], 192)
    for key in ("portId", "sourcePort", "volumeUl", "flowUlMin", "primeIndex", "primeCount",
                "primeDischargedUl", "pulseIndex", "commandedVolumeUl", "elapsedCycleSeconds", "latenessSeconds"):
        if event.get(key) is not None:
            out[key] = _amount(event[key])
            if key in ("portId", "sourcePort"):
                _check(type(out[key]) is int and 1 <= out[key] <= 8)
    return out


def _summary(data):
    r = data["record"]
    _check(isinstance(r, dict) and r["mode"] == "hardware")
    events = r["events"]
    _check(isinstance(events, list) and len(events) <= 1000)
    recent = [_event(item) for item in events]
    statuses = ("completed", "stopped", "interrupted", "fault")
    if data["format"] == "microwell-desktop-history" and r["mode"] == "hardware":
        statuses += ("unknown",)
    _check(r["task"] in ("protocol", "prime")
           and r["status"] in statuses
           and type(r["steps"]) is int and 0 <= r["steps"] <= 500 and type(r["truncated"]) is bool)
    validate_run_id(r["id"])
    meta = r.get("experiment", {})
    _check(isinstance(meta, dict))
    out = dict(id=_text(r["id"], 128, True), mode=r["mode"], task=r["task"], status=r["status"],
               name=_text(r["name"], 120), at=_date(r["at"]), steps=r["steps"],
               error=_text(r.get("error", ""), 4096), route=_text(r.get("route", ""), 256),
               truncated=r["truncated"], events=recent,
               archiveState="unverified",
               experiment={k: _text(meta.get(k, ""), 500 if k == "notes" else 64)
                           for k in ("id", "chipId", "operator", "notes")})
    started = r.get("startedAt")
    ended = r.get("endedAt") or r.get("completedAt") or r.get("interruptedAt")
    out["startedAt"] = _date(started) if started else None
    out["endedAt"] = _date(ended) if ended else None
    for key in ("seconds", "formal", "displacement", "primeTotal", "primeStroke", "primeRate", "discharged"):
        out[key] = _amount(r.get(key))
    return out


def _observations(data):
    from desktop.tools import validate_acceptance
    source = data["records"]
    _check(isinstance(source, list) and 0 < len(source) <= 2000)
    out, ids = [], set()
    for record in source:
        _check(isinstance(record, dict))
        validate_acceptance(record)
        item = {k: record[k] for k in ("kind", "outcome", "observed", "experimentId", "chipId", "operator", "notes")}
        item["id"] = _text(record["id"], 128, True)
        _check(item["id"] not in ids)
        ids.add(item["id"])
        item["at"] = _date(record["at"])
        hw = record["hardware"]
        _check(type(hw["paired"]) is bool)
        item["hardware"] = {"paired": hw["paired"]}
        for role in ("pump", "valve"):
            d = hw[role]
            _check(type(d["baudrate"]) is int)
            endpoint = {k: d[k] for k in ("port", "address", "baudrate", "model")}
            for k in ("serial", "location", "hardwareId"):
                endpoint[k] = _text(d[k], 1024) if d.get(k) is not None else None
            for k in ("vid", "pid"):
                _check(d.get(k) is None or type(d[k]) is int and 0 <= d[k] <= 65535)
                endpoint[k] = d.get(k)
            item["hardware"][role] = endpoint
        if item["outcome"] != "pending":
            keys = {"connection": ("pumpLink", "valveLink"), "position": ("positionUl", "valvePort"),
                    "stop": ("softwareMs", "physicalMs")}
            for key in keys[item["kind"]]:
                item[key] = record[key]
        out.append(item)
    return out


def import_extra(app, data):
    """Handle supported non-protocol exports. Unrecognized formats use normal project import."""
    kind = data.get("format") if isinstance(data, dict) else None
    if kind not in ("microwell-browser-history", "microwell-desktop-history",
                    "microwell-simulation-log", "microwell-acceptance"):
        return False
    T = app.T
    def non_live(row):
        return isinstance(row, dict) and (row.get("offlinePreview")
                                          or row.get("mode") == "simulation")
    # Older rehearsal exports can label the inner record as hardware.
    rows = data.get("records")
    if (kind == "microwell-simulation-log" or non_live(data) or non_live(data.get("record"))
            or (kind == "microwell-acceptance" and isinstance(rows, list)
                and any(non_live(row) for row in rows))):
        app.notify(T("僅可匯入實機紀錄，原有資料未變更。", "Only hardware records can be imported. No changes made."))
        return True
    acceptance = kind == "microwell-acceptance"
    field = "acceptance" if acceptance else "legacyHistory"
    try:
        _check(type(data["version"]) is int and data["version"] == 1)
        rows = _observations(data) if acceptance else [_summary(data)]
    except (AttributeError, LookupError, TypeError, ValueError, OverflowError, OSError, RecursionError) as exc:
        raise ValueError(T("匯入紀錄的格式或內容不符，請核對紀錄並重新匯出。",
                           "Invalid record. Export a completed or stopped run, or check the test records.")) from exc
    if app.busy():
        raise ValueError(T("執行中無法匯入紀錄。", "Wait until the current operation finishes."))
    current = app.data.get(field, [])
    known = {(r.get("mode"), r["id"]) for r in current}
    if not acceptance:
        known.update((r["mode"], r["id"]) for r in app.data.get("history", []))
    fresh = [r for r in rows if (r.get("mode"), r["id"]) not in known]
    if not fresh:
        app.notify(T("已有相同編號的紀錄，未覆蓋。", "These record IDs already exist. No changes made."))
        return True
    if len(current) + len(fresh) > (2000 if acceptance else 30):
        raise ValueError(T("匯入紀錄超過容量，未覆蓋原有資料。", "Import exceeds the record limit. Existing data kept."))
    if acceptance:
        message = T(f"新增 {len(fresh)} 筆人工驗收紀錄，略過 {len(rows)-len(fresh)} 筆重複編號？",
                    f"Add {len(fresh)} manual observations and skip {len(rows)-len(fresh)} duplicate IDs?")
    else:
        r = fresh[0]
        source = T("實機紀錄，未驗證", "Unverified hardware record")
        message = f"{source}   ·   {r['name']}\n{r['at']}\n" + T(
            f"匯入摘要與 {len(r['events'])} 筆事件？每筆最多保留最近 1,000 個事件。",
            f"Import this summary and {len(r['events'])} events? Only the last 1,000 events are retained.")
    message += "\n" + T("目前流程、設備設定與中斷鎖定皆不會變更。", "Workflow, hardware settings and recovery state will not change.")
    if not messagebox.askyesno(T("匯入紀錄", "Import records"), message, parent=app.root) or app.busy():
        return True
    existed = field in app.data
    app.data[field] = current + fresh
    saved = False
    try:
        saved = app.persist()
    finally:
        if not saved:
            if existed:
                app.data[field] = current
            else:
                app.data.pop(field, None)
    if saved:
        app.go("acceptance" if acceptance else "history")
        app.notify(T("已匯入紀錄。", "Records imported."))
    return True
