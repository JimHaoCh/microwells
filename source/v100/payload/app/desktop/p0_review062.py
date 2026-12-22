"""Archive a prior fixed-port Hard Return at a newly verified P0.

The service marker and interrupted run are independent. This module has no
device write primitive. A reviewed service is archived first. Then the
existing Runner.recover checks the still-locked run afresh before release.
The original interruption, command and result remain unchanged.
"""
from copy import deepcopy
from pathlib import Path
from uuid import uuid4
from hashlib import sha256
import json
import executor
import manual034
import pump036
from desktop import VERSION, model, rc_recover as rc, recovery051 as svc, waste052
from run_record import encoded, validate_run_id, write_new

_BAD = (OSError, ValueError, AttributeError, TypeError, LookupError, OverflowError, RecursionError, RuntimeError)
_en = lambda zh,en: en

def _require(ok):
    if not ok:
        raise ValueError('Invalid P0 review evidence')

def _blob(path,limit=65536):
    _require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= limit)
    with path.open('rb') as f:
        data=f.read(limit+1)
    _require(0 < len(data) <= limit)
    return data

def _parse(data):
    v=json.loads(data,object_pairs_hook=model._unique)
    _require(isinstance(v,dict) and encoded(v)==data)
    return v

def _zero(x):
    return type(x) is int and x==0

def _input(folder,r):
    """Read immutable source documents only. No device or settings access."""
    e=r._evidence
    c=e.check
    uid=c.run_id
    validate_run_id(uid)
    pending=_blob(folder/svc.PENDING)
    d=_parse(pending)
    key=d['id']
    validate_run_id(key)
    _require(_blob(svc._file(folder,key,'intent'))==pending)
    _require(not waste052._has(svc._file(folder,key,'reviewed')))
    result=_blob(svc._file(folder,key,'result'),256*1024)
    snapshot=folder/'runs'/(uid+'.snapshot.json')
    raw=_blob(snapshot,3*1024*1024)
    digest=sha256(raw).hexdigest()
    _require(_blob(snapshot.with_suffix('.sha256'),64)==digest.encode('ascii'))
    _require(not waste052._has(folder/'runs'/(uid+'.manifest.json')))
    return d,_parse(result),_parse(raw),(sha256(pending).hexdigest(),sha256(result).hexdigest(),digest)

def bind(folder,r):
    """Bind the review shown on screen to these exact documents, never grant permission."""
    try:
        return _input(Path(folder),r)[3]
    except _BAD:
        return None

def _audit_pair(folder,uid,d,out):
    log=_blob(folder/'runs'/(uid+'.recovery.jsonl'),4*1024*1024)
    entries=[]
    for line in log.splitlines(keepends=True):
        evt=_parse(line)
        item=evt['entry']
        _require(item['runId']==uid and evt['sha256']==sha256(encoded(item)).hexdigest())
        if item.get('kind')=='service_p0_review' and item.get('serviceId')==d['id']:
            # A crash or storage failure before the rename may leave a
            # review entry. It cannot replace the original command/result.
            continue
        entries.append(item)
    intent,last=entries[-2:]
    for item in (intent,last):
        _require(item.get('serviceId')==d['id'] and item.get('action')=='home'
                 and item.get('appVersion')==d['version'] and type(item.get('valvePort')) is int
                 and item['valvePort']==d['port'])
    _require(intent['kind']=='service_intent' and intent['operatorConfirmed'] is True
             and _zero(intent['requestedTargetUl']) and intent['fromUl']==d['startUl']
             and intent['oldTargetUl']==d['previousTargetUl'])
    _require(out['event'] in ('unconfirmed','readback') and last['kind']=='service_'+out['event']
             and last['acknowledged'] is True and out['targetAcknowledged'] is True
             and type(out['samples']) is int and out['samples'] in (0,1,2)
             and type(last['verifiedSamples']) is int and last['verifiedSamples']==out['samples']
             and (out['event']!='readback' or out['samples']==2))

def _proof(folder,r):
    _require(type(r) is rc.Reading and r.kind=='run' and r.x1 is True
             and all(_zero(v) for v in (r.position,r.target,r.port,r.motion,r.alarm))
             and r.original_port is None and not (r.can_drain or r.can_unlock or r.can_close_reset))
    e=r._evidence
    c=e.check
    uid=c.run_id
    validate_run_id(uid)
    _require(not e.offline and not c.standalone and c.pump==executor.X1_PUMP and c.valve==manual034.TYPE_ONE
             and _zero(c.port) and _zero(c.position) and type(e.speed) is int and e.speed in (1,2)
             and not e.route_token and waste052.token(folder,r) is None and not rc._scope(folder,e.runner,_en)
             and rc._markers(folder,_en)==e.markers==(encoded_id(uid),None,None)
             and rc.service_token(folder)==e.service_token)
    d,out,snap,tokens=_input(folder,r)
    _require(tokens==e.p0_token and tokens[0]==e.service_token[0]==out['intentSHA256'])
    original=d['port']
    _require(type(original) is int and 1<=original<=8 and type(d['wastePort']) is int
             and d['wastePort']==original and type(d['schema']) is int and d['schema']==1
             and d['version'] in ('0.6.0','0.6.1','0.6.2','0.6.3','0.6.4','0.6.5','0.6.6','0.6.7','0.6.8','0.6.9','0.6.10','0.7.0','0.7.1','0.7.2','0.7.3','0.7.4','0.7.5','0.7.6','0.7.7','0.7.8','0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') and d['action']=='home'
             and d['operatorConfirmed'] is d['primed'] is d['homeUnderstood'] is d['x1'] is True
             and d['referenceConfirmed'] is False and 'predecessor' not in d and 'p8Route' not in d
             and all(type(d[k]) is int and 0<=d[k]<=c.capacity for k in ('startUl','previousTargetUl')))
    # The historical port must match the interrupted run. Never substitute it
    # for P0 in the live reading or use it to authorize a fixed-port move.
    expected=svc._context(r)
    expected['port']=original
    _require(all(d[k]==v for k,v in expected.items()))
    epoch=encoded(dict(id=d['id'],digest=tokens[0]))
    _require(_blob(folder/svc.EPOCH)==epoch and sha256(epoch).hexdigest()==e.service_token[1])
    hw=snap['projectSnapshot']['hardware']
    _require(snap['runId']==uid and snap['deviceIdentities']==dict(pump=list(c.pump),valve=list(c.valve))
             and hw['usbPairing']==c.binding and pump036._capacity(hw,_en)==c.capacity)
    state=e.runner.snapshot()
    _require(state.get('recoveryRequired') is True and state['runId']==uid
             and state.get('interruptedConnection')==executor.connection_details(hw))
    for info in (state,e.runner.record.read_interruption(uid)):
        _require(type(info.get('valvePort')) is int and info['valvePort']==original
                 and info.get('interruptedMotion')!='select'
                 and info.get('interruptedPort') in (None,original))
    _audit_pair(folder,uid,d,out)
    return d,out,tokens

def encoded_id(uid):
    return (uid+'\n').encode('ascii')

def assess(folder,r,lang):
    """Display guidance; only close() can commit a review after fresh paired reads."""
    tr=pump036.Report(lang).tr
    if type(r) is not rc.Reading or not _zero(r.port):
        return False,tr('僅適用於閥門回報 P0 的舊復位紀錄。','A P0 reading is required for this review.')
    if r.motion or r.alarm or r.position or r.target:
        return False,tr('須回報停穩、無警報且柱塞位置與目標均為零。P0 不可排液。',
                        'A stopped pump, zero position and target, and no alarm are required. Never drain at P0.')
    if r.kind!='run' or not r.x1 or not r._evidence or r._evidence.route_token:
        return False,tr('這筆紀錄不是單一固定孔的自動流程復位。保留鎖定，請匯出通訊與實驗紀錄。',
                        'This is not a single fixed-port return for an automatic run. Keep the lock and export diagnostics.')
    try:
        d,_,_=_proof(Path(folder),r)
    except _BAD:
        return False,tr('無法核實原指令、回覆、雙機或中斷紀錄。請保留原檔並匯出診斷，勿切閥或重送。',
                        'Original command, echo, devices or run not verified. Keep the records and export diagnostics. Do not switch or retry.')
    p=d['port']
    return True,tr(f'原復位在 P{p}，目前為 P0。雙機回讀相符，柱塞與目標均為零。確認現場狀態後可封存中斷實驗，未驗證原實驗完成。',
                   f'Original return at P{p}, now P0. Both checks agree at zero. Verify the physical state to archive the interrupted run. This does not certify completion.')

def close(config,wiring,folder,runner,cancel,lang,previous,*,confirmed=False,zero_known=False,
          stopped_before_power_off=False,port_confirmed=False,allow_x1=False):
    tr=pump036.Report(lang).tr
    folder=Path(folder)
    config=deepcopy(config)
    args=(config,wiring,folder,runner,cancel,lang)
    if (not all(v is True for v in (confirmed,zero_known,stopped_before_power_off,port_confirmed,allow_x1))
            or wiring!='isolated' or not assess(folder,previous,lang)[0]
            or previous._evidence.runner is not runner):
        raise ValueError(tr('未確認原機台、斷電前已停穩、現在的 P0 及有效零點。保留鎖定。',
                            'Verify the original devices, stop before power-off, P0 and valid zero. Lock retained.'))
    manual034._wait(cancel,tr)
    with rc._checked_reading(*args,service=True) as r:
        if r!=previous or not assess(folder,r,lang)[0]:
            raise svc._changed(tr)
        d,out,tokens=_proof(folder,r)
        ev=r._evidence
        key=d['id']
        def guard():
            manual034._wait(cancel,tr)
            with runner.lock:
                runner._require_inactive()
            if pump036._bind(config,False)!=ev.check.binding or _proof(folder,r)[2]!=tokens:
                raise svc._changed(tr)
            manual034._wait(cancel,tr)
        guard()
        event=dict(kind='service_p0_review',time=svc._now(),appVersion=VERSION,runId=d['runId'],
                   serviceId=key,action='archive_p0',originalAction='home',originalPort=d['port'],
                   originalOutcome=out['event'],intentSHA256=tokens[0],resultSHA256=tokens[1],
                   snapshotSHA256=tokens[2],valvePort=0,valveTarget=0,positionUl=0,targetUl=0,
                   samples=2,physicalStop=True,stoppedBeforePowerOff=True,referenceConfirmed=True,
                   portConfirmed=True,operatorConfirmed=True,deviceWrites=0,resumed=False,
                   disposition='interrupted')
        review=svc._file(folder,key,'p0-review-'+str(uuid4()))
        raw=encoded(event)
        write_new(review,raw)
        if _blob(review)!=raw:
            raise svc._changed(tr)
        guard()
        ev.locked_record.record_recovery(d['runId'],event)
        check=ev.locked_record._read_recovery(d['runId'])
        if check.get('recoveryEventsDamaged') or check.get('recoveryEvents',[])[-1:]!=[event]:
            raise svc._changed(tr)
        guard()
        # Preserve the original intent. No gap without an interrupted.run
        # marker, even after a power failure or a failed second-stage check.
        (folder/svc.PENDING).rename(svc._file(folder,key,'reviewed'))
    try:
        svc._finish(args,r,tr)
    except Exception as exc:
        raise ValueError(tr('復位核對已記錄，自動流程尚未解除鎖定。請重新核對，勿重送或補打。',
                            'Return review saved. The run remains locked. Recheck without resending or redosing.')) from exc
    return tr('已封存為中斷實驗。未切閥、未移動柱塞、未補液或續跑。','Archived as interrupted. No valve change, pump movement, compensation or resume.')
