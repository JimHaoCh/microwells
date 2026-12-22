"""Review-only run history. Untrusted imports never configure or command a device."""
import csv
from datetime import datetime, timezone
import json
import re
from tkinter import filedialog

import endpoint066
import poststop066
import zero064
from desktop import storage, position063, verify064, responsive061, history071
from desktop.widgets import tk, ttk, card, label, button, row, entry, combo, fmt, MUTED, TEAL, AMBER, RED, FONT
from run_record import validate_run_id

_LIMIT = 30
_EVENTS = 1000
_FIELDS = ("id", "mode", "task", "status", "name", "at", "seconds", "steps", "formal",
           "displacement", "route", "primeTotal", "primeStroke", "primeRate", "discharged", "chipRinse")
_HEADER = ("run_id", "mode", "task", "status", "protocol", "recorded_utc", "elapsed_s",
           "steps_planned", "new_reagent_estimate_uL", "displacement_estimate_uL", "prime_route",
           "prime_planned_uL", "prime_stroke_limit_uL", "prime_rate_uL_min", "prime_completed_strokes_uL", "chip_rinse_confirmed_strokes_uL",
           "events_kept", "events_truncated", "error", "experiment_id", "chip_id", "operator",
           "experiment_notes", "archive_state", "started_utc", "ended_utc")
_EVENT = ("at", "seconds", "kind", "stepId", "actionId", "actionType", "portId", "sourcePort",
          "volumeUl", "flowUlMin", "primeIndex", "primeCount", "primeDischargedUl", "pulseIndex",
          "commandedVolumeUl", "elapsedCycleSeconds", "latenessSeconds", "message", "label")
_EVENT_HEADER = ("event_utc", "event_elapsed_s", "event_kind", "step_id", "action_id", "action_type",
                 "port", "source_port", "action_uL", "flow_uL_min", "prime_index", "prime_count",
                 "prime_cumulative_strokes_uL", "pulse_index", "commanded_uL", "cycle_s",
                 "lateness_s", "message", "checkpoint_label")


def _time(value):
    try:
        return datetime.fromisoformat(str(value)).astimezone(timezone.utc)
    except (ValueError, OSError, OverflowError):
        return datetime(1970, 1, 1, tzinfo=timezone.utc)


def _summary(record):
    snap = record.get("projectSnapshot") or {}
    exp = record.get("experiment") or snap.get("experiment") or {}
    steps = snap.get("steps") or []
    prime = steps[0] if steps and steps[0].get("type") == "prime" else {}
    sim = record.get("mode") == "simulation"
    log = record.get("events") or []
    events = []
    for event in log[-_EVENTS:]:
        if not isinstance(event, dict):
            continue
        item = {k: event[k] for k in _EVENT if event.get(k) is not None}
        item.setdefault("message", "")
        item.setdefault("at", event.get("wallTime") or event.get("time") or "")
        item.setdefault("seconds", event.get("simulationSeconds", event.get("elapsedSeconds")))
        events.append(item)
    # Live hardware snapshots carry the end timestamp inside the terminal event.
    # The sealed archive also exposes the same summary at the top level.
    last = log[-1] if log and isinstance(log[-1], dict) else {}
    terminal = record.get("summary") or last.get("summary") or {}
    started = record.get("startedAt")
    ended = (record.get("endedAt") or record.get("completedAt") or record.get("interruptedAt")
             or terminal.get("endedAt"))
    # Keep the original display/sort time even after the archive becomes available.
    stamp = record.get("timestamp") or record.get("at") or (ended if sim else started) or started or ended
    result = dict(id=record.get("runId") or record.get("id"), mode="simulation" if sim else "hardware",
                task="prime" if prime else record.get("task", "protocol"),
                status=record.get("state") or record.get("status", "unknown"),
                name=record.get("name") or snap.get("name", ""), at=stamp, startedAt=started, endedAt=ended,
                seconds=record.get("elapsedSeconds", record.get("seconds")), steps=len(steps),
                formal=None if prime else record.get("formalVolumeUl"),
                chipRinse=record.get("chipRinseVolumeUl",terminal.get("chipRinseVolumeUl")),
                displacement=None if prime else record.get("displacedVolumeUl"),
                route=f"P{prime['sourcePort']} → P{prime['wastePort']}" if prime else "",
                primeTotal=prime.get("volumeUl"), primeStroke=prime.get("strokeUl"),
                primeRate=prime.get("flowUlMin"), discharged=record.get("primeDischargedUl"),
                archiveState=None if sim else record.get("archiveState", "unverified"),
                experiment={k: exp.get(k, "") for k in ("id", "chipId", "operator", "notes")},
                truncated=bool(record.get("eventsTruncated") or len(log) > _EVENTS),
                error=record.get("error") or "", events=events)
    # Retain a small, display-only diagnostic without copying device frames
    # or changing the original archive and CSV columns.
    issue = position063.anomaly(record) or position063.anomaly(terminal)
    if issue and not sim:
        result["positionAnomaly"] = {k: issue[k] for k in ("raw", "targetRaw", "capacityUl", "motion")}
    if not sim:
        source = {**terminal, **record}
        if (source.get("scheduleOutcome")=="ended_unverified" and result["status"]=="fault"
                and (source.get("scheduleSaved") is True or source.get("appVersion") in ("0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0"))):
            result["scheduleOutcome"]="ended_unverified"
        if history071.version(source):
            result["appVersion"] = source["appVersion"]
        if verify064.diverted_count(source):
            result["autoP1WasteCount"]=verify064.diverted_count(source)
        resumed = verify064.comm_count(source)
        if resumed:
            result["autoCommResumeCount"] = resumed
        if source.get("interruptedMotion") in ("aspirate","dispense") and type(source.get("interruptedPort")) is int:
            result["interruptedMotion"] = source["interruptedMotion"]
            result["interruptedPort"] = source["interruptedPort"]
        zero064.restore(source, result)
        poststop066.restore(source, result)
        endpoint066.restore(source, result)
        risk = verify064.motion_risk(source)
        if risk:
            # Keep the warning even if the rest of the report failed validation.
            result["postStopWarning"] = risk
        if "postStopReview" in result or "postStopPosition" in result or risk:
            result["postStopReadback"] = verify064.motion(source.get("postStopReadback"))
            observed = result.get("postStopPosition", {}).get("state") == "observed"
            if observed:
                result["requestedTargetUl"] = source["requestedTargetUl"]
            if observed or result.get("postStopReview", {}).get("state") == "verified":
                # Keep the accompanying STOP evidence for validation after a reload.
                for key in ("stopAcknowledged", "interruptedMotion", "interruptedPort"):
                    result[key] = source[key]
    return result


def _review_notes(T, row, notice=""):
    """Keep original stroke evidence separate from observations after STOP."""
    warning = verify064.motion_warning(T, row)
    lines = [warning, notice, verify064.fault_motion(T, position063.anomaly(row) or {}), verify064.zero_note(T, row)]
    post = verify064.post_note(T, row, details=True)
    # The monitor describes what must happen next. History displays the
    # original observation alongside a separate, revalidated recovery receipt.
    post = post.removesuffix(T("   ·   仍須人工核對，流程不會自動繼續。",
                               "   ·   Requires manual review. No automatic resume."))
    if post or warning:
        lines.extend([verify064.motion_note(T, row), post])
    lines.extend([verify064.comm_note(T, row), verify064.volume_note(T, row, details=True)])
    return "\n".join(filter(None, lines))


def add(app, record):
    """The caller persists the draft and the bounded summary together."""
    if record.get("mode") == "simulation" or record.get("offlinePreview"):
        return False
    rec = _summary(record)
    if not rec["id"] or rec["status"] not in ("completed", "stopped", "interrupted", "fault"):
        return False
    saved = app.data.setdefault("history", [])
    if any((r["mode"], r["id"]) == (rec["mode"], rec["id"]) for r in saved):
        return False
    saved.insert(0, rec)
    del saved[_LIMIT:]
    return True


def _records(app):
    """Discover previous native archives even when there is no browser history."""
    index = {}
    for group in ("history", "legacyHistory"):
        for r in app.data.get(group, []):
            if (isinstance(r, dict) and r.get("mode") == "hardware" and not r.get("offlinePreview")
                    and isinstance(r.get("id"), str)):
                item = dict(r, origin=group)
                # A cached copy is not evidence that the archive still exists.
                if item["mode"] == "hardware":
                    item["archiveState"] = "unavailable"
                index.setdefault((r["mode"], r["id"]), item)
    store = getattr(app.runner, "record", None)
    if store:
        for path in store.runs.glob("*.snapshot.json"):
            key = ("hardware", path.name[:-len(".snapshot.json")])
            try:
                validate_run_id(key[1])
                if key not in index:
                    raw = json.loads(path.read_bytes())
                    if raw["runId"] != key[1] or not isinstance(raw.get("projectSnapshot"), dict):
                        raise ValueError("Run ID mismatch")
                    if raw.get("mode") == "simulation" or raw.get("offlinePreview"):
                        continue
                    index[key] = dict(_summary(raw), origin="disk", status="unknown")
                index[key]["archiveState"] = "unverified"
            except (OSError, TypeError, KeyError, ValueError, RecursionError, AttributeError):
                index.setdefault(key, dict(id=key[1], mode="hardware", name="", status="unknown",
                                           origin="disk", archiveState="unavailable"))
    for item in index.values():
        if item.get("archiveState") == "unavailable" and item.get("status") == "completed":
            item["status"] = "unknown"
    return sorted(index.values(), key=lambda r: _time(r.get("at")), reverse=True)


def _verified(raw):
    """A recorded completion without a verified manifest cannot certify completion."""
    fields = raw.get("summary") or {}
    result = _summary({**fields, **raw, "mode": "hardware"})
    if raw["archiveState"] != "complete" and result["status"] == "completed":
        result["status"] = "unknown"
    return result


def _inspect(runner, run_id):
    """Return a UI-thread result even on failure, so old green labels are revoked."""
    try:
        raw = runner.archive(run_id)
        if raw.get("runId") != run_id or not isinstance(raw.get("projectSnapshot"), dict):
            raise ValueError("Invalid archive snapshot.")
        return _verified(raw), raw, None
    except Exception as error:
        return None, None, error


def _apply_check(record, checked):
    current, _, error = checked
    for key in ("appVersion", "zeroReviewCounts", "zeroReview", "postStopReview", "postStopReadback", "postStopWarning", "stopAcknowledged",
                "interruptedPort", "interruptedMotion", "postStopPosition", "requestedTargetUl",
                "volumeToleranceUl", "volumeWarningCount", "lastVolumeWarning", "positionReadRetries", "autoCommResumeCount", "autoP1WasteCount"):
        record.pop(key, None)
    if error is not None:
        record["archiveState"] = "unavailable"
        if record.get("status") == "completed":
            record["status"] = "unknown"
        return
    recorded = record.get("at")
    # An archive check supersedes, rather than augments, the cached diagnostic.
    record.pop("positionAnomaly", None)
    record.update(current)
    if recorded:
        record["at"] = recorded


def _utc(value):
    if not value:
        return ""
    try:
        when = datetime.fromisoformat(value)
        return when.astimezone(timezone.utc).isoformat() if when.tzinfo is not None else ""
    except (ValueError, TypeError, OverflowError, OSError):
        return ""


def _cell(value):
    if isinstance(value, str) and re.match(r"^[\s\x00-\x1f\u200b]*[=+@＝＋－＠\t\r\n-]", value):
        return "'" + value
    return value


def _csv(stream, records, events=False):
    writer = csv.writer(stream, quoting=csv.QUOTE_ALL)
    writer.writerow(_HEADER + (_EVENT_HEADER if events else ()))
    for r in records:
        exp = r.get("experiment") or {}
        log = r.get("events") or []
        summary = [r.get(k) for k in _FIELDS] + [
            len(log), bool(r.get("truncated")), r.get("error"), exp.get("id"),
            exp.get("chipId"), exp.get("operator"), exp.get("notes"), r.get("archiveState"),
            _utc(r.get("startedAt")), _utc(r.get("endedAt"))]
        for event in (log or [{}]) if events else [{}]:
            detail = [event.get(k) for k in _EVENT] if events else []
            writer.writerow([_cell(v) for v in summary + detail])


def status_labels(T):
    return dict(completed=T("已完成", "Completed"), stopped=T("已停止", "Stopped"),
                  interrupted=T("已中斷", "Interrupted"), fault=T("異常", "Fault"),
                  unknown=T("待查", "Unknown"))


def build(app, parent):
    T = app.T
    rows = _records(app)
    if not rows:
        empty=card(parent,T("尚無實驗紀錄","No run history yet"),
            T("執行過的流程與中斷紀錄會顯示在這裡。","Runs and interruptions will appear here."))
        empty.pack(fill="x")
        button(empty,T("前往流程編輯","Go to the editor"),lambda:app.go("protocol"),"flat").pack(anchor="w")
        return
    states = status_labels(T)
    archives = dict(complete=T("已核對封存檔", "Verified archive"),
                    incomplete=T("封存檔不完整", "Incomplete archive"),
                    unverified=T("封存檔待核對", "Unverified archive"),
                    unavailable=T("無封存檔", "No archive"))
    tasks = [T("所有作業", "All tasks"), T("流程", "Protocol"), T("排氣", "Priming")]
    top = card(parent)
    top.pack(fill="x", pady=(0, 10))
    bar = row(top)
    label(bar, T("搜尋", "Search")).pack(side="left")
    query = entry(bar, width=22)
    query.pack(side="left", padx=8, fill="x", expand=True)
    task = combo(bar, tasks, tasks[0], width=13)
    task.pack(side="left", padx=4)
    frame = row(top)
    table = ttk.Treeview(frame, height=5, show="headings", selectmode="browse",
                         columns=("time", "task", "name", "experiment", "chip", "status"))
    for col, title, width in zip(table["columns"], (
            T("本機時間", "Local time"), T("作業", "Task"),
            T("流程", "Protocol"), T("實驗編號", "Experiment"), T("晶片編號", "Chip"),
            T("結果", "Result")), (155, 78, 165, 110, 105, 85)):
        table.heading(col, text=title)
        table.column(col, width=width, minwidth=52, anchor="w")
    scroll = ttk.Scrollbar(frame, command=table.yview)
    table.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    table.pack(fill="x", expand=True)
    count = label(top, "", 9, color=MUTED, wraplength=730)
    count.pack(fill="x")
    control = label(top, "", 10, bold=True, wraplength=730)
    control.pack(fill="x", pady=(4,0))
    def show_lock():
        text, color = history071.lock_text(T, history071.lock_state(app))
        if control.cget("text") != text:
            control.configure(text=text, fg=color)
    show_lock()
    # Refresh just the software latch. No serial calls or recovery decisions.
    if hasattr(app,"on_tick"):
        app.on_tick(show_lock)
    detail = card(parent)
    title = label(detail, "", 12, bold=True, color=TEAL, wraplength=730)
    title.pack(fill="x")
    recovered = label(detail, "", 10, bold=True, wraplength=810)
    recovered.pack(fill="x",pady=(4,0))
    facts = label(detail, "", wraplength=810)
    facts.pack(fill="x", pady=4)
    note = label(detail, "", color=AMBER, wraplength=810)
    note.pack(fill="x")
    actions = row(detail, pady=8)
    logs = tk.Frame(detail, bg=detail.cget("bg"))
    diagnostics = label(logs,"",9,MUTED,wraplength=730)
    diagnostics.pack(fill="x",pady=(0,4))
    metadata = label(logs,"",9,MUTED,wraplength=730)
    metadata.pack(fill="x",pady=(3,5))
    events = row(logs)
    exports = row(logs)
    log = tk.Text(events, height=7, font=responsive061.scaled_font(events,(FONT, 10)), relief="flat", bg="#f3f6fa", fg="#17324d",
                  width=40, padx=8, pady=6, wrap="word", state="disabled")
    scroll = ttk.Scrollbar(events, command=log.yview)
    log.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    log.pack(fill="x", expand=True)

    def save(kind, records, raw=None):
        if app.busy():
            return
        json_file = kind == "json"
        ext = ".json" if json_file else ".csv"
        suffix = "" if kind == "summary" else "-" + re.sub(r"[^a-zA-Z0-9_-]", "_", records[0]["id"])[:80]
        chosen = filedialog.asksaveasfilename(parent=app.root, defaultextension=ext,
                    initialfile="Microwell-" + kind + suffix + ext, filetypes=[(ext[1:].upper(), "*" + ext)])
        if not chosen:
            return

        def write():
            try:
                target = storage.require_export_path(chosen, app.path.parent.parent)
            except (OSError, ValueError):
                app.error(T("請另選程式資料夾以外的位置。", "Choose a location outside the application data folder."))
                return
            try:
                if json_file:
                    storage.save_file(target, json.dumps(raw, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
                else:
                    with target.open("w", encoding="utf-8-sig", newline="") as f:
                        _csv(f, records, events=kind == "events")
                app.notify(T("已匯出 ", "Exported ") + target.name)
            except (OSError, ValueError, TypeError) as exc:
                app.error(str(exc))

        # Recheck records previously verified on this page. Do not trust a snapshot
        # that may have been deleted or modified while the file dialog was open.
        verified = [r for r in records if r.get("archiveState") == "complete"]
        if verified and (not json_file or raw.get("format") == "microwell-desktop-history"):
            def finish(checks):
                for r, check in zip(verified, checks):
                    _apply_check(r, check)
                render(preserve=True)
                write()

            def inspect_all():
                checks = []
                for r in verified:
                    current, _, error = _inspect(app.runner, r["id"])
                    checks.append((current, None, error))
                return checks

            app.io(inspect_all, finish)
        else:
            write()

    expanded = False
    def show(_=None):
        nonlocal expanded
        for child in actions.winfo_children()+exports.winfo_children():
            child.destroy()
        log.configure(state="normal")
        log.delete("1.0", "end")
        sel = table.selection()
        if not sel:
            expanded=False
            logs.pack_forget()
            detail.pack_forget()
            title.configure(text=T("尚未選取紀錄", "No run selected"))
            recovered.configure(text="")
            diagnostics.configure(text="")
            facts.configure(text="")
            note.configure(text="")
            log.configure(state="disabled")
            return
        if not detail.winfo_manager():
            detail.pack(fill="x")
        r = rows[int(sel[0])]
        exp = r.get("experiment") or {}
        origin = T("舊版摘要", "Legacy summary") if r.get("origin") == "legacyHistory" else ""
        show_lock()
        version, terminal, receipt = history071.local_review(app,r)
        # Keep this projection isolated from cached summaries, CSV exports and
        # operational controls. A hardware archive is always exported unchanged.
        shown = r
        if terminal:
            observed = _summary({**terminal, "mode":"hardware","summary":terminal})
            shown = {**observed,"task":r.get("task"),"route":r.get("route")}
        state=shown.get("status")
        interrupted=state in ("stopped","interrupted","fault")
        version = version or history071.version(r)
        result = (T("原流程中斷","Run interrupted") if state in ("fault","interrupted") else
                  states.get(state,states["unknown"]))
        ended = (interrupted and terminal and terminal.get("scheduleOutcome")=="ended_unverified")
        if ended:
            result=T("排程已結束，末次排液量待核實","Schedule ended · final volume unverified")
        title.configure(text="   ·   ".join(filter(None, (origin,"V"+version if version else "",
                     result, r.get("name") or T("未命名流程","Untitled")))),
                     fg=AMBER if interrupted else TEAL)
        recovery, color = history071.recovery_text(T,receipt) if interrupted else ("",MUTED)
        recovered.configure(text=recovery,fg=color)
        if recovery and not recovered.winfo_manager():
            recovered.pack(fill="x",before=facts,pady=(4,0))
        if not recovery:
            recovered.pack_forget()
        volume = (T("排氣行程", "Priming strokes") + "  " + fmt(shown.get("discharged")) + " µL"
                  if shown.get("task") == "prime" else
                  T("新液估計", "Estimated dose") + "  " + fmt(shown.get("formal")) + " µL     " +
                  T("置換估計", "Est. displacement") + "  " + fmt(shown.get("displacement")) + " µL")
        if shown.get("chipRinse"):
            volume += T("    晶片清洗 ","    Chip rinse ") + fmt(shown["chipRinse"]) + " µL"
        uncertain=history071.transfer_text(T,shown)
        facts.configure(text="   ·   ".join(filter(None, (exp.get("operator"),
                        fmt(shown.get("seconds"))+" s",uncertain or volume))))
        metadata.configure(text="   ·   ".join(filter(None, (T("執行編號  ","Run ID  ")+r["id"],
                     exp.get("notes"),r.get("route"),
                     (T("中斷前的程式估計，非實測量  ","Before interruption, estimates only  ")+volume)
                     if uncertain else ""))))
        msg = archives.get(r.get("archiveState"), archives["unavailable"])
        problem = position063.short_notice(shown, T)
        if problem:
            problem += T("。實際液量未知，勿依差值補液。", ". Actual volume unknown. Do not compensate.")
        notice = "   ·   ".join(filter(None, (msg, problem or shown.get("error"),
            T("僅保留部分事件", "Partial event log") if r.get("truncated") else "")))
        diagnostics.configure(text=_review_notes(T, shown, notice))
        warning = verify064.motion_warning(T,shown)
        short = warning or (T("位置回讀超出量程，原流程未自動繼續。",
                              "Position out of range. The original run did not resume automatically.")
                            if problem else shown.get("error")) or verify064.comm_note(T,shown) or verify064.volume_note(T,shown) or msg
        if ended and not warning:
            short=T("本次紀錄已儲存。機台復原不會改寫排液結果，請勿依進度補液。",
                    "Record saved. Equipment recovery does not verify delivery. Do not top up from the estimate.")
        note.configure(text=short, fg=RED if warning else AMBER if interrupted else MUTED)
        log.configure(state="disabled")
        def display_events():
            if expanded:
                log.configure(state="normal")
                log.delete("1.0","end")
                log.insert("end","".join(f"{fmt(event.get('seconds'))} s    {event.get('message','')}\n"
                                         for event in r.get("events") or []))
                log.see("end")
                log.configure(state="disabled")
                logs.pack(fill="x")
                more.configure(text=T("−  收合明細","−  Hide details"))
            else:
                logs.pack_forget()
                more.configure(text=T("＋  事件與明細","＋  Events & details"))
        def toggle():
            nonlocal expanded
            expanded=not expanded
            display_events()
        more=button(actions,"",toggle,"flat")
        more.pack(side="left",padx=(0,5))
        display_events()
        from desktop import plan070
        if not origin and (plan070.offer(app,r.get("id")) or plan070.completed(app,r.get("id"))):
            button(actions,T("行程明細","Strokes"),lambda:plan070.open_review(app,r["id"]),"flat").pack(side="left")
        if not origin and r.get("mode")=="hardware":
            from desktop import guidance077
            guidance077.link(app,exports,r.get("id"))
        button(exports, T("事件 CSV", "Events CSV"), lambda: save("events", [r])).pack(side="left")
        snapshot = {"format": "microwell-desktop-history", "version": 1, "record": r}
        if r.get("at"):
            button(exports, T("摘要 JSON", "Summary JSON"),
                   lambda: save("json", [r], snapshot)).pack(side="left", padx=6)

        def verify(export):
            def done(check):
                _apply_check(r, check)
                render(preserve=True)
                _, raw, error = check
                if error is not None:
                    app.error(error)
                elif export:
                    save("json", [r], raw)
            app.io(lambda: _inspect(app.runner, r["id"]), done)
        button(actions, T("實機封存 JSON", "Hardware JSON"),
               lambda: verify(True), "primary").pack(side="right")
        button(actions, T("核對封存", "Check archive"), lambda: verify(False)).pack(side="right", padx=6)
        label(exports,T("最近 30 筆摘要，每筆最多 1,000 個事件。","Last 30 summaries, up to 1,000 events each."),
              9,MUTED,wraplength=225).pack(side="left",padx=4)

    def render(_=None, *, preserve=False):
        # A different row may be selected while the background check is running.
        # Refresh every column, including details and the current filter.
        selected = table.selection() if preserve else ()
        table.delete(*table.get_children())
        term = query.get().strip().casefold()
        focus_id = getattr(app,"history_focus080",None)
        if focus_id:
            app.history_focus080=None
        for idx, r in enumerate(rows):
            if focus_id and r.get("id")==focus_id:
                selected=(str(idx),)
            exp = r.get("experiment") or {}
            t = 2 if r.get("task") == "prime" else 1
            if task.current() not in (0, t):
                continue
            stamp = _time(r["at"]).astimezone().strftime("%Y-%m-%d %H:%M:%S") if r.get("at") else "—"
            values = (stamp, tasks[t], r.get("name", ""), exp.get("id", ""), exp.get("chipId", ""),
                      T("末次待核實","Final unverified")
                      if (r.get("scheduleOutcome")=="ended_unverified" and r.get("status")=="fault"
                          and r.get("archiveState")!="unavailable")
                      else states.get(r.get("status"), states["unknown"]))
            if term in " ".join((*values, r["id"], exp.get("operator", ""))).casefold():
                table.insert("", "end", iid=str(idx), values=values)
        matches = table.get_children()
        if not matches:
            summary=T("沒有符合條件的紀錄。請調整搜尋條件。","No matches. Change the search or filter.")
        else:
            summary=T(f"共 {len(matches)} 筆　·　分享前請核對人員與設備資訊。",
                      f"{len(matches)} matching  ·  Review personal and device details before sharing.")
        count.configure(text=summary)
        if matches:
            key = selected[0] if selected and selected[0] in matches else matches[0]
            table.selection_set(key)
            if preserve or focus_id:
                table.see(key)
        show()

    export = button(bar, T("全部摘要 CSV", "All summaries CSV"), lambda: save("summary", rows))
    export.pack(side="left", padx=4)
    table.bind("<<TreeviewSelect>>", show)
    query.bind("<KeyRelease>", render)
    task.bind("<<ComboboxSelected>>", render)
    render()
