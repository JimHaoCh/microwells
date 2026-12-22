"""One local diagnostic ZIP per run. No device access or state transitions.

This is an auxiliary export. Neither this ZIP nor any sidecar is read as a
receipt, resumption decision, clearance, or proof of liquid delivery.
"""
from datetime import datetime, timezone
import os
import re
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from run_record import encoded, validate_run_id


def location(record, rid):
    from tails077 import directory
    validate_run_id(rid)
    root = record.directory
    if root.is_symlink() or getattr(root, 'is_junction', lambda: False)():
        raise ValueError('Unexpected storage root')
    folder = directory(root, rid)
    name = folder / ('Microwell-' + rid + '.zip')
    if name.is_symlink():
        raise ValueError('Linked diagnostic archive')
    return name


def _write(record, rid, stats):
    import tails077
    dst = location(record, rid)
    if record.runs.is_symlink() or record.runs.is_junction():
        raise ValueError('Linked run folder')
    for suffix in ('.jsonl','.snapshot.json','.recovery.jsonl','.manifest.json'):
        if (record.runs / (rid+suffix)).is_symlink():
            raise ValueError('Linked journal')
    raw = record.read(rid)
    if raw.get('runId') != rid or not isinstance(raw.get('summary'),dict):
        return False
    tails077.directory(record.directory, rid, create=True)
    # Match the independently logged motion intents. A missing or broken
    # sidecar must be visible, even when building after a process restart.
    planned = {}
    ordinal = 0
    for event in raw['events']:
        if event.get('kind') != 'motion_intent' or event.get('motion') not in ('dispense','aspirate'):
            continue
        ordinal += 1
        if event['motion']=='dispense':
            planned[ordinal] = tuple(event.get(k) for k in (
                'stepId','phase','portId','pumpPositionUl','requestedTargetUl','requestedRateUlMin'))
    expected = len(planned)
    if stats is not None:
        expected = max(expected, stats.get('attempted',0))
    items, invalid = [], []
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w+b', dir=dst.parent, suffix='.part', delete=False) as f:
            tmp = f.name
            with ZipFile(f,'w',ZIP_DEFLATED,compresslevel=2) as z:
                z.writestr('run.json',encoded(raw))
                for path in sorted(dst.parent.glob('dispense-*.json')):
                    if not re.fullmatch(r'dispense-[0-9]{6}\.json',path.name):
                        continue
                    try:
                        doc = tails077.read(path,rid)
                        identity = tuple(doc.get(k) for k in (
                            'stepId','phase','portId','fromUl','requestedUl','flowUlMin'))
                        if (planned.get(doc['strokeIndex']) != identity or
                                doc.get('appVersion') != raw.get('appVersion')):
                            raise ValueError("Wrong dispense")
                    except (ValueError, KeyError, OSError, TypeError, RecursionError):
                        invalid.append(path.name)
                        continue
                    z.writestr(path.name,encoded(doc))
                    items.append(dict(file=path.name,frames=len(doc['wireTrace']),
                                      **{k:doc.get(k) for k in ('strokeIndex','stepId','portId','flowUlMin',
                                          'outcome','reviewLevel','captureIssue','windowEndAt','sha256')}))
                good = (not invalid and len(planned)==expected==len(items)
                        and not any(i['captureIssue'] or not i['frames'] for i in items)
                        and not (stats or {}).get('issues') and not raw.get('recoveryEventsDamaged'))
                index = dict(format='microwell-diagnostics',schema=1,runId=rid,
                    generatedAt=datetime.now(timezone.utc).isoformat(),windowMs=5000,
                    archiveState=raw.get('archiveState'),runState=raw['summary'].get('state'),
                    recoveryEvents=len(raw.get('recoveryEvents',[])),expectedDispenses=expected,
                    capturedDispenses=len(items),invalidFiles=invalid,completeCapture=good,
                    dispenses=items)
                z.writestr('index.json',encoded(index))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dst)
        tmp = None
        return good
    finally:
        if tmp is not None:
            try: os.unlink(tmp)
            except OSError: pass


def publish(record, rid, stats=None):
    """After the terminal event or a successful release. Never during motion."""
    try:
        return _write(record, rid, stats)
    except Exception:
        return False
