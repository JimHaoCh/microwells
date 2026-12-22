"""Offline, memory-only regression of the known six-stroke incident pattern.
Usage from v077: python -B audit/replay077.py . path/to/incident.json
Requires the specific V0.7.3 or V0.7.5 automatic-run export with 128
transactions, the same five-step pattern and a 26844/0 STOP mismatch.
No private field logs are shipped. Original transactions end at the fault.
All follow-up states, including any valve or recovery motion, are synthetic.
"""
import sys
from pathlib import Path
base=Path(sys.argv[1])
sys.path[:0]=[str(base/'payload/app'),str(base/'payload/vendor'),str(Path(__file__).resolve().parents[1]/'tests')]
from desktop import VERSION, center074, recovery051
assert VERSION=='0.7.7'
assert Path(center074.__file__).resolve().is_relative_to(base.resolve())
print('0.7.7 offline test, memory rig only. Original final frames then synthetic readbacks. No hardware.')
from pathlib import Path
import json, glob, modbus, test_loop073 as test, executor
case=json.load(open(sys.argv[2],encoding='utf-8-sig'))
print('Incident',case['appVersion'])
trace=case['summary']['wireTrace']
for r in trace:
 tx,rx=[bytes.fromhex(r[k]) for k in ('txHex','rxHex')]
 assert modbus.frame(tx[:-2])==tx
 modbus.decode_response(tx,rx)
print("decoded",len(trace))
from test_quick070 import Recovery070,WidgetRecorder,rc_panel,NoDelayEvent
from unittest.mock import patch
for version,pos,mode in [('0.7.7',26844,'p8'),('0.7.7',26844,'immediate'),('0.7.7',0,'readonly'),
                         ('0.7.7',26844,'settle'),('0.7.7',26844,'backup'),('0.7.7',1,'normal')]:
 import gc
 gc.collect()
 budget=0.75
 c=test.PerDispense()
 c.setUp()
 try:
  c.t.runner.shutdown()
  c.t.root=c.t.root/'MicrowellFlow'
  c.t.runner=executor.Runner(storage=c.t.root,clock=lambda:c.t.t,app_version=version)
  c.addCleanup(c.t.runner.shutdown)
  runner=c.t.runner
  c.t.project["steps"]=case["projectSnapshot"]["steps"]
  c.t.rig.on_read=lambda *args:None
  def advance(x):
   if runner.status.get('checkpoint'):
    runner.confirm(runner.status['runId'], runner.status['checkpoint']['stepId'])
   c.t.advance(x)
  runner.wait=advance
  rec=[]; commands=[]; bad=[]; gap=[1]
  from datetime import datetime as dt
  reference=[]; residual=[]
  def inject(p,reg,tx,rx):
   if tx[1]==6 and reg==4 and tx[4:6]==bytes(2) and p=='COM4':
    commands.append(tx)
   elif len(commands)==3 and gap[0] and not rec:
    if p=='COM4' and reg==3:
     return modbus.frame(tx[:2]+bytes.fromhex('04 00 05 00 00'))
    if p=='COM4' and reg==7:
     gap[0]=0
     return modbus.frame(tx[:2]+bytes.fromhex('04 00 01 00 01'))
   elif len(commands)==3 and (rec or (p==trace[0]['port'] and tx==bytes.fromhex(trace[0]['txHex']))):
    if len(rec)>=len(trace):
     bad.append(('extra', p,tx.hex()))
     raise ValueError
    row=trace[len(rec)]
    if p!=row['port'] or tx!=bytes.fromhex(row['txHex']):
     bad.append((row['seq'],p,tx.hex(),row['port'],row['txHex']))
     raise ValueError
    if not rec: reference.append(c.t.t+0.046)
    te=reference[0]+(dt.fromisoformat(row['endAt'])-dt.fromisoformat(trace[0]['endAt'])).total_seconds()
    residual.append(te-c.t.t)
    c.t.t=max(c.t.t, te)
    rec.append(row['seq'])
    return bytes.fromhex(row['rxHex'])
   return rx
  c.t.rig.filter=inject
  with test.patch.object(executor,'READ_WINDOW',budget):
   s=c.t.execute(state='fault')
  assert len(rec)==128 and not bad
  c.t.rig.filter=lambda *a:a[-1]
  c.t.pump.update({3:pos,4:0,7:1,8:0})
  c.t.valve.update({1:1,2:1})
  root=Recovery070()
  root.t=c.t
  root.w=WidgetRecorder()
  c.addCleanup(root.w.root.destroy)
  c.addCleanup(root.doCleanups)
  root.enterContext(patch.object(rc_panel,"Event",NoDelayEvent))
  root.ask=root.enterContext(patch.object(rc_panel.messagebox,"askyesno",return_value=False))
  root.enterContext(patch.object(center074,'Event',NoDelayEvent))
  start=len(c.t.rig.frames)
  before=list(c.t.commands)
  app=root.gate()
  guided=mode!='backup'
  if guided:
   from desktop import guidance077
   app.page060('main','run')
   assert isinstance(app.page.inline,guidance077.Inline)
   v=app.page.inline
   assert v.last is True and '5' in v.context
   v.inspect()
   p=v.panel
   assert not any(tx[1]!=3 for port,tx in c.t.rig.frames[start:])
   assert root.ask.call_count==0
   from zipfile import ZipFile
   from bundle077 import location
   def check_archive(after):
    with ZipFile(location(runner.record,s['runId'])) as z:
     idx=json.loads(z.read('index.json'))
     assert idx['completeCapture'] and idx['expectedDispenses']==idx['capturedDispenses']==3
     assert [x['outcome'] for x in idx['dispenses']]==['verified','verified','fault']
     last=json.loads(z.read('dispense-000006.json'))
     assert [r['rxHex'] for r in (last['preStopTrace']+last['wireTrace'])[-128:]]==[r['rxHex'] for r in trace]
     run=json.loads(z.read('run.json'))
     assert run['archiveState']=='incomplete'
     if after: assert run['recoveryEvents'][-1]['kind']=='recovery_verified'
   check_archive(False)
  else:
   app.go('recovery');p=app.page
   p.retry.invoke()
  assert root.w.errors==[],root.w.errors
  assert s["postStopReview"]["last"]["raw"]==26844
  assert s["postStopReview"]["last"]["motion"]==0
  archived=runner.record.read(s['runId'])['summary']
  assert before==c.t.commands
  print('Replayed',len(rec),'matching requests and responses. Interrupted stroke',s['strokeIndex'],'version',version,'post STOP position 26844, motion 0. Test follow-up:',pos,flush=True)
  if not guided:
   assert p.center_button074,root.w.labels()
   p.center_button074.invoke()
  center=p.center074
  assert center.snapshot is not None,root.w.labels()
  assert center.snapshot.action=={26844:'home',0:'unlock',1:'standard'}[pos],(center.snapshot.action,center.snapshot.note)
  assert before==c.t.commands
  if pos==1:
   print('PASS: in-range nonzero -> standard recovery only.')
   continue
  original=c.t.rig.reply
  def simulated(port,tx):
   if port=="COM4" and tx==modbus.write_request(128,4,65535):
    assert c.t.valve[1]==c.t.valve[2]==(8 if mode=='p8' else 1)
    assert app.homing051 and recovery051.pending(c.t.root) and runner.record.marker.exists()
    c.t.rig.frames.append((port,tx))
    c.t.pump.update({3:0,4:0,8:0})
    return tx
   return original(port,tx)
  c.t.rig.reply=simulated
  root.ask.return_value=True
  def consent():
   if guided:
    assert not center.consents and not center.submit_button.instate(("disabled",))
    center.submit_button.invoke()
    return
   assert center.submit_button.instate(("disabled",))
   for v in center.consents: v.set(True)
   center.arm()
   center.submit_button.invoke()
  allowed=[]
  if pos==26844:
   assert center.action=='p8' and center.snapshot.p8 and center.snapshot.port==1
   if mode!='backup':
    if mode=='immediate':
     def zero_echo(tx):
      c.t.pump.update({3:0,4:0,8:0})
      return tx
     c.t.rig.write_reply=zero_echo
    consent()
    allowed.append(('COM5',modbus.write_request(128,2,8)))
    assert [(p,f) for p,f in c.t.rig.frames[start:] if f[1]!=3]==allowed
    assert center.snapshot and center.snapshot.port==8 and center.snapshot.routed, root.w.labels()
    assert runner.record.marker.exists() and not recovery051.pending(c.t.root)
    if mode in ('later','settle'):
     assert center.action=='home'
     rounds=[]
     def restore(port,reg,width):
      if port=='COM4' and (reg,width)==(3,2):
       moving=int(mode=='settle' and len(rounds)<2)
       c.t.pump.update({3:0,4:0,8:moving})
       rounds.append(moving)
     c.t.rig.on_read=restore
     center.retry.invoke()
     assert rounds==([1,1,0,0,0] if mode=='settle' else [0,0,0]),rounds
     c.t.rig.on_read=None
    assert center.action==('home' if mode=='p8' else 'p8_zero')
   else:
    center.fallback_button.invoke()
    assert center.action=='home' and center.snapshot.port==1
   if mode in ('p8','backup'):
    consent()
    allowed.append(('COM4',modbus.write_request(128,4,65535)))
    assert center.snapshot and center.snapshot.action=='resolve',root.w.labels()
    assert runner.record.marker.exists() and recovery051.pending(c.t.root)
  consent()
  assert center.state=='released' and not runner.record.marker.exists() and not recovery051.pending(c.t.root),root.w.labels()
  assert root.w.errors==[]
  assert runner.record.read(s['runId'])['summary']==archived and runner.record.read(s['runId'])['archiveState']=='incomplete'
  if guided:
   app.callback()
   assert v.result is not None
   assert '機台復原完成  100%' in root.w.labels() and '最後一次排液量待核實' in root.w.labels()
   assert root.ask.call_count==int(mode=='p8')
   check_archive(True)
  writes=[(p,f) for p,f in c.t.rig.frames[start:] if f[1]!=3]
  assert writes==allowed
  print('PASS: simulated',mode,'; valve writes',sum(p=='COM5' for p,f in writes),'; optical return writes',sum(p=='COM4' for p,f in writes),'; separate verified release. Archive incomplete, no resumed stroke.')
 finally:
  c.doCleanups()
