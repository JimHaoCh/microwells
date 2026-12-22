"""Passive summaries for automatic runs. Never read these to control the hardware.

The RTU worker has already verified address, length, CRC and timeout for 'ok'.
Collect only small counters per stroke so a clipped observation window cannot
change a run's statistics. No I/O on the motion / stop path.
"""
from hashlib import sha256
import json
import os


class Counter:
    def __init__(self):
        self.rows = []
        self.active = None
        self.failed = False

    def begin(self, window):
        if self.active is not None or len(self.rows) >= 10000:
            self.failed = True
            return
        self.active = {k: window[k] for k in ('index', 'valve', 'start', 'goal', 'rate')}
        self.active.update(accepted=None, sent=False, echo=False, gap=False, valid=0,
                           raw26844=0, A=[0,0,0], B=[0,0,0], stopEcho=None,
                           postStopZero=None, spanMs=None)
        self.rows.append(self.active)
        self.key = self.anchor = self.ident = None
        self.stopped = self.closed = False

    def add(self, row, tick, method):
        w = self.active
        if self.failed or not w or self.stopped:
            return
        seq, _, _, duration, port, req, sent, rx, result = row
        key = (port, req[0])
        cmd = req[1:4]
        ok = result == 'ok' and sent == len(req) == 8
        if cmd == b'\x06\x00\x08' and req[4:6] == b'\0\0':
            self.stopped = True
            w['stopEcho'] = bool(ok and req == rx and key == self.key)
            return
        if self.closed:
            return  # No additional samples from a review of an outlying position.
        if cmd == b'\x06\x00\x07':
            self.key = key
        if cmd == b'\x06\x00\x04':
            w['sent'] = True
            if (not w['gap'] and ok and req == rx and self.key == key
                    and int.from_bytes(req[4:6], 'big') == w['goal']):
                w['echo'] = True
                self.anchor = tick + duration
            else:
                w['gap'] = True
            return
        if not ok:
            w['gap'] = True   # Do not attribute any subsequent retry to A/B.
        if w['gap'] or not w['echo'] or key != self.key:
            return
        end = tick + duration
        if end >= self.anchor:
            w['spanMs'] = round((end-self.anchor)/1e6, 3)
        if cmd == b'\x03\x00\x1b' and req[4:6] == b'\0\5':
            self.ident = (seq, tick, end)
            return
        if cmd != b'\x03\x00\x03':
            return
        count = int.from_bytes(req[4:6],'big')
        if count not in (1,2) or len(rx) != 5+count*2:
            w['gap'] = True
            return
        raw = int.from_bytes(rx[3:5], 'big')
        w['valid'] += 1
        w['raw26844'] += int(raw == 26844)
        if (method in ('A','B') and w['goal'] == 0 and w['start'] > 0
                and count == (2 if method=='A' else 1) and self.ident
                and self.ident[0] == seq-1 and self.ident[2] <= tick
                and 0 <= end-self.ident[1] < 500000000):
            bucket = w[method]
            bucket[0] += 1
            bucket[1] += int(raw == 26844)
            bucket[2] += int(raw > 250)
        self.closed = raw > 250

    def finish(self, confirmed):
        if self.active is not None:
            if self.active['stopEcho'] and self.active['raw26844']==1 and self.active['goal']==confirmed==0:
                self.active['postStopZero']=True
            self.active['accepted'] = confirmed
        self.active = None

    def save(self, record, status, lost, count, version):
        if not count or not self.rows:
            return
        s = self.active
        if s and s['stopEcho'] and status.get('strokeIndex') == s['index']:
            zero = status.get('postStopReview') or {}
            if zero.get('port') == s['valve'] and s['goal']==0:
                if (zero.get('state') == 'verified' and zero.get('samples') == 3
                        and status.get('stopAcknowledged') is True):
                    s['postStopZero'] = True
                elif zero.get('state') == 'mismatch':
                    s['postStopZero'] = False
        duty = status.get('pumpDuty') or {}
        data = dict(runId=record.run_id, version=version, startedAt=status['startedAt'],
                    state=status['state'], strokes=self.rows,
                    captureIssue=bool(lost or self.failed or count!=len(self.rows)
                                      or status.get('strokeIndex') != count),
                    duty={k:duty.get(k) for k in ('longestSec','totalSec','unconfirmed')})
        def encoded(v):
            return json.dumps(v, sort_keys=True, allow_nan=False,
                              separators=(',', ':')).encode('ascii')
        payload = encoded(dict(format='microwell-stats', schema=1, payload=data,
                               sha256=sha256(encoded(data)).hexdigest()))
        directory = record.directory / 'statistics'
        if directory.is_symlink() or directory.is_junction():
            return
        directory.mkdir(exist_ok=True)
        # Each run owns its file. No reading, updating, or truncating history.
        # A partial file cannot contribute to Check's denominators.
        with (directory/(record.run_id+'.stats.json')).open('xb') as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
