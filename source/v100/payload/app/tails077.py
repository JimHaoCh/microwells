"""Passive per-dispense diagnostics. Never a source of control or recovery evidence.

The worker hands off immutable RTU records, never waits for disk during a run,
and never reopens a port. Only the writer formats frames and touches files.
A short stroke includes all its exchanges, never the previous stroke. After
a fault, normal STOP and subsequent checks belong to the interrupted stroke.
"""
from collections import deque
from hashlib import sha256
import json
from pathlib import Path
from queue import SimpleQueue
from threading import Thread
from uuid import uuid4

import wire063
from run_record import encoded, validate_run_id, write_new

SPAN = 5_000_000_000
FORMAT = 'microwell-dispense-tail'


def directory(root, run_id, create=False):
    validate_run_id(run_id)
    return _folder(root, ('Diagnostics', run_id), create)


def _folder(root, parts, create):
    p = Path(root)
    for part in parts:
        p = p / part
        if p.is_symlink() or p.is_junction():
            raise OSError("Linked diagnostic directory")
        if create:
            p.mkdir(exist_ok=True)
    return p


def _name(index):
    return f'dispense-{index:06d}.json'


def read(path, run_id):
    """Read a bounded diagnostic copy. Never import it as motion evidence."""
    validate_run_id(run_id)
    path = Path(path)
    if path.is_symlink() or path.parent.name != run_id or not path.is_file():
        raise ValueError("Invalid diagnostic path")
    with path.open('rb') as f:
        raw = f.read(8 * 1024 * 1024)
        if f.read(1):
            raise ValueError("Oversized diagnostic")
    doc = json.loads(raw)
    if (not isinstance(doc, dict) or doc.get('format') != FORMAT or doc.get('schema') != 1
            or doc.get('runId') != run_id or type(doc.get('strokeIndex')) is not int
            or _name(doc['strokeIndex']) != path.name or doc.get('windowMs') != 5000
            or type(doc.get('captureIssue')) is not bool or not isinstance(doc.get('wireTrace'),list)
            or doc.get('outcome') not in ('verified', 'reviewed', 'fault', 'stopped')
            or raw != encoded(doc) or doc.get('sha256') != sha256(encoded(
                {key:value for key,value in doc.items() if key != 'sha256'})).hexdigest()):
        raise ValueError("Invalid dispense diagnostic")
    return doc


def _write(folder, doc, records):
    """Publish only closed, flushed files. Never replace a prior stroke."""
    out = directory(folder, doc['runId'], create=True) / _name(doc['strokeIndex'])
    _save(out, doc, records)


def _save(out, doc, records):
    if out.exists() or out.is_symlink():
        raise OSError("Existing diagnostic")
    rows, before = [], []
    if records:
        end = records[-1][0]
        for at, row in records:
            item = wire063._row(*row)
            item.update(txOffsetNs=at-row[3]-end, endOffsetNs=at-end)
            (rows if at >= end-SPAN else before).append(item)
    doc.update(wireTrace=rows, preStopTrace=before, windowMs=5000,
               windowEndAt=rows[-1]['endAt'] if rows else None)
    doc['sha256'] = sha256(encoded(doc)).hexdigest()
    tmp = out.with_suffix('.part')
    write_new(tmp, encoded(doc))
    tmp.rename(out)


class _Window:
    def reset(self):
        self.rows = deque()
        self.lost = self.stopping = False

    def add(self, row, tick):
        if self.meta is None:
            return
        # Raw data is appended only after all request/response processing.
        # A transaction spanning the cutoff is included intact. Clock changes
        # cannot shift the window. Keep the 5 s before a STOP as extra context.
        at = tick + row[3]
        if self.rows and (tick < self.rows[-1][0] or row[0] != self.rows[-1][1][0]+1):
            self.lost = True
        self.rows.append((at, row))
        if row[5][1:6] == b'\x06\x00\x08\x00\x00':
            self.stopping = True
        if not self.stopping:
            while self.rows[0][0] < at - SPAN:
                self.rows.popleft()

class Recorder(_Window):
    def __init__(self, root, run_id, version):
        validate_run_id(run_id)
        self.root, self.run_id, self.version = root, run_id, version
        self.meta = None
        self.attempted = self.saved = self.ok = 0
        # Each entry represents a whole stroke. The runner bounds validated
        # jobs to 10,000 actions (at most 2,500 discharges). No fixed-size
        # tail silently drops early strokes or frames at increased poll rates.
        self.outbox = SimpleQueue()
        self.writer = Thread(target=self._write_all, name='Dispense diagnostics', daemon=True)
        self.writer.start()

    def begin(self, status, port, start, goal, rate):
        self.attempted += 1
        self.reset()
        self.meta = dict(format=FORMAT, schema=1, appVersion=self.version, runId=self.run_id,
                         strokeIndex=status['strokeIndex'], stepId=status['stepId'],
                         phase=status['phase'], portId=port, fromUl=start, requestedUl=goal,
                         flowUlMin=rate)

    def finish(self, outcome, level=0):
        if self.meta is not None:
            meta, self.meta = self.meta, None
            meta.update(outcome=outcome, reviewLevel=level, captureIssue=self.lost or not self.rows)
            self.outbox.put((meta, self.rows))
            self.rows = None

    def _write_all(self):
        for doc, rows in iter(self.outbox.get, None):
            try:
                _write(self.root, doc, rows)
                self.saved += 1
                if not doc['captureIssue']:
                    self.ok += 1
            except Exception:
                # No storage or formatting failure can affect the RTU worker.
                pass

    def close(self, state):
        try:
            self.finish(state if state in ('stopped','fault') else 'fault')
        finally:
            self.outbox.put(None)
            # Called only AFTER the run result / STOP outcome. A blocked disk
            # must not indefinitely prevent a subsequent equipment review.
            self.writer.join(2)
        ok = self.ok
        return dict(attempted=self.attempted, saved=self.saved, issues=self.attempted-ok)


def begin_action(root, version, action, port, start, target, rate, origin):
    """An auxiliary worker has no run recorder. Never replace an active one.

    Separate operation IDs prevent manual and service activity from being
    counted as experiment strokes. A Hard Return is an optical command only:
    its raw start and command words are not volumes.
    """
    try:
        if wire063.active():
            return
        window = _Window()
        window.reset()
        window.root = root
        window.meta = dict(format='microwell-action-tail', schema=1, appVersion=version,
                           operationId=str(uuid4()), action=action, originRunId=origin,
                           portId=port, startRaw=start, requestedRaw=target)
        if action not in ('home','station_home'):
            window.meta['flowUlMin'] = rate
        wire063.start()
        try:
            wire063.attach_dispenses(window)
            return window
        except Exception:
            wire063.discard()
    except Exception:
        return None


def _save_action(window):
    try:
        meta = window.meta
        group = 'Manual' if meta['action']=='manual_dispense' else 'Service'
        parent = _folder(window.root, ('Diagnostics',group,meta['operationId']), True)
        _save(parent / 'action.json', meta, window.rows)
    except Exception:
        pass  # Independent diagnostics cannot invalidate or unlock an action.


def end_action(window, report, success):
    """Called after the original STOP/error handling. No target, no file."""
    if window is None:
        return
    try:
        wire063.discard()
        if not report.target_sent:
            return
        window.meta.update(outcome='readback' if success else 'unconfirmed',
                           captureIssue=window.lost or not window.rows)
        worker = Thread(target=_save_action, args=(window,), daemon=True,
                        name='Manual/service diagnostics')
        worker.start()
        # Never let slow storage hold up a service warning or another review.
        worker.join(0.05)
    except Exception:
        pass
