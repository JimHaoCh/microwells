"""Passive, worker-owned RTU windows. No requests, waits or storage during motion.
A window starts before the speed command and closes at the confirmed endpoint.
On fault it remains open through the existing STOP and post-STOP observations.
"""
from collections import deque
from datetime import datetime, timezone
from hashlib import sha256
import json
import re

LIMIT, HEAD, TAIL = 48, 16, 224


def encoded(x):
    return json.dumps(x, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(',', ':')).encode('utf-8')


class Observer:
    def __init__(self):
        self.windows = deque(maxlen=LIMIT)
        self.active = None
        self.count = 0
        self.lost = False
        # A short worker-local scope around ONE deliberately scheduled poll.
        # Only an actual on-wire position query is tagged. No retry, stop,
        # unplanned control check or historical split is classified by shape.
        self.method = None
        try:
            from stats070 import Counter
            self.counter = Counter()
        except Exception:
            self.counter = None

    def _stats(self, name, *values):
        try:
            if self.counter is not None:
                getattr(self.counter,name)(*values)
        except Exception:
            # Statistics never replace, invalidate or delay existing evidence.
            self.counter = None

    def begin(self, start, goal, rate, valve):
        try:
            if self.active is not None:
                self.lost = True
            self.count += 1
            self.active = dict(index=self.count, start=int(start), goal=int(goal), rate=int(rate),
                               valve=int(valve), accepted=None, head=[], tail=deque(maxlen=TAIL),
                               writes=[], errors=0, transactions=0)
            self.windows.append(self.active)
            self._stats("begin", self.active)
        except Exception:
            self.active = None
            self.lost = True

    def add(self, row, tick):
        w = self.active
        if w is None or self.lost:
            return
        try:
            if self.method in ('A','B') and row[5][1:4] == b'\x03\x00\x03':
                tags = w.setdefault('comparison', [])
                if len(tags) >= 32:
                    self.lost = True
                    return
                tags.append([row[0], self.method])
            if row[5][1] != 3:
                if len(w['writes']) >= 16:
                    self.lost = True
                    return
                w['writes'].append(row[0])
            if row[-1] != 'ok':
                w['errors'] += 1
            if not w['transactions']:
                w['origin'] = tick
            (w['head'] if len(w['head']) < HEAD else w['tail']).append(
                (row, (tick - w['origin']) // 1000))
            w['transactions'] += 1
            self._stats('add', row, tick, self.method)
        except Exception:
            self.lost = True

    def finish(self, confirmed):
        try:
            self.active['accepted'] = int(confirmed)
            self._stats('finish', self.active['accepted'])
        except Exception:
            self.lost = True
        self.active = None

    def save(self, record, version, hardware, status, wire):
        # Called only after the runner has recorded the final outcome. This is
        # intentionally separate from the immutable, safety-relevant run log.
        uid = record.run_id
        if (status.get('state') not in ('completed','fault','stopped')
                or uid != status.get('runId') or not re.fullmatch('[0-9a-f-]{36}',uid)
                or not self.windows):
            return
        try:
            self._save_windows(record, version, hardware, status, wire, uid)
        finally:
            if version in ('0.7.0','0.7.1','0.7.2','0.7.3','0.7.4','0.7.5','0.7.6','0.7.7','0.7.8','0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0'):
                self._stats('save', record, status, self.lost, self.count, version)

    def _save_windows(self, record, version, hardware, status, wire, uid):
        windows = []
        for w in self.windows:
            cols = {k:v for k,v in w.items() if k not in ('head','tail','origin')}
            for which in ('head','tail'):
                cols[which] = [dict(wire._row(*r), us=us) for r,us in w[which]]
            windows.append(cols)
        links = {k: {f:hardware[k][f] for f in ('port','address','baudrate')} for k in ('pump','valve')}
        data = dict(runId=uid, version=version, startedAt=status['startedAt'],
                    savedAt=datetime.now(timezone.utc).isoformat(), state=status['state'],
                    links=links, strokes=self.count, captureIssue=self.lost, windows=windows,
                    tolerance=status.get('volumeToleranceUl'), terminal=wire.snapshot())
        blob = encoded(dict(format='microwell-observation', schema=1, payload=data,
                            sha256=sha256(encoded(data)).hexdigest()))
        directory = record.directory / 'observations'
        if directory.is_symlink() or directory.is_junction():
            return
        directory.mkdir(exist_ok=True)
        # An interrupted write has no valid digest and is never used as proof.
        with (directory / (uid + '.observe.json')).open('xb') as f:
            f.write(blob)
