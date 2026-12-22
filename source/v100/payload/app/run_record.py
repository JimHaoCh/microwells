"""Per-user run snapshots, append-only events and a hardware interruption latch."""
from __future__ import annotations

from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import telemetry063
import zero064
import endpoint066
import poststop066
import wire063


def state_directory() -> Path:
    base = os.environ.get("LOCALAPPDATA") if sys.platform == "win32" else os.environ.get("XDG_STATE_HOME")
    return (Path(base) if base else Path.home() / ".local" / "state") / "MicrowellFlow"


def encoded(data):
    return (json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def write_new(path, data):
    with path.open("xb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())


def file_sha256(path):
    result = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(65536), b""):
            result.update(chunk)
    return result.hexdigest()


def manual_epoch(folder):
    path = Path(folder) / "manual070.epoch"
    if path.is_symlink():
        raise OSError("Invalid manual operation record")
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return None
    if size != 32 or not path.is_file():
        raise OSError("Invalid manual operation record")
    return file_sha256(path)


def invalidate_drafts(folder):
    """Called under the hardware lock, before manual intent or movement.
    No device write if this invalidation fails. Keep the service epoch separate.
    """
    path = Path(folder) / "manual070.epoch"
    if path.is_symlink():
        raise OSError("Invalid manual operation record")
    nonce = os.urandom(32)
    temp = path.with_name(nonce.hex()+".epoch.part")
    write_new(temp, nonce)
    temp.replace(path)
    if manual_epoch(folder) != hashlib.sha256(nonce).hexdigest():
        raise OSError("Manual operation record unavailable")


def validate_run_id(run_id):
    # Only generated, canonical UUIDs become filenames, never experiment or chip IDs.
    if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", run_id):
        raise ValueError("Invalid run ID.")


class RunRecord:
    """Keep the marker across crashes. The OS releases the lock on process exit."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.runs = self.directory / "runs"
        self.marker = self.directory / "interrupted.run"
        self.lock = None
        self.log = None

    def acquire(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        handle = (self.directory / "control.lock").open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            handle.close()
            raise
        self.lock = handle

    def prepare(self, snapshot):
        """Save the exact accepted job before preflight, without authorizing motion."""
        run_id = snapshot["runId"]
        validate_run_id(run_id)
        self.runs.mkdir(exist_ok=True)
        data = encoded(snapshot)
        write_new(self.runs / (run_id + ".snapshot.json"), data)
        self.snapshot_hash = hashlib.sha256(data).hexdigest()
        # A fault or power loss can prevent creation of the final manifest.
        # Save a separate digest for comparing connections on a later launch.
        write_new(self.runs / (run_id + ".snapshot.sha256"), self.snapshot_hash.encode("ascii"))
        self.events_hash = hashlib.sha256()
        self.count = 0
        self.terminal_written = False
        self.run_id = run_id
        self.log = (self.runs / (run_id + ".jsonl")).open("xb")

    def begin(self, run_id):
        write_new(self.marker, (run_id + "\n").encode("ascii"))

    def append(self, entry):
        if self.log is not None:
            data = encoded(entry)
            self.log.write(data)
            self.log.flush()
            self.events_hash.update(data)
            self.count += 1
            self.terminal_written = entry.get("summary", {}).get("state") == "completed"

    def sync_stroke(self):
        """A receipt is durable before authorizing the next movement."""
        if not self.log:
            raise OSError("Missing run log")
        self.log.flush()
        os.fsync(self.log.fileno())

    def seal_progress(self):
        """Seal an interrupted log separately. This does not clear a marker
        or create a successful-run manifest, and cannot authorize motion."""
        self.sync_stroke()
        rid = self.run_id
        if self.marker.read_bytes() != (rid+"\n").encode("ascii"):
            raise OSError("Run lock changed")
        epoch = self.directory / "recovery051.epoch"
        if epoch.is_symlink():
            raise OSError("Invalid recovery epoch")
        stamp = file_sha256(epoch) if epoch.exists() else None
        packet = dict(runId=rid, eventCount=self.count, snapshotSHA256=self.snapshot_hash,
                      eventsSHA256=self.events_hash.hexdigest(), serviceEpoch=stamp,
                      manualEpoch=manual_epoch(self.directory))
        write_new(self.runs / (rid + ".progress.json"),
                  encoded(dict(progress=packet, sha256=hashlib.sha256(encoded(packet)).hexdigest())))

    def complete(self):
        """Seal the snapshot and terminal event before unlocking hardware.

        Recovery runs have no open log and only clear the hardware latch. They
        must never convert an interrupted archive into a successful one.
        """
        if self.log is not None:
            self.log.flush()
            os.fsync(self.log.fileno())
            manifest = {"runId": self.run_id, "eventCount": self.count,
                        "snapshotSHA256": self.snapshot_hash, "eventsSHA256": self.events_hash.hexdigest()}
            if (not self.terminal_written
                    or file_sha256(self.runs / (self.run_id + ".snapshot.json")) != manifest["snapshotSHA256"]
                    or file_sha256(self.runs / (self.run_id + ".jsonl")) != manifest["eventsSHA256"]):
                raise OSError("The saved run files could not be verified.")
            path = self.runs / (self.run_id + ".manifest.json")
            data = encoded(manifest)
            write_new(path, data)
            if path.read_bytes() != data:
                raise OSError("The run manifest could not be verified.")
        self.marker.unlink(missing_ok=True)
        # Only after release. Never write diagnostic exports in the middle
        # of a reserved valve switch, home, STOP or verification.
        if self.log is None:
            rid = getattr(self, '_export_review077', None)
            self._export_review077 = self._export_ok077 = None
            if rid is not None:
                try:
                    import bundle077
                    self._export_ok077 = (rid, bundle077.publish(self, rid))
                except Exception:
                    self._export_ok077 = (rid, False)

    def read_identities(self, run_id):
        """Return verified historic IDs for comparison only. Missing != corrupt."""
        validate_run_id(run_id)
        digest = (self.runs / (run_id + ".snapshot.sha256")).read_bytes()
        raw = (self.runs / (run_id + ".snapshot.json")).read_bytes()
        if hashlib.sha256(raw).hexdigest().encode("ascii") != digest:
            raise ValueError("Invalid run snapshot checksum.")
        snapshot = json.loads(raw)
        if not isinstance(snapshot, dict) or snapshot.get("runId") != run_id:
            raise ValueError("Invalid run ID.")
        if "deviceIdentities" not in snapshot:
            return None
        ids = snapshot["deviceIdentities"]
        if (not isinstance(ids, dict) or set(ids) != {"pump", "valve"}
                or any(not isinstance(row, list) or len(row) != 5
                       or any(type(word) is not int or not 0 <= word <= 65535 for word in row)
                       for row in ids.values())):
            raise ValueError("Invalid device identity record.")
        return ids

    def read_connection(self, run_id):
        """Only compare a checksummed snapshot. Never use this to configure hardware."""
        validate_run_id(run_id)
        try:
            digest = (self.runs / (run_id + ".snapshot.sha256")).read_bytes()
            raw = (self.runs / (run_id + ".snapshot.json")).read_bytes()
            if hashlib.sha256(raw).hexdigest().encode("ascii") != digest:
                return None
            snapshot = json.loads(raw)
            if snapshot["runId"] != run_id:
                return None
            hardware = snapshot["projectSnapshot"]["hardware"]
            connection = {key: hardware[key] for key in ("pump", "valve")}
            if "usbPairing" in hardware:
                connection["usbPairing"] = hardware["usbPairing"]
            if all(isinstance(value, dict) for value in connection.values()):
                return connection
        except (OSError, KeyError, TypeError, ValueError, RecursionError):
            pass  # Legacy or damaged snapshot. No original connection inferred.
        return None

    def record_recovery(self, run_id, entry):
        """Append under the caller's control lock. Only the caller clears the latch."""
        validate_run_id(run_id)
        if self.lock is None or self.log is not None or self.marker.read_bytes().strip() != run_id.encode("ascii"):
            raise OSError("The interrupted run changed before recovery.")
        if not isinstance(entry, dict) or entry.get("runId", run_id) != run_id:
            raise ValueError("Invalid recovery event.")
        event = {**entry, "runId": run_id}
        data = encoded({"entry": event, "sha256": hashlib.sha256(encoded(event)).hexdigest()})
        self.runs.mkdir(exist_ok=True)
        with (self.runs / (run_id + ".recovery.jsonl")).open("a+b") as log:
            # A torn final line must not consume the next attempt or become valid.
            if log.seek(0, os.SEEK_END):
                log.seek(-1, os.SEEK_END)
                if log.read(1) != b"\n":
                    log.write(b"!\n")
            log.write(data)
            log.flush()
            os.fsync(log.fileno())
        self._export_review077 = run_id if entry.get("kind") == "recovery_verified" else None

    def _read_recovery(self, run_id):
        events = []
        damaged = False
        try:
            with (self.runs / (run_id + ".recovery.jsonl")).open("rb") as log:
                for line in log:
                    try:
                        record = json.loads(line)
                        entry = record["entry"]
                        if (line.endswith(b"\n") and entry["runId"] == run_id
                                and record["sha256"] == hashlib.sha256(encoded(entry)).hexdigest()):
                            events.append(entry)
                            continue
                    except (ValueError, TypeError, KeyError, RecursionError):
                        pass
                    damaged = True
        except FileNotFoundError:
            return {}  # No recovery attempts, including older records.
        except OSError:
            damaged = True
        result = {"recoveryEvents": events}
        if damaged or not events:
            result["recoveryEventsDamaged"] = True
        return result

    def read_interruption(self, run_id):
        """Project historical evidence only. Never restore live controls or a pending gate."""
        validate_run_id(run_id)
        recent = deque(maxlen=20)
        truncated = False
        last = None
        try:
            if not self.interrupted(run_id):
                return {}
            with (self.runs / (run_id + ".jsonl")).open("rb") as log:
                # Long pulsed runs can have many thousands of events. Bound startup I/O.
                tail = 256 * 1024
                if log.seek(0, os.SEEK_END) > tail:
                    log.seek(-tail, os.SEEK_END)
                    log.readline()
                    truncated = True
                else:
                    log.seek(0)
                for line in log:
                    last = None
                    try:
                        event = json.loads(line)
                        if not line.endswith(b"\n") or not isinstance(event, dict):
                            truncated = True
                            continue
                        # Reject non-finite numbers and damaged Unicode before returning to HTTP.
                        encoded(event)
                    except (TypeError, ValueError, RecursionError):
                        truncated = True
                        continue
                    summary = event.get("summary")
                    if isinstance(summary, dict) and summary.get("state") == "completed":
                        truncated = True  # A completion event alone does not prove success.
                        continue
                    last = event
                    truncated |= len(recent) == recent.maxlen
                    recent.append({k: v for k, v in event.items()
                                   if k in ("time", "kind", "message", "stepId", "elapsedSeconds")
                                   and type(v) in (int, float, str)})
        except (OSError, UnicodeError):
            return {}
        result = {"events": list(recent), "eventsTruncated": truncated}
        if last and last.get("kind") == "motion_intent":
            # A killed launcher may have logged an intent and no result. Do not
            # promote this to a device position or an executed motion.
            if last.get("motion") in ("aspirate", "dispense", "select") and type(last.get("portId")) is int:
                result.update(lastPlannedMotion=last["motion"], lastPlannedPort=last["portId"])
        if last and last.get("interrupted") is True:
            summary = last.get("summary")
            if isinstance(summary, dict) and summary.get("state") in ("fault", "stopped"):
                for key in ("stepId", "error", "phase", "stopRequestedAt", "stopResultAt",
                            "interruptedMotion", "stopError", "lastCompletedStepId", "faultDevice",
                            "endedAt", "lastPumpSampleAt", "lastValveSampleAt", "pumpVerification"):
                    value = summary.get(key, last.get(key))
                    if isinstance(value, str):
                        result[key] = value
                for key in ("stopAttempted", "stopAcknowledged", "stopWritePrevented", "autoP8HomeUnconfirmed"):
                    if type(summary.get(key)) is bool:
                        result[key] = summary[key]
                for key in ("elapsedSeconds", "pumpPositionUl", "valvePort", "formalVolumeUl",
                            "displacedVolumeUl", "primeDischargedUl", "interruptedPort", "requestedTargetUl",
                            "chipRinseVolumeUl", "pumpTargetUl", "pumpMotion", "pumpReadRetries"):
                    if type(summary.get(key)) in (int, float) and summary[key] >= 0:
                        result[key] = summary[key]
                if type(summary.get("strokeIndex")) is int and summary["strokeIndex"]>0:
                    result["strokeIndex"] = summary["strokeIndex"]
                telemetry063.restore(summary,result)
                zero064.restore(summary,result)
                if summary.get("level2Blocked") or summary.get("level2Review"):
                    result["level2Blocked"]=True
                poststop066.restore(summary,result)
                endpoint066.restore(summary,result)
                trace=wire063.checked(summary.get("wireTrace"))
                if trace:
                    result["wireTrace"]=trace
                for key, spec in (
                    ("faultTransaction", {"function": int, "register": int, "count": int, "errorClass": str,
                                          "noReply": bool, "mayHaveExecuted": bool}),
                    ("pumpEndpointCheck", {"register": int, "stepId": str, "port": int, "targetUl": int,
                                           "positionUl": int, "motion": int, "strokeIndex": int,
                                           "reason": str, "elapsedMs": float, "budgetMs": float}),
                    ("postStopReadback", {"reportedStopped": bool, "samples": int, "pumpMotion": int,
                                         "time": str, "error": str})):
                    raw = summary.get(key)
                    if isinstance(raw, dict):
                        value = {k: raw[k] for k, typ in spec.items() if type(raw.get(k)) is typ}
                        if value:
                            result[key] = value
        return result

    def read(self, run_id):
        """Check both files before reporting completeness, even on a later launch."""
        validate_run_id(run_id)
        raw = (self.runs / (run_id + ".snapshot.json")).read_bytes()
        snapshot = json.loads(raw)
        if not isinstance(snapshot, dict) or snapshot.get("runId") != run_id:
            raise ValueError("Invalid run ID.")
        # Recovery attempts are separate evidence, outside the run manifest.
        recovery = self._read_recovery(run_id)
        events, digest = [], hashlib.sha256()
        try:
            with (self.runs / (run_id + ".jsonl")).open("rb") as log:
                for line in log:
                    if not line.endswith(b"\n"):
                        break  # A crash may leave an unterminated final event.
                    entry = json.loads(line)
                    if not isinstance(entry, dict):
                        break
                    events.append(entry)
                    digest.update(line)
                else:
                    expected = {"runId": run_id, "eventCount": len(events),
                                "snapshotSHA256": hashlib.sha256(raw).hexdigest(),
                                "eventsSHA256": digest.hexdigest()}
                    manifest = json.loads((self.runs / (run_id + ".manifest.json")).read_bytes())
                    summary = events[-1].get("summary") if events else None
                    if (isinstance(summary, dict) and summary.get("state") == "completed"
                            and expected == manifest and not self.interrupted(run_id)):
                        return {**snapshot, **recovery, "events": events, "archiveState": "complete",
                                "summary": summary, "manifest": manifest}
        except (OSError, ValueError):
            # Keep every recoverable complete event. Never infer success from
            # the final event alone, or from a now-cleared recovery latch.
            pass
        return {**snapshot, **recovery, "events": events, "archiveState": "incomplete",
                "summary": events[-1].get("summary") if events else None}

    def interrupted(self, run_id):
        try:
            return self.marker.read_text(encoding="ascii").strip() == run_id
        except FileNotFoundError:
            return False

    def release(self):
        try:
            if self.log is not None:
                self.log.close()
        finally:
            self.log = None
            if self.lock is not None:
                self.lock.close()
                self.lock = None
