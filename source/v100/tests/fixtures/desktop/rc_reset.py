"""Explicitly restart a local rehearsal. Never invoke a driver or hardware recovery."""
from __future__ import annotations

import json
from pathlib import Path
import stat
from uuid import uuid4

import executor
import manual034
from desktop import bench040
from run_record import RunRecord, encoded, validate_run_id, write_new


_IDS = {"pump": [128, 4, 512, 256, 0], "valve": [128, 4, 1, 256, 0]}
_ENDPOINTS = bench040.configure({})
_PAIR = {
    key: dict(settings, serial_number="SIM-" + key.upper(), vid=0, pid=0,
              location="OFFLINE-" + key.upper(), hardware_id="SIM-" + key.upper())
    for key, settings in _ENDPOINTS.items()
}


def _require(ok):
    if not ok:
        raise ValueError("Invalid or unavailable virtual session")


def _local(path, *, directory=False, optional=False):
    """Do not follow a link, junction or shared file out of the simulator."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        if optional:
            return False
        raise
    _require(not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))
    _require(stat.S_ISDIR(info.st_mode) if directory else
             stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return True


def _session(folder, runner, bench):
    _require(bench is bench040 and bench040.offline_only() and type(runner) is executor.Runner)
    rig = bench040._current()
    record = runner.record
    _require(type(rig) is bench040._Bench and type(record) is RunRecord)
    _require(folder.is_absolute() and folder.name == "MicrowellFlowPreview040")
    _local(folder, directory=True)
    _require(folder.resolve(strict=True).name == folder.name and
             record.directory == folder and record.runs == folder / "runs" and
             record.marker == folder / "interrupted.run" and
             rig.path == folder / "bench040-offline.json")
    _local(folder / "control.lock", optional=True)
    return rig, record


def _markers(record, state):
    """Match persisted identities to the built-in fictional pair, not a UI selection."""
    run_id = None
    files = {}
    if _local(record.marker, optional=True):
        _require(record.marker.stat().st_size <= 100)
        raw = record.marker.read_bytes()
        run_id = raw.decode("ascii").strip()
        validate_run_id(run_id)
        _require(state.get("recoveryRequired") is True and state.get("runId") == run_id)
        _local(record.runs, directory=True)
        for suffix in (".snapshot.json", ".snapshot.sha256", ".jsonl"):
            _local(record.runs / (run_id + suffix))
        _local(record.runs / (run_id + ".recovery.jsonl"), optional=True)
        _require(not _local(record.runs / (run_id + ".manifest.json"), optional=True))
        connection = dict(_ENDPOINTS, usbPairing=_PAIR)
        _require(record.read_connection(run_id) == connection == state.get("interruptedConnection"))
        _require(record.read_identities(run_id) == _IDS)
        files[record.marker] = raw
    else:
        _require(state.get("recoveryRequired") is False)

    pump = record.directory / manual034.PUMP_PENDING
    valve = record.directory / manual034.PENDING
    for path in (pump, valve):
        if not _local(path, optional=True):
            continue
        _require(path.stat().st_size <= 65536)
        raw = path.read_bytes()
        data = json.loads(raw)
        if path == pump:
            only = data["standalone"]
            _require(type(only) is bool and data["run_id"] == run_id)
            _require(data["identities"] == [_IDS["pump"], None if only else _IDS["valve"]])
            _require(data["binding"] == ({"pump": _PAIR["pump"]} if only else _PAIR))
            _require((only and data["port"] is None and not run_id) or
                     (not only and type(data["port"]) is int and 1 <= data["port"] <= 8))
        else:
            _require(not files and data["binding"] == _PAIR)
            _require(all(type(data[k]) is int and low <= data[k] <= 8
                         for k, low in (("from", 0), ("target", 1))))
        files[path] = raw
    return run_id, files


def _commit(folder, runner, rig, record):
    run_id, files = _markers(record, runner.status)
    before = {"reading": rig.reading.copy(), "stop_mode": rig.stop_mode}
    if _local(rig.path, optional=True):
        _require(rig.path.stat().st_size <= 65536 and json.loads(rig.path.read_bytes()) == before)
    reading = dict(bench040.example("normal"), writes=rig.reading["writes"])
    after = {"reading": reading, "stop_mode": "stale"}
    history = folder / "simulation-resets"
    history.mkdir(exist_ok=True)
    _local(history, directory=True)
    backup = history / uuid4().hex
    backup.mkdir()
    _local(backup, directory=True)
    event = dict(kind="simulation_reset_requested", time=executor.utc_time(), simulationOnly=True,
                 resetId=backup.name, fromUl=before["reading"]["position"],
                 valvePort=before["reading"]["port"])
    write_new(backup / "request.json", encoded(dict(event, runId=run_id, before=before)))
    write_new(backup / "next.json", encoded(after))
    write_new(backup / "previous.json", encoded(before))
    if run_id:
        record.record_recovery(run_id, event)
    # Data is durable before retiring a latch. Archive the automatic marker last
    # so a failed drain reset always leaves the automatic run blocked.
    _require(bench040._current() is rig and _markers(record, runner.status) == (run_id, files))
    (backup / "next.json").replace(rig.path)
    archived = []
    try:
        for path in reversed(files):
            path.rename(backup / path.name)
            archived.append(path)
    except OSError:
        for path in reversed(archived):
            (backup / path.name).rename(path)
        (backup / "previous.json").replace(rig.path)
        raise
    rig.reading, rig.stop_mode = reading, "stale"
    runner.last_read.clear()
    runner._run_identities = None
    runner.status = dict(runner.idle_status(), pumpPositionUl=0, valvePort=2)
    return runner.snapshot()


def reset(folder, runner, *, confirmed, bench, lang="zh"):
    """Only the confirmed, idle virtual workspace can reset. Return the new UI snapshot."""
    try:
        _require(confirmed is True)
        folder = Path(folder)
        rig, record = _session(folder, runner, bench)
        with runner.lock, rig.lock:
            runner._require_inactive()
            _require(rig.stroke is None and rig.reading["motion"] == 0 and
                     record.log is None and record.lock is None)
            record.acquire()
            try:
                _require(_session(folder, runner, bench) == (rig, record))
                return _commit(folder, runner, rig, record)
            finally:
                record.release()
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, RecursionError,
            executor.ExecutionError) as exc:
        raise ValueError("無法重設。請確認已停止演練，並檢查模擬工作區及中斷紀錄。"
                         if lang == "zh" else
                         "Reset unavailable. Stop the rehearsal and check the simulation workspace and records.") from exc
