"""Atomic desktop state and export destination checks. No device I/O."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from desktop import model


def _replace(dest, payload):
    """Commit only after the entire staged file has reached disk."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    stream = NamedTemporaryFile(dir=dest.parent, delete=False)
    try:
        with stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, dest)
    finally:
        Path(stream.name).unlink(missing_ok=True)


def save_file(dest, text):
    _replace(Path(dest), text.encode("utf-8"))


def require_export_path(path, state_dir):
    """Reject the whole private state tree, including aliases to its files."""
    target, root = Path(path), Path(state_dir)
    error = "Choose a location outside the application data folder."
    try:
        resolved, protected = target.resolve(), root.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(error) from exc
    if target.absolute().is_relative_to(root.absolute()) or resolved.is_relative_to(protected):
        raise ValueError(error)
    # Path.resolve follows symlinks and Windows junctions, but not hard links.
    # Avoid walking a potentially large archive for ordinary destinations.
    if resolved.is_file() and resolved.stat().st_nlink > 1:
        if any(p.is_file() and p.samefile(resolved) for p in protected.rglob("*")):
            raise ValueError(error)
    return resolved


def _backup(path):
    return path.with_suffix(".backup.json")


def _read(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _settings(data):
    if not isinstance(data, dict) or data.get("lang", "zh") not in ("zh", "en"):
        raise ValueError("Invalid desktop settings")
    if data.get("wiring", "isolated") not in ("shared", "isolated"):
        raise ValueError("Invalid wiring")
    for key in ("history", "legacyHistory", "profiles", "acceptance", "templates"):
        rows = data.get(key, [])
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValueError("Invalid local records")


class _UnsupportedVersion(ValueError):
    """Do not replace a workspace created by a newer application."""


def _decode(payload):
    try:
        value = json.loads(payload.decode("utf-8-sig"), object_pairs_hook=model._unique)
        if not isinstance(value, dict) or value.get("format") != "microwell-desktop":
            raise ValueError("Unrecognized settings")
        version = value.get("version")
        if type(version) is int and version > 1:
            raise _UnsupportedVersion("Unsupported workspace version")
        if type(version) is not int or version != 1:
            raise ValueError("Invalid workspace version")
        draft = json.dumps(value["draft"], ensure_ascii=False, allow_nan=False)
        project = model.parse(draft, allow_empty=True)
        data = value["settings"]
        _settings(data)
        # Reject non-finite numeric values and lone surrogates before rotation.
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return project, data
    except (LookupError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid desktop workspace") from exc


def save(dest, project, data):
    """Keep the previous valid revision. Repeated closes must not rotate it away."""
    dest = Path(dest)
    backup = _backup(dest)
    _settings(data)
    raw = model.serialize(project, allow_empty=True)
    value = dict(format="microwell-desktop", version=1, draft=json.loads(raw), settings=data)
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    current = _read(dest)
    previous = _read(backup)
    if current is None:
        if previous is not None:
            # The live file vanished during this session. Require recovery first.
            raise ValueError("Workspace missing. Reopen the application to recover the backup.")
        _replace(backup, payload)
        try:
            _replace(dest, payload)
        except OSError:
            backup.unlink(missing_ok=True)
            raise
        return

    # Fail closed on external corruption. Never rotate bad bytes into the backup.
    _decode(current)
    if previous is not None and previous != current:
        try:
            _decode(previous)
        except _UnsupportedVersion:
            raise
        except ValueError:
            previous = None
    if current == payload:
        if previous is None:
            _replace(backup, current)
        return
    if previous != current:
        _replace(backup, current)
    try:
        _replace(dest, payload)
    except OSError:
        # If replacement was denied, keep the earlier distinct revision too.
        # A failed rollback still leaves a validated copy of the live file.
        if previous is not None and previous != current:
            try:
                _replace(backup, previous)
            except OSError:
                pass
        raise


def load_workspace(path):
    """Return (draft, settings, recovered). Only first use gets a new example."""
    path = Path(path)
    current = _read(path)
    if current is not None:
        try:
            project, data = _decode(current)
            return project, data, False
        except _UnsupportedVersion:
            raise
        except ValueError:
            pass

    previous = _read(_backup(path))
    if previous is None:
        if current is None:
            return model.default_project(), {}, False
        raise ValueError("Invalid workspace. No backup is available.")
    try:
        project, data = _decode(previous)
    except ValueError as exc:
        raise ValueError("Workspace and backup cannot be loaded.") from exc
    if current is not None:
        _replace(path.with_suffix(f".corrupt-{uuid4().hex}.json"), current)
    _replace(path, previous)
    return project, data, True


def load(path):
    """Compatibility reader for callers expecting only draft and settings."""
    project, data, _ = load_workspace(path)
    return project, data
