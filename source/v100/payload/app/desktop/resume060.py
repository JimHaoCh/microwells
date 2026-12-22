"""Read-only handoff between runs at an evidence-backed step boundary.

The old run stays incomplete. A proposed remainder is an independent draft,
not a motion permit. Its normal start still needs fresh checks and review.
"""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import json

import endpoint066
import executor
import manual034
import pump036
import service_guard
import settled067
import zero064
from desktop import model, storage, rc_recover as rc, rc_steps, waste052
from run_record import encoded, validate_run_id

_BAD = (ValueError, TypeError, OSError, OverflowError, LookupError, AttributeError,
        RecursionError, RuntimeError, executor.ExecutionError)


def _require(match):
    if not match:
        raise ValueError("Invalid handoff evidence")


def _read(path, limit):
    _require(not path.is_symlink() and path.is_file() and path.stat().st_size <= limit)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    _require(0 < len(raw) <= limit)
    return raw


def _parse(raw):
    item = json.loads(raw, object_pairs_hook=model._unique)
    _require(isinstance(item, dict) and encoded(item) == raw)
    return item


def _same(a, b):
    def canonical(value):
        return json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=False)
    return canonical(a) == canonical(b)


def unchanged(candidate, current):
    """An operator change alone does not change the approved draft."""
    try:
        if not candidate or not current:
            return False
        copy = deepcopy(current)
        if "experiment" in copy:
            copy["experiment"]["operator"] = candidate["experiment"]["operator"]
        return _same(candidate, copy)
    except _BAD:
        return False


def _zero(value):
    return type(value) is int and value == 0


def _stamp(value):
    stamp = datetime.fromisoformat(value)
    _require(stamp.tzinfo == timezone.utc and stamp.isoformat() == value)
    return stamp


def _warning(row, stroke, intent, after, tolerance, capacity):
    """Bind the step warning to exactly one preceding aspirate in this log."""
    keys = {"strokeIndex", "port", "requestedUl", "positionUl", "deltaUl", "toleranceUl", "finalUl"}
    settled = after.get("kind") == "draw_reconciled"
    if settled:
        keys.update(("controllerTargetUl", "matchingSamples", "motion"))
        _require(row["accepted"] is True and row["matchingSamples"] == 3 and row["motion"] == 0
                 and row["controllerTargetUl"] == row["positionUl"] == row["finalUl"]
                 and after["phase"] == intent["phase"] and type(after["portId"]) is int
                 and after["portId"] == intent["portId"] and _same(after["evidence"], row)
                 and 0 < (_stamp(row["verifiedAt"])-_stamp(row["initialAt"])).total_seconds()
                 <= executor.READ_WINDOW)
    else:
        # A transient initial discrepancy that later reached the original goal.
        _require(row["finalUl"] == row["requestedUl"])
    _require(set(row) == keys | {"stepId", "initialAt", "verifiedAt"} | ({"accepted"} if settled else set())
             and all(type(row[k]) is int for k in keys)
             and row["stepId"] == intent["stepId"] and row["strokeIndex"] == stroke
             and row["port"] == intent["portId"] and 1 < row["requestedUl"] == intent["requestedTargetUl"]
             and 0 < row["positionUl"] <= capacity
             and row["deltaUl"] == row["positionUl"] - row["requestedUl"]
             and 0 < abs(row["deltaUl"]) <= tolerance == row["toleranceUl"]
             and _stamp(intent["time"]) <= _stamp(row["initialAt"])
             <= _stamp(row["verifiedAt"]) <= _stamp(after["time"]))


def _planned_usage(plan):
    used = dict(plan["perPortConsumption"])
    for action in plan["actions"]:
        if action["type"] == "dispense" and action["phase"] in ("conditioning", "wash", "prime"):
            used[action["portId"]] += action["volumeUl"]
    return used


def _verified_zero(review, intent):
    """A past draw adjustment cannot turn a failed zero review into a match."""
    _require(intent["motion"] == "dispense" and review["state"] == "verified"
             and review["stepId"] == intent["stepId"] and review["port"] == intent["portId"]
             and _same(review["samples"], 3) and len(review["readings"]) == 3
             and _same(review["last"], review["readings"][-1])
             and _zero(review["targetRaw"]) and _zero(review["motion"])
             and type(review["raw"]) is int and 250 < review["raw"] < 0x7fff
             and review["speed"] == intent["requestedRateUlMin"] / 60 and not review.get("error"))
    for sample in review["readings"]:
        _require(all(_zero(sample[k]) for k in ("raw", "targetRaw", "motion"))
                 and sample["valvePort"] == sample["valveTarget"] == review["port"]
                 and sample["speed"] == review["speed"])


def _review_event(event, intent, stroke, run_id):
    """Bind a level-one review to one dispense, never to an earlier cycle."""
    validate_run_id(run_id)
    _require(set(event) == {"time", "elapsedSeconds", "message", "kind", "runId", "stepId",
                             "portId", "phase", "strokeIndex", "level", "raw", "anomalyAt",
                             "volumeConfirmed", "evidence"})
    r = event["evidence"]
    _require(_same(event["level"], 1) and event["runId"] == run_id
             and event["volumeConfirmed"] is False and event["phase"] == intent["phase"]
             and _zero(intent["requestedTargetUl"]) and intent["pumpPositionUl"] > 0
             and _same(event["portId"], intent["portId"])
             and _same(event["strokeIndex"], stroke) and _same(r["strokeIndex"], stroke)
             and _same(event["raw"], r["raw"]) and event["anomalyAt"] == r["time"])
    _verified_zero(r, intent)
    # Enforce the same word types, timing budget and three complete sample
    # pairs as the archive reader. No truncated or unknown fields.
    checked = {}
    zero064.restore({"zeroReview": r}, checked)
    _require(_same(checked.get("zeroReview"), r))
    stamps = [intent["time"], event["anomalyAt"]]
    stamps.extend(row[k] for row in r["readings"] for k in ("pumpAt", "valveAt"))
    stamps.append(event["time"])
    times = [_stamp(t) for t in stamps]
    _require(times == sorted(times))
    return r


def _boundary(project, events, version, nominal=None, *, run_id=None):
    """Check the complete ordered prefix against the stored recipe.

    Old interrupted logs lack a sealed manifest. Refuse a trailing intent,
    unacknowledged stop, torn record, partial cycle or inconsistent endpoint.
    Never infer delivery from a difference between two position registers.
    """
    steps = project["steps"]
    per_stroke = version in ("0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0")
    current = version in ("0.6.7", "0.6.8", "0.6.9","0.6.10","0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0")
    tolerance = endpoint066.tolerance(project["hardware"]) if current else 0
    first, end = events[0], events[-1]
    port = first["initialValvePort"]
    _require(type(port) is int and 1 <= port <= 8 and first["x1Verified"] is True)
    _require(end["interrupted"] is True and not end.get("faultDevice"))
    last = -1
    for event in events:
        # A live, per-run decision cannot be replayed to approve a later handoff.
        _require(event.get("kind") != "automatic_comm_review" and "commReviewed" not in event)
        elapsed = event["elapsedSeconds"]
        _require(type(elapsed) in (float, int) and elapsed >= 0 and elapsed >= last
                 and isinstance(event["message"], str) and isinstance(event["time"], str))
        if per_stroke and event.get("kind") == "automatic_zero_review":
            # A post-STOP release cannot authorize this manual draft handoff.
            _require(_same(event.get("level"), 1))
        elif "evidence" in event or event.get("kind") == "draw_reconciled":
            _require(current and event["kind"] == "draw_reconciled"
                     and set(event) == {"time", "elapsedSeconds", "message", "kind", "stepId",
                                        "portId", "phase", "evidence"})
        if "volumeWarnings" in event:
            _require(event.get("kind") == "step_completed" and type(event["volumeWarnings"]) is list
                     and event["volumeWarnings"] and all(type(w) is dict and (current or "accepted" not in w)
                                                        for w in event["volumeWarnings"]))
        last = elapsed
    _require("kind" not in first and "summary" not in first and "interrupted" not in first
             and "kind" not in end and end["summary"]["elapsedSeconds"] <= last)
    s = end["summary"]
    _require("autoCommResumeCount" not in s and "lastCommReview" not in s
             and not s.get("autoP1WasteCount") and not s.get("p1WasteUnconfirmed"))
    _require(s["state"] == "stopped" and s["interruptedMotion"] is None
             and s["interruptedPort"] is None and not s.get("faultDevice")
             and not s.get("faultTransaction") and not s.get("stopError")
             and all(_zero(s[key]) for key in ("pumpMotion", "pumpPositionUl", "pumpTargetUl")))
    receipts = [e for e in events if e.get("kind") == "step_completed"]
    completed = [e["stepId"] for e in receipts]
    n = len(completed)
    _require(0 < n < len(steps) and completed == [a["id"] for a in steps[:n]]
             and s["lastCompletedStepId"] == completed[-1])
    pending = steps[n]
    _require(s["stepId"] in (completed[-1], pending["id"]))
    prefix = model.plan(dict(project, steps=steps[:n]))
    # Match every command intent and every completed step in execution order.
    # The model planner is used only to compare historical evidence.
    by_step = {step_id: [] for step_id in completed}
    for action in prefix["actions"]:
        by_step[action["stepId"]].append(action)
    index, pos, moved = 1, 0, False
    stroke = warning_count = 0
    last_warning = None
    usage = None
    zero_stroke = None
    latest_review = None
    reviews = 0

    def take(kind, sid):
        nonlocal index
        event = events[index]
        _require(event.get("kind") == kind and event.get("stepId") == sid
                 and "summary" not in event and "interrupted" not in event)
        index += 1
        return event

    for step, receipt in zip(steps, receipts):
        sid = step["id"]
        warnings = receipt.get("volumeWarnings", []) if current else []
        cursor = 0
        for action in by_step[sid]:
            act, dest = action["type"], action["portId"]
            if act == "wait":
                continue
            if act == "checkpoint":
                take("checkpoint_waiting", sid)
                take("checkpoint_confirmed", sid)
                continue
            intent = take("motion_intent", sid)
            _require(intent["motion"] == act and intent["portId"] == dest
                     and intent["valvePort"] == port and intent["pumpPositionUl"] == pos)
            if current:
                _require(type(intent["pumpPositionUl"]) is int
                         and type(intent["portId"]) is not bool and type(intent["valvePort"]) is int
                         and (intent["phase"] == "select" if act == "select"
                              else type(intent["requestedTargetUl"]) is int))
            if act == "select":
                while events[index].get("kind") == "valve_read_retry":
                    _require(take("valve_read_retry", None)["portId"] == dest)
                matched = take(None, None)
                _require(matched["portId"] == dest and "volumeUl" not in matched)
                port = dest
            else:
                _require(act in ("aspirate", "dispense") and dest == port
                         and intent["requestedTargetUl"] == action["pistonToUl"]
                         and intent["requestedRateUlMin"] == action["flowUlMin"]
                         and intent["phase"] == action["phase"])
                stroke += 1
                start = pos
                pos, moved = action["pistonToUl"], True
                if per_stroke:
                    if events[index].get("kind") == "automatic_zero_review":
                        row = take("automatic_zero_review", sid)
                        latest_review = _review_event(row, intent, stroke, run_id)
                        zero_stroke = stroke
                        reviews += 1
                elif current and "zeroReview" in s and _same(s["zeroReview"]["strokeIndex"], stroke):
                    _verified_zero(s["zeroReview"], intent)
                    zero_stroke = stroke
                if act == "aspirate" and current:
                    after = events[index]
                    row = warnings[cursor] if cursor < len(warnings) else None
                    settled = after.get("kind") == "draw_reconciled"
                    if settled or (row is not None and row.get("strokeIndex") == stroke):
                        _require(row is not None and _zero(start))
                        _warning(row, stroke, intent, after, tolerance, project["hardware"]["usableCapacityUl"])
                        cursor += 1
                        warning_count += 1
                        last_warning = row
                    if settled:
                        take("draw_reconciled", sid)
                        if usage is None:
                            if nominal is None:
                                nominal = _planned_usage(model.plan(project))
                            usage = nominal
                        usage = settled067.within_limits(project, step, action["phase"], port, pos,
                                                         row["finalUl"], tolerance, usage)
                        _require(usage is not None)
                        if "inventory" in project:
                            executor._validate_inventory(project["inventory"],
                                                         {p["id"]: p for p in project["ports"]}, usage)
                        pos = row["finalUl"]
                        if action["phase"] == "preparation":
                            prefix["totalDoseUl"] += row["deltaUl"]
                        elif action["phase"] == "chip_rinse":
                            prefix["totalChipRinseUl"] += row["deltaUl"]
                if version in ("0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0"):
                    pos=int(pos)  # plan permits 100.0, controller receipts use integers
                    verified = take("stroke_verified", sid)
                    if per_stroke:
                        _require(verified["reviewedZero"] is (zero_stroke == stroke))
                    _require(_same([verified[k] for k in ("strokeIndex","direction","portId","phase","fromUl",
                                                            "requestedUl","positionUl","flowUlMin")],
                                   [stroke,act,dest,intent["phase"],start,intent["requestedTargetUl"],pos,
                                    intent["requestedRateUlMin"]]))
                if act == "dispense" and action["phase"] != "delivery":
                    cycle = take(None, None)
                    _require(cycle["portId"] == dest and cycle["volumeUl"] == start
                             and type(cycle["volumeUl"]) is not bool)
        _require(pos == 0 and cursor == len(warnings))
        take("step_completed", sid)
    if per_stroke:
        _require("level2Review" not in s and not s.get("level2Blocked")
                 and _same(s.get("zeroReview"), latest_review)
                 and _same(s.get("zeroReviewCounts", {"level1": 0, "level2": 0}),
                           {"level1": reviews, "level2": 0}))
    _require(prefix["totalDoseUl"] == s["formalVolumeUl"]
             and prefix["totalTransitionUl"] == s["displacedVolumeUl"]
             and prefix["totalChipRinseUl"] == s.get("chipRinseVolumeUl", 0))
    if current:
        _require(_same(s["volumeToleranceUl"], tolerance) and _same(s["volumeWarningCount"], warning_count)
                 and _same(s.get("lastVolumeWarning"), last_warning)
                 and _same(s.get("strokeIndex", 0), stroke))
        if usage is not None:
            _require(_zero(s["requestedTargetUl"]) and s["pumpVerification"] == "verified"
                     and ("zeroReview" not in s or zero_stroke)
                     and _same(s["matchingPumpSamples"], 3 if zero_stroke == stroke else 2)
                     and not any(s.get(k) for k in ("postStopWarning", "postStopReview",
                                                     "postStopPosition", "positionAnomaly"))
                     and not s.get("stopWritePrevented")
                     and all(type(s[k]) in (float, int)
                             for k in ("formalVolumeUl", "displacedVolumeUl", "chipRinseVolumeUl")))
            prefix["inventoryDelta"] = {pid: usage[pid] - total for pid, total in nominal.items()}
    else:
        _require("accepted" not in (s.get("lastVolumeWarning") or {}))
    _require(type(s["valvePort"]) is int and s["valvePort"] == port and s["stopAttempted"] is moved)
    if s["stepId"] == pending["id"]:
        if pending["type"] == "checkpoint":
            _require(s["phase"] == "checkpoint")
            take("checkpoint_waiting", pending["id"])
        elif pending["type"] == "wait":
            _require(s["phase"] == "wait")
        else:
            # Interruption between assigning the step ID and the first selection.
            # No action from the next step may exist, including a valve intent.
            _require(s["phase"] in ("delivery", "wash", "chip_rinse", "wait", "checkpoint"))
    if moved:
        _require(s["stopAcknowledged"] is True and s.get("stopResultAt"))
        if version in ("0.6.1","0.6.2","0.6.3","0.6.4","0.6.5","0.6.6","0.6.7","0.6.8","0.6.9","0.6.10","0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0"):
            post = s.get("postStopReadback")
            _require(isinstance(post, dict) and post.get("reportedStopped") is True
                     and type(post.get("samples")) is int and post["samples"] == 2
                     and _zero(post.get("pumpMotion")) and not post.get("error"))
        _require(take(None, None)["message"].startswith("One STOP command was acknowledged."))
    else:
        _require(s["stopAcknowledged"] is None)
    _require(index == len(events) - 1)
    return n, port, prefix


def _remainder(original, count, prefix):
    candidate = deepcopy(original)
    candidate["steps"] = candidate["steps"][count:]
    # Adjust only matching, known inventory estimates. Leave unknowns blank.
    used = _planned_usage(prefix)
    # Both source usage and direct waste headroom change once per verified draw.
    for port, change in prefix.get("inventoryDelta", {}).items():
        used[port] += change
    for port in candidate["ports"]:
        row = candidate.get("inventory", {}).get(str(port["id"]))
        if (row and row["availableUl"] is not None and row["name"] == port["name"]
                and row["role"] == port["role"]):
            row["availableUl"] -= used[port["id"]]
    model.serialize(candidate)
    return candidate


def _snapshot(path, run_id, nominal=None):
    raw = _read(path(".snapshot.json"), 3 * 1024 * 1024)
    digest = sha256(raw).hexdigest()
    _require(digest.encode("ascii") == _read(path(".snapshot.sha256"), 64))
    snapshot = _parse(raw)
    _require(snapshot["runId"] == run_id and snapshot["format"] == "microwell-run-archive"
             and snapshot["version"] == 1 and snapshot["appVersion"] in ("0.5.2", "0.6.0", "0.6.1", "0.6.2", "0.6.3", "0.6.4", "0.6.5","0.6.6","0.6.7","0.6.8","0.6.9","0.6.10","0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0")
             and snapshot["mode"] == "hardware-position-derived")
    original = snapshot["projectSnapshot"]
    if snapshot["appVersion"] not in ("0.6.1","0.6.2","0.6.3","0.6.4","0.6.5","0.6.6","0.6.7","0.6.8","0.6.9","0.6.10","0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0"):
        _require(all(s["type"] != "chip_rinse" for s in original["steps"]))
    model.serialize(original)
    executor.validate_project(original, snapshot["acknowledgements"], _usage=nominal)
    return snapshot, original, digest


def _log(path, original, version, nominal=None, *, run_id=None):
    raw_log = _read(path(".jsonl"), 16 * 1024 * 1024)
    _require(raw_log.endswith(b"\n") and raw_log.count(b"\n") <= 60000)
    events = [_parse(line) for line in raw_log.splitlines(keepends=True)]
    n, port, prefix = _boundary(original, events, version, nominal, run_id=run_id)
    summary = events[-1]["summary"]
    return n, port, prefix, summary, sha256(raw_log).hexdigest()


def _reviewed(recovery, candidate, log_digest, n, port):
    """A crash can leave read-only review receipts just before latch release."""
    _require(not recovery.get("recoveryEventsDamaged"))
    reviewing = released = False
    for entry in recovery.get("recoveryEvents", []):
        kind = entry["kind"]
        released = False
        if kind == "remaining_draft_review":
            _require(entry["nextStep"] == n+1 and entry["completedSteps"] == n
                     and entry["originalEventsSHA256"] == log_digest
                     and entry["candidateSHA256"] == sha256(encoded(candidate)).hexdigest())
            reviewing = True
        elif kind == "recovery_failed":
            reviewing = False
        elif kind == "recovery_verified":
            _require(reviewing and _zero(entry["pumpPositionUl"]) and entry["valvePort"] == port
                     and entry["wiring"] == "isolated" and entry["operatorConfirmed"] is True
                     and entry["originalAvailable"] is True and entry["connectionChanged"] is False
                     and _same(entry["connection"], executor.connection_details(candidate["hardware"])))
            reviewing, released = False, True
        else:
            raise ValueError("Unexpected recovery action")
    return released


def preview(runner, project, wiring, lang="zh"):
    """Read the archived evidence only. Never start, unlock or contact a device."""
    tr = pump036.Report(lang).tr
    result = dict(eligible=False, reason=tr("沒有待接續的自動流程。", "No interrupted run."),
                  run_id=None, completed=None, next_step=None, port=None, original=None, candidate=None)
    try:
        state = runner.snapshot()
        if not state.get("recoveryRequired"):
            return result
        result["reason"] = tr("無法核對上次流程的原始紀錄。請先檢查與復原。",
                              "Original run cannot be verified. Open recovery.")
        run_id = state["runId"]
        validate_run_id(run_id)
        result["run_id"] = run_id
        record, folder = runner.record, runner.record.directory
        _require(not rc._scope(folder, runner, tr) and not record.runs.is_symlink())
        def path(suffix):
            return record.runs / (run_id + suffix)
        nominal = {}
        snapshot, original, digest = _snapshot(path, run_id, nominal)
        result["original"] = original
        result["reason"] = tr("缺少原接線、設備或孔位對應證明，只能檢視原稿。",
                              "Original connections, devices or ports not verified. Review only.")
        _require(wiring == "isolated" and rc_steps.mapped(original))
        config = original["hardware"]
        executor._x1_profile(config, review=True)
        _require(snapshot["deviceIdentities"] == {"pump": list(executor.X1_PUMP),
                                                  "valve": list(manual034.TYPE_ONE)})
        _require(_same(state["interruptedConnection"], executor.connection_details(config)))
        # A transient adapter binding is present in the snapshot only. Never
        # import COM ports, capacities, tubing or port assignments over edits.
        live = deepcopy(project)
        live["hardware"].setdefault("usbPairing", config["usbPairing"])
        _require(unchanged(original, live))
        result["reason"] = tr("另有待核對的操作或復原紀錄，請先檢查與復原。",
                              "Another operation or recovery is pending. Open recovery.")
        markers = rc._markers(folder, tr)
        _require(markers == ((run_id + "\n").encode("ascii"), None, None))
        service_guard.require_clear(folder, tr)
        _require(not waste052._has(path(".manifest.json")))
        _require(not path(".recovery.jsonl").is_symlink())
        recovery = record._read_recovery(run_id)
        _require(not recovery.get("recoveryEventsDamaged"))
        result["reason"] = tr("步驟未完整結束或紀錄不足，無法續跑。請保留原稿，勿補打。",
                              "No verified step boundary. Keep the original. Do not repeat a dose.")
        n, port, prefix, summary, log_digest = _log(path, original, snapshot["appVersion"], nominal, run_id=run_id)
        if snapshot["appVersion"] in ("0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0"):
            from desktop.progress070 import verify_boundary
            verify_boundary(record,run_id,digest,log_digest)
        _require(all(_same(state[key], summary[key]) for key in (
            "stepId", "lastCompletedStepId", "pumpPositionUl", "valvePort", "phase")))
        if prefix.get("inventoryDelta"):
            _require(all(_same(state[key], summary[key]) for key in (
                "strokeIndex", "volumeToleranceUl", "volumeWarningCount", "formalVolumeUl",
                "displacedVolumeUl", "chipRinseVolumeUl")))
        candidate = _remainder(original, n, prefix)
        executor.validate_project(candidate, snapshot["acknowledgements"])
        _reviewed(recovery, candidate, log_digest, n, port)
        notice = tr(f"已完成第 {n} 步，核對後可載入第 {n+1} 步起的草稿。",
                    f"Step {n} complete. Verify to load a draft from step {n+1}.")
        if candidate["steps"][0]["type"] == "wait":
            notice += tr(" 等待時間將重新計算。", " The wait restarts in full.")
        elif candidate["steps"][0]["type"] == "checkpoint":
            notice += tr(" 將重新要求人工確認。", " Manual confirmation will be requested again.")
        result.update(eligible=True, reason=notice, completed=n, next_step=n+1, port=port,
                      candidate=candidate, proof=(digest, log_digest,
                      sha256(encoded(recovery)).hexdigest(), rc.service_token(folder)))
    except _BAD:
        pass
    return result


def approve(runner, project, wiring, previous, cancel, lang="zh", *, confirmed=False):
    """Verify and retire an interrupted latch read-only. Return an unstarted copy."""
    tr = pump036.Report(lang).tr
    if confirmed is not True or not isinstance(previous, dict) or previous.get("eligible") is not True:
        raise ValueError(tr("請先確認原流路、實際停機及機械零點。", "Confirm route, physical stop and reference first."))

    def recheck():
        manual034._wait(cancel, tr)
        check = preview(runner, project, wiring, lang)
        if not check["eligible"] or not _same(check, previous):
            raise ValueError(tr("紀錄或設定已變動，請重新核對。", "Record or settings changed. Recheck."))
        return check

    current = recheck()
    config = deepcopy(project["hardware"])
    config.setdefault("usbPairing", deepcopy(current["original"]["hardware"]["usbPairing"]))
    folder = runner.record.directory
    reading = rc.inspect(config, wiring, folder, runner, cancel, lang)
    ev = reading._evidence
    if (reading.kind != "run" or not reading.x1 or not reading.can_unlock or ev.offline
            or reading.port != current["port"] or ev.route_token or reading.alarm or reading.motion
            or reading.position != 0 or reading.target != 0 or ev.check.run_id != current["run_id"]):
        raise ValueError(tr("原孔位或零點未獲確認。保留中斷紀錄。", "Port or zero not confirmed. Lock retained."))

    def final_review(driver, port):
        # Under both the runner mutex and OS-level control lock, after two
        # additional zero readings. No recovery may alter the route in between.
        recheck()
        if (port != current["port"] or rc._markers(folder, tr) != ev.markers
                or waste052.token(folder, reading) or pump036._bind(config, False) != ev.check.binding
                or getattr(driver, "_identity", None) != {"pump": ev.check.pump, "valve": ev.check.valve}):
            raise ValueError(executor.IDENTITY_CHANGED)
        manual034._wait(cancel, tr)
        runner.record.record_recovery(current["run_id"], dict(
            kind="remaining_draft_review", time=executor.utc_time(), nextStep=current["next_step"],
            completedSteps=current["completed"], originalEventsSHA256=current["proof"][1],
            candidateSHA256=sha256(encoded(current["candidate"])).hexdigest()))
        manual034._wait(cancel, tr)

    runner.recover(config, wiring, True, allow_x1=True, before_release=final_review)
    return deepcopy(current["candidate"])


def _workspace(path):
    path = Path(path)
    folder = path.parent.parent
    _require(path == folder / "Desktop" / "workspace.json" and not path.is_symlink()
             and not path.parent.is_symlink() and not storage._backup(path).is_symlink()
             and not getattr(path.parent, "is_junction", lambda:False)())
    return path, folder


def _tag(run, n, port, candidate, digest, log_digest, epoch, transient, operator):
    # The snapshot and log remain in the run archive. Store references, not
    # another copy of the recipe, and never restore a COM port from the tag.
    return dict(version=1, run=run, port=port, step=n+1, snapshotSHA256=digest,
                eventsSHA256=log_digest, candidateSHA256=sha256(encoded(candidate)).hexdigest(),
                binding=deepcopy(candidate["hardware"]["usbPairing"]), epoch=epoch,
                transient=transient, operator=operator)


def stage_draft(path, project, data, offer):
    """Atomically store the proposed remainder *before* releasing the old lock.

    Leave both arguments alone. Pass the original project to approve() and
    adopt the returned (candidate, settings) only after a successful review.
    """
    path, folder = _workspace(path)
    runner = executor.Runner(storage=folder)
    record = runner.record
    record.acquire()
    try:
        _require(data.get("wiring","isolated") == "isolated" and "continued060" not in data)
        fresh = preview(runner, project, "isolated", data.get("lang","zh"))
        _require(fresh["eligible"] and isinstance(offer, dict)
                 and _same(dict(fresh, reason=None), dict(offer, reason=None)))
        candidate = fresh["candidate"]
        digest, log_digest, _, episode = fresh["proof"]
        tag = _tag(fresh["run_id"], fresh["completed"], fresh["port"], candidate,
                   digest, log_digest, episode[1], "usbPairing" not in project["hardware"],
                   project.get("experiment",{}).get("operator"))
        staged = deepcopy(data)
        staged["continued060"] = tag
        storage.save(path, candidate, staged)
        # Fail before unlocking if the staged file is unreadable or incomplete.
        saved, settings = storage._decode(path.read_bytes())
        _require(_same(saved, candidate) and _same(settings, staged))
        return candidate, staged
    finally:
        record.release()


def restore_draft(path, project, data, runner):
    """Resolve a crash on either side of approval, without writes or serial I/O."""
    if "continued060" not in data:
        return project, data, None
    tr = pump036.Report(data.get("lang","zh")).tr
    try:
        path, folder = _workspace(path)
        record = runner.record
        _require(not rc._scope(folder, runner, tr) and not record.runs.is_symlink()
                 and data.get("wiring","isolated") == "isolated")
        tag = data["continued060"]
        run_id = tag["run"]
        validate_run_id(run_id)
        def source(suffix):
            return record.runs / (run_id + suffix)
        _require(not waste052._has(source(".manifest.json"))
                 and not source(".recovery.jsonl").is_symlink())
        nominal = {}
        snapshot, original, digest = _snapshot(source, run_id, nominal)
        _require(rc_steps.mapped(original) and snapshot["deviceIdentities"] == {
            "pump": list(executor.X1_PUMP), "valve": list(manual034.TYPE_ONE)})
        executor._x1_profile(original["hardware"], review=True)
        n, port, prefix, _, log_digest = _log(source, original, snapshot["appVersion"], nominal, run_id=run_id)
        if snapshot["appVersion"] in ("0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7","0.7.8","0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0"):
            from desktop.progress070 import verify_boundary
            verify_boundary(record,run_id,digest,log_digest)
        candidate = _remainder(original, n, prefix)
        executor.validate_project(candidate, snapshot["acknowledgements"])
        _require(unchanged(candidate, project) and type(tag["transient"]) is bool)
        episode = rc.service_token(folder)
        expected = _tag(run_id, n, port, candidate, digest, log_digest, episode[1],
                        tag["transient"], tag["operator"])
        _require(_same(tag, expected))
        markers = rc._markers(folder, tr)
        state = runner.snapshot()
        if markers[0] is not None:
            # Approval has not committed. Reconstruct the complete *locked*
            # input for a fresh review. No step is runnable in this state.
            _require(markers[0] == (run_id+"\n").encode("ascii") and state.get("recoveryRequired")
                     and state.get("runId") == run_id)
            prior = deepcopy(original)
            if tag["transient"]:
                prior["hardware"].pop("usbPairing")
            if "experiment" in prior:
                prior["experiment"]["operator"] = tag["operator"]
            model.serialize(prior)
            settings = deepcopy(data)
            settings.pop("continued060")
            return prior, settings, None
        _require(not state.get("recoveryRequired") and markers == (None, None, None)
                 and not service_guard.pending(folder))
        recovery = record._read_recovery(run_id)
        _require(_reviewed(recovery, candidate, log_digest, n, port))
        reason = tr(f"已還原自第 {n+1} 步起的接續草稿，請核對設備後手動啟動。",
                    f"Draft restored from step {n+1}. Verify the devices and start manually.")
        offer = dict(eligible=True, reason=reason, run_id=run_id, completed=n, next_step=n+1,
                     port=port, original=original, candidate=candidate, restored=True)
        return project, data, offer
    except _BAD as exc:
        raise ValueError(tr("接續草稿與原紀錄不符，請核對設備與實驗紀錄，勿重複注入。",
                            "Continuation draft does not match the archive. Check devices and history. Do not repeat a dose.")) from exc
