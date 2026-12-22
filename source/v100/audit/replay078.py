"""Run only on original logs and temporary memory devices. No physical I/O.

Requires the original matching evidence in upload/ (v073.json, v075.json,
run.json, index.json, dispense-000002.json and separate dispense-000004.json)
and the source trees v077/ and v078/ as siblings in the working directory.
The private inputs and the old version are not distributed.

V077: bytes replayed verbatim for the 128 recorded exchanges with matching
requests, against a simulated lead-in; timing uses a monotonic mock clock.
V078: projections only, not a new recording. Map complete pre-STOP position
and motion samples to the requested widths. Preserve sample order, not wall
clock. After the old silence, there is no valid position+motion pair; model
explicit synthetic counterfactual outcomes. Never infer actual delivery.
"""
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import hashlib
import gc
import json
import shutil
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

if not __debug__:
    raise RuntimeError("Assertions must be enabled.")
base = Path(sys.argv[1]).resolve()
assert base.name in ("v077", "v078")
sys.path[:0] = [str(base/"payload/app"), str(base/"payload/vendor"), str(Path(base.name, "tests").resolve())]
import bundle077
from desktop import VERSION, guidance077
import executor
import modbus
import run_record
import test_loop073 as fixture
assert VERSION == ("0.7.7" if base.name=="v077" else "0.7.8")
assert all(Path(x.__file__).resolve().is_relative_to(base) for x in (executor, modbus, guidance077, bundle077))
print("Memory-only",VERSION,"matched production modules in the selected payload.",flush=True)
print("Exact V077 = recorded transaction bytes + mock lead-in and clocks. Projected V078 = decoded samples in order, synthetic timing and explicit simulated outcomes.", flush=True)


def load(path):
    data=json.loads(path.read_bytes())
    rows=data['summary']['wireTrace']
    assert len(rows)==128
    assert [x["seq"] for x in rows]==list(range(rows[0]["seq"],rows[0]["seq"]+128))
    for row in rows:
        tx,rx=(bytes.fromhex(row[k]) for k in ("txHex","rxHex"))
        assert modbus.frame(tx[:-2])==tx
        if rx:
            assert row["result"]=="ok"
            modbus.decode_response(tx,rx)
        else:
            assert row["seq"]==3654 and data["appVersion"]=="0.7.7"
    if path.name=="run.json":
        sidecar=path.with_name("dispense-000002.json").read_bytes()
        duplicate=path.with_name("dispense-000002(1).json")
        if duplicate.exists(): assert duplicate.read_bytes()==sidecar
        doc=json.loads(sidecar)
        idx=json.loads(path.with_name("index.json").read_bytes())
        assert doc["runId"]==data["runId"]==idx["runId"]
        assert idx["completeCapture"] is True and idx["capturedDispenses"]==1
        assert idx["dispenses"][0]["sha256"]==doc.pop("sha256")==hashlib.sha256(run_record.encoded(doc)).hexdigest()
        assert len(doc["wireTrace"])==118 and len(doc["preStopTrace"])==5
        lookup={r["seq"]:r for r in rows}
        for row in doc["preStopTrace"]+doc["wireTrace"]:
            assert all(row[k]==v for k,v in lookup[row["seq"]].items())
        print("Validated latest run, index and SHA-256 of the matching dispense sidecar (118 tail + 5 prior exchanges).")
    return data


@contextmanager
def simulation(data):
    gc.collect()  # Reclaim prior Tcl variables on their creating thread.
    c=fixture.PerDispense()
    c.setUp()
    try:
        t=c.t
        t.runner.shutdown()
        t.root=t.root/"MicrowellFlow"
        t.runner=executor.Runner(storage=t.root, clock=lambda:t.t, app_version=VERSION)
        c.addCleanup(t.runner.shutdown)
        t.project["steps"]=data["projectSnapshot"]["steps"]
        t.rig.on_read=lambda *args:None
        def advance(seconds):
            if t.runner.status.get("checkpoint"):
                t.runner.confirm(t.runner.status["runId"],t.runner.status["checkpoint"]["stepId"])
            t.advance(seconds)
        t.runner.wait=advance
        yield t
    finally:
        c.doCleanups()


def inspect(t,s,expected_count,ok):
    assert s['state']==('completed' if ok else 'fault')
    assert s['recoveryRequired'] is (not ok) and t.runner.record.marker.exists() is (not ok)
    assert s['physicalStopConfirmed'] is False
    assert t.commands.count(("COM4",8,0))==int(not ok)
    if not ok:
        assert t.commands[-1]==("COM4",8,0) and s['stopAcknowledged'] is True
    # Exactly one draw and one dispense per started cycle. No realignment,
    # extra pump setting, repeat dispense, reset or unplanned valve movement.
    assert [v==0 for p,r,v in t.commands if p=="COM4" and r==4]==[False, True]*expected_count
    assert len(t.commands)==6*expected_count+int(not ok),t.commands
    assert sum(p=="COM4" and r==7 for p,r,v in t.commands)==2*expected_count
    assert sum(p=="COM5" for p,r,v in t.commands)==2*expected_count
    with ZipFile(bundle077.location(t.runner.record,s["runId"])) as z:
        idx=json.loads(z.read("index.json"))
        assert idx["completeCapture"] and idx["windowMs"]==5000
        assert idx["expectedDispenses"]==idx["capturedDispenses"]==expected_count
        assert idx["archiveState"]==("complete" if ok else "incomplete")
        assert [x["outcome"] for x in idx["dispenses"]]==["verified"]*(expected_count-1)+["verified" if ok else "fault"]
        return json.loads(z.read(idx["dispenses"][-1]["file"]))


def exact(data,backup=None,*,waste=False):
    original=data["summary"]
    rows=original["wireTrace"]
    nth=original["strokeIndex"]//2
    rec=[]
    bad=[]
    count=0
    lead=True
    epoch=None
    with simulation(data) as t:
        def inject(p,r,tx,rx):
            nonlocal count,lead,epoch
            if p=="COM4" and tx[1]==6 and r==4 and tx[4:6]==bytes(2):
                count+=1
            elif count==nth and lead:
                if p=="COM4" and r==3:
                    return modbus.frame(tx[:2]+bytes((4,0,10 if waste else 5,0,0)))
                if p=="COM4" and r==7:
                    lead=False
                    if waste:
                        # The tail starts between valve checks (last one outside
                        # the recording). Supply synthetic age for the lead-in.
                        t.t+=.36
                    return modbus.frame(tx[:2]+bytes((4,0,2 if waste else 1,0,1)))
            elif count==nth and (rec or (p==rows[0]["port"] and tx==bytes.fromhex(rows[0]["txHex"]))):
                if len(rec)>=len(rows):
                    bad.append(("extra",p,tx.hex()))
                    raise AssertionError(bad)
                row=rows[len(rec)]
                if (p,tx)!=(row["port"],bytes.fromhex(row["txHex"])):
                    bad.append((row["seq"],p,tx.hex(),row["port"],row["txHex"]))
                    raise AssertionError(bad)
                if not rec:
                    epoch=t.t+0.046
                delta=datetime.fromisoformat(row["endAt"])-datetime.fromisoformat(rows[0]["endAt"])
                t.t=max(t.t,epoch+delta.total_seconds())
                rec.append(row["seq"])
                return bytes.fromhex(row["rxHex"])
            return rx
        t.rig.filter=inject
        s=t.execute(state="fault")
        assert len(rec)==len(rows) and not bad,(len(rec),bad)
        if waste:
            assert s["interruptedPort"]==8 and s["strokeIndex"]==4
            assert s["positionAnomaly"]["singlePositionOnly"] and s["positionAnomaly"]["raw"]==26844
            assert s["positionAnomaly"]["targetRaw"] is None and s["positionAnomaly"]["motion"] is None
            assert s["postStopReview"]["last"]==dict(raw=26844,targetRaw=0,speed=2,motion=0)
            assert not [e for e in t.runner.record.read(s["runId"])["events"]
                        if e.get("kind") in ("stroke_verified","automatic_zero_review") and e.get("strokeIndex")==4]
        else:
            for key in ("state","strokeIndex","stopAcknowledged","physicalStopConfirmed","interruptedPort","faultTransaction"):
                assert s.get(key)==original.get(key),(key,s.get(key),original.get(key))
            for key in ("reportedStopped","pumpMotion","samples","error"):
                assert s["postStopReadback"].get(key)==original["postStopReadback"].get(key)
            if original.get("postStopReview"):
                assert original["postStopReview"]["last"]==s["postStopReview"]["last"]
            assert guidance077.candidate(s) is (data["appVersion"]!="0.7.7")
        tail=inspect(t,s,nth,False)
        cols=("port","txHex","rxHex","result")
        def signature(seq):
            return [tuple(x[k] for k in cols) for x in seq]
        assert signature((tail["preStopTrace"]+tail["wireTrace"])[-len(rows):])==signature(rows)
        if backup is not None:
            shutil.copytree(t.root,backup)
        label="P8 original-tail PASS" if waste else "PASS V077 exact"
        print(f'{label} / source {data["appVersion"]}: {len(rec)} TX/RX/result/port matches incl. STOP, replayed archive agrees, fault stroke {s["strokeIndex"]}.',flush=True)


def review_flag(t,s,expected):
    from desktop import timeout078
    before=tuple(t.rig.frames)
    assert bool(timeout078.candidate(s)) is expected,(s.get("faultTransaction"),s.get("postStopReadback"))
    reopened=executor.Runner(storage=t.root, clock=lambda:t.t, app_version=VERSION)
    try:
        restored=reopened.snapshot()
        assert restored["recoveryRequired"] and restored["restarted"] and t.runner.record.marker.exists()
        assert bool(timeout078.candidate(restored)) is expected,restored.get("postStopReadback")
        assert before==tuple(t.rig.frames)
    finally:
        reopened.shutdown()


def gui_review(t,*,restart=False,waste=False):
    """After the failed stroke, test a synthetic new stable zero, not physical proof."""
    from desktop import center074
    from test_quick070 import Recovery070,WidgetRecorder,rc_panel,NoDelayEvent
    ui=Recovery070()
    ui.t=t
    ui.w=WidgetRecorder()
    ui.addCleanup(ui.w.root.destroy)
    try:
        if restart:
            t.runner.shutdown()
            ui.new_runner()
        before=len(t.rig.frames)
        s=t.runner.snapshot()
        rid=s['runId']
        saved=t.runner.record.read(rid)
        t.rig.filter=lambda *args:args[-1]
        t.rig.on_read=lambda *args:None
        t.pump.update({3:26844 if waste else 0,4:0,7:2 if waste else 1,8:0})
        t.valve.update({1:8 if waste else 1,2:8 if waste else 1})
        ui.enterContext(patch.object(rc_panel,"Event",NoDelayEvent))
        ui.ask=ui.enterContext(patch.object(rc_panel.messagebox,"askyesno",return_value=False))
        ui.enterContext(patch.object(center074,"Event",NoDelayEvent))
        app=ui.gate()
        assert guidance077.eligible(app,app.status)
        if restart:
            v=app.page
        else:
            app.page060("main","run")
            v=app.page.inline
        assert isinstance(v,guidance077.Inline) and v.last is waste
        assert len(t.rig.frames)==before
        v.inspect()
        c=v.panel.center074
        if waste:
            assert c and (c.state,c.action)==("ready","home"),(ui.w.labels(),ui.w.errors)
            assert c.snapshot.port==8 and c.snapshot.position==26844
            assert t.runner.record.marker.exists() and not ui.w.errors and not ui.ask.call_count
            assert len(t.rig.frames)>before and all(packet[1]==3 for port,packet in t.rig.frames[before:])
            assert t.runner.record.read(rid)["summary"]==saved["summary"]
            print("P8 persistent 26844 inspection PASS /","V077 restart" if restart else "V078 active monitor",
                  "/ FC03 only, no valve reselection, no homing or unlock without operator input.")
            return
        assert c and (c.state,c.action)==("ready","unlock"),(ui.w.labels(),ui.w.errors)
        assert t.runner.record.marker.exists()
        clicked=len(t.rig.frames)
        assert clicked>before and not c.submit_button.instate(("disabled",))
        c.submit_button.invoke()
        app.callback()
        assert not ui.w.errors and not ui.ask.call_count
        assert len(t.rig.frames)>clicked and not t.runner.record.marker.exists(),ui.w.labels()
        assert all(packet[1]==3 for port,packet in t.rig.frames[before:])
        for rows,minimum in ((t.rig.frames[before:clicked],3),(t.rig.frames[clicked:],5)):
            for port,r in (("COM4",3),("COM4",7),("COM5",1)):
                assert rows.count((port,modbus.read_request(128,r,2)))>=minimum,(port,r,rows)
        assert t.runner.snapshot()['state']=="idle" and v.result is not None
        after=t.runner.record.read(rid)
        assert after["summary"]==saved["summary"] and after["archiveState"]=="incomplete"
        assert after["recoveryEvents"][-1]["kind"]=="recovery_verified"
        with ZipFile(bundle077.location(t.runner.record,rid)) as z:
            assert json.loads(z.read("index.json"))["completeCapture"] is True
            assert json.loads(z.read("run.json"))["recoveryEvents"][-1]["kind"]=="recovery_verified"
        print("Guided timeout PASS /", "V077 restart" if restart else "V078 active monitor",
              "/ synthetic stable zero, Tcl click, FC03 only, fault archive preserved, no restart of motion.")
    finally:
        ui.doCleanups()


def cross_version(data,*,waste=False):
    # Use a real 077 runner-generated journal, not a fabricated 078 summary.
    from desktop import timeout078, waste052
    if not waste:
        project=data["projectSnapshot"]
        assert waste052.mapped(project,project["hardware"])
        assert timeout078.candidate(dict(data["summary"],runId=data["runId"],mode=data["mode"],recoveryRequired=True))
        print("Original V077 exported summary and port map match the V078 read-only inspection filter. Export alone cannot release a lock.")
    with TemporaryDirectory() as temporary:
        dest=Path(temporary)/"legacy"
        subprocess.run([sys.executable,"-B",__file__,"v077","--wash-journal" if waste else "--journal",str(dest)],
                       check=True,stdout=subprocess.DEVNULL)
        with simulation(data) as t:
            t.runner.shutdown()
            shutil.copytree(dest,t.root,dirs_exist_ok=True)
            gui_review(t,restart=True,waste=waste)


def samples(data,*,waste=False):
    # Harvest complete FC03 pump sets only. A singleton position 0 preceding
    # the missing target cannot complete a sample. The trajectory is consumed
    # in acquisition order rather than replayed as a fictitious new recording.
    result=[]
    partial={}
    durations=defaultdict(list)
    stopped=False
    for row in data["summary"]["wireTrace"]:
        p=row["port"]
        tx,rx=(bytes.fromhex(row[k]) for k in ("txHex","rxHex"))
        r=int.from_bytes(tx[2:4],"big")
        if rx:
            durations[p,tx].append(row["elapsedUs"]/1e6)
        if p!="COM4":
            continue
        if tx[1]==6:
            assert r==8 and tx[4:6]==bytes(2)
            stopped=True
            continue
        if r not in (3,4,7,8) or not rx:
            continue
        if r==3:
            partial={}
        for idx,val in enumerate(modbus.decode_response(tx,rx)):
            partial[r+idx]=val
        if all(k in partial for k in (3,4,7,8)):
            result.append((stopped,tuple(partial[k] for k in (3,4,7,8))))
            partial={}
    motion=[x for stop,x in result if not stop]
    post=[x for stop,x in result if stop]
    assert all(x[1:]==(0,2 if waste else 1,1) for x in motion)
    if waste:
        assert post==[(26844,0,2,0)] and sum(x[0]==0 for x in motion)==2
    elif data["appVersion"]=="0.7.7":
        assert not post and sum(x[0]==0 for x in motion)==3
    else:
        assert motion[-1][0]==26844 and post==[(26844,0,1,0)]
    return motion,post,{key:statistics.median(vals) for key,vals in durations.items()}


def project(data,mode,reg=3):
    waste=mode.startswith("p8-")
    observed,after,timing=samples(data,waste=waste)
    nth=data['summary']['strokeIndex']//2
    ok=mode in ("normal","one-loss")
    assert (mode=="persistent-26844" or waste)==bool(after)
    failed=[]
    measurements=[]
    calls=0
    live=False
    reached=False
    order=0
    stopped=False
    dropped_reply=None
    with simulation(data) as t:
        def poll(port,r,width):
            nonlocal order
            if not live or port!="COM4" or r!=3:
                return
            if stopped:
                words=after[0] if after else (0,0,1,0)
            else:
                if order<len(observed):
                    words=observed[order]
                elif waste:
                    # Only position at the hit is real. Generate paired
                    # scenarios explicitly, never promote a previous word.
                    words=(26844,0,2,int(mode=="p8-moving"))
                else:
                    words=(0,0,1,0)
                order+=1
            t.pump.update(dict(zip((3,4,7,8),words)))
        def inject(port,r,tx,rx):
            nonlocal live,calls,stopped,reached,dropped_reply
            if tx[1]==6:
                if port=="COM4" and r==4 and tx[4:6]==bytes(2):
                    calls+=1
                    live=calls==nth
                elif port=="COM4" and r==8 and live:
                    stopped=True
                else:
                    live=False
                return rx
            if not live:
                return rx
            width=int.from_bytes(tx[4:6],"big")
            if port=="COM4" and r in (3,4,7,8) and not stopped:
                measurements.append((r,width,len(failed),order))
                # Old target singleton was lost after three moving zeros. Model
                # the equivalent fresh poll failing at either paired read.
                if waste and order==len(observed)+1 and not reached:
                    if mode=="p8-no-target" and r==3:
                        reached=True
                        failed.append((r,width))
                        t.t+=.026
                        return rx[:5]  # first word only, truncated pair
                    if mode=="p8-no-motion" and r==7:
                        reached=True
                        failed.append((r,width))
                        t.t+=.110
                        return b""
                if not waste and mode not in ("normal","persistent-26844") and order==len(observed)+1 and r==reg and not reached:
                    reached=True
                    failed.append((r,width))
                    if mode=="crc":
                        t.t+=.026
                        return rx[:-1]+bytes([rx[-1]^1])
                    if mode=="partial":
                        t.t+=.026
                        return rx[:3]
                    dropped_reply=rx
                    t.t+=.110
                    return b""
                if (mode=="two-loss" or (mode=="target-loss" and r==4)) and len(failed)==1:
                    failed.append((r,width))
                    t.t+=.110
                    return b""
                if mode=="late-pair" and len(failed)==1:
                    failed.append((r,width))
                    t.t+=.023
                    return dropped_reply
                if mode=="changed-valve" and len(failed)==1:
                    t.valve[1]=t.valve[2]=6
            # Profile target exchanges from recorded medians, adding a
            # synthetic 4 ms per-frame guard. Pre/post strokes are simulated.
            t.t+=timing.get((port,tx),.024)+.004
            return rx
        t.rig.on_read=poll
        t.rig.filter=inject
        s=t.execute(state="completed" if ok else "fault")
        assert calls==(3 if ok else nth)
        tail=inspect(t,s,calls,ok)
        if not ok:
            review_flag(t,s,mode in ("two-loss","target-loss"))
        assert order>=len(observed)
        assert all((r,w) in ((3,2),(7,2)) for r,w,f,i in measurements if f==0),measurements
        if waste:
            assert s["interruptedPort"]==8 and s["strokeIndex"]==4 and stopped
            assert order>len(observed) and t.commands[-2:]==[("COM4",4,0),("COM4",8,0)]
            assert not s.get("positionReadRetries") and tail["reviewLevel"]==0
            assert not [e for e in t.runner.record.read(s["runId"])["events"]
                        if e.get("kind") in ("stroke_verified","automatic_zero_review") and e.get("strokeIndex")==4]
            if mode=="p8-no-target":
                assert failed==[(3,2)] and not s.get("positionAnomaly")
            elif mode=="p8-no-motion":
                assert failed==[(7,2)] and s["positionAnomaly"]["motion"] is None
            else:
                assert s["positionAnomaly"]["raw"]==26844
                assert s["positionAnomaly"]["motion"]==int(mode=="p8-moving")
                assert s["positionAnomaly"]["targetRaw"]==0
                gui_review(t,waste=True)
            print(f"P8 counterfactual PASS / {mode}: {len(observed)} recorded complete moving samples, synthetic hit, 1 STOP, no credit or repeat, incomplete export preserved.")
            return
        if mode=="persistent-26844":
            assert s["postStopReview"]["last"]==data["summary"]["postStopReview"]["last"]
            assert guidance077.candidate(s)
        elif mode=="normal":
            assert not failed and not s.get("positionReadRetries")
        elif mode=="one-loss":
            assert failed==[(reg,2)]
            assert s["positionReadRetries"]==1
            assert [r for r,w,f,i in measurements if f][:8]==[3,4,7,8]*2
            assert all(w==1 for r,w,f,i in measurements if f)
            assert not stopped
        elif mode in ("two-loss","target-loss"):
            assert failed==[(reg,2),(3 if mode=="two-loss" else 4,1)] and stopped
            assert s["positionReadRetries"]==1
            assert s["faultTransaction"]["noReply"]
            assert s["postStopReadback"]["reportedStopped"] is None
            gui_review(t)
        elif mode=="late-pair":
            assert failed==[(reg,2),(3,1)] and stopped
            assert s["positionReadRetries"]==1
            assert s["faultTransaction"]["errorClass"]=="ProtocolError"
        elif mode=="changed-valve":
            assert failed==[(reg,2)] and stopped
            assert s["positionReadRetries"]==1 and s["faultDevice"]=="valve"
        else:
            assert failed==[(reg,2)] and stopped
            assert not s.get("positionReadRetries")
        print(f'PASS V078 projected / source {data["appVersion"]} / {mode:16} recorded complete pre-STOP samples={len(observed)}, injected register/width={failed}, status={s["state"]}, STOP={int(stopped)}, verified export count={calls}.',flush=True)


def wash_tail():
    # A standalone sidecar, isolated from the unrelated full run. The two
    # wash cycles model a fourth stroke, not the user's unknown full recipe.
    raw=Path("upload/dispense-000004.json").read_bytes()
    doc=json.loads(raw)
    assert doc["runId"]!=json.loads(Path("upload/run.json").read_bytes())["runId"]
    assert doc.pop("sha256")==hashlib.sha256(run_record.encoded(doc)).hexdigest()
    assert doc["appVersion"]=="0.7.7" and doc["outcome"]=="fault" and not doc["captureIssue"]
    assert (doc["strokeIndex"],doc["portId"],doc["fromUl"],doc["requestedUl"],doc["flowUlMin"])==(4,8,100,0,120)
    assert doc["phase"]=="wash" and doc["windowMs"]==5000
    assert len(doc["preStopTrace"])==8 and len(doc["wireTrace"])==112
    rows=doc["preStopTrace"]+doc["wireTrace"]
    assert [row["seq"] for row in rows]==list(range(7437,7557))
    values={}
    for row in rows:
        tx,rx=(bytes.fromhex(row[k]) for k in ("txHex","rxHex"))
        assert tx and rx and not modbus.crc16(tx) and not modbus.crc16(rx)
        assert row["result"]=="ok" and row["endOffsetNs"]<=0
        assert (row["endOffsetNs"]>=-5000000000)==(row in doc["wireTrace"])
        decoded=modbus.decode_response(tx,rx)
        r,width=int.from_bytes(tx[2:4],"big"),int.from_bytes(tx[4:6],"big")
        values[row["seq"]]=(r,width,decoded)
        if tx[1]==6:
            assert row["seq"]==7549 and tx==rx==modbus.write_request(128,8,0)
        if row["port"]=="COM5" and r==1:
            assert decoded==[8,8]
        if r==27 and width==5:
            assert decoded[-1]==0
    assert values[7547]==(3,1,[26844])
    assert values[7551]==values[7553]==(8,1,[0])
    assert values[7555]==(3,2,[26844,0]) and values[7556]==(7,2,[2,0])
    assert [values[i][2] for i in (7535,7536,7537,7538)]==[[0],[0],[2],[1]]
    assert [values[i][2] for i in (7542,7543)]==[[0,0],[2,1]]
    print("P8 independent wash sidecar PASS / 100 uL, 120 uL/min, SHA-256, 112 tail + 8 prior transactions, 240 valid TX/RX CRCs.")
    print("P8 #7547 singleton position 26844, target and motion unknown then. After STOP: 26844/0, speed 2 and motion 0. Two wash cycles simulated, no corresponding run file.")
    return dict(appVersion=doc["appVersion"],summary=dict(wireTrace=rows,strokeIndex=4),
                projectSnapshot=dict(steps=[dict(id=doc["stepId"],type="wash",washPort=7,wastePort=8,
                    volumeUl=100,cycles=2,aspirateFlowUlMin=120,flowUlMin=120)]))


if sys.argv[2:3]==["--wash-journal"]:
    assert VERSION=="0.7.7"
    exact(wash_tail(),Path(sys.argv[3]),waste=True)
    sys.exit()
if sys.argv[2:3]==["--journal"]:
    assert VERSION=="0.7.7"
    exact(load(Path("upload/run.json")),Path(sys.argv[3]))
    sys.exit()
for name in ("v073.json","v075.json","run.json"):
    [path]=Path("upload").glob(name)
    case=load(path)
    if VERSION=="0.7.7":
        exact(case)
    elif case["appVersion"]!="0.7.7":
        project(case,"persistent-26844")
    else:
        cross_version(case)
        project(case,"normal")
        for reg in (3,7):
            for mode in ("one-loss","two-loss","target-loss","late-pair","changed-valve","crc","partial"):
                project(case,mode,reg)
wash=wash_tail()
if VERSION=="0.7.7":
    exact(wash,waste=True)
else:
    cross_version(wash,waste=True)
    for mode in ("p8-moving","p8-stopped","p8-no-target","p8-no-motion"):
        project(wash,mode)
