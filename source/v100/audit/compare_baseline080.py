"""Compare V0.8.5 and V1.0.0 request bytes and model waits. Memory transport only.
Usage: python -B audit/compare_baseline080.py path/to/source/v085 [path/to/extracted/v100]
"""
import hashlib, json, subprocess, sys
from pathlib import Path
root = Path(__file__).resolve().parents[1]
if not __debug__:
    raise RuntimeError('Run without -O')
if __name__ == "__main__" and sys.argv[1:2] == ["--memory-case"]:
    target=Path(sys.argv[2])
    sys.path[:0]=[str(target/"payload"/"app"),str(target/"payload"/"vendor"),str(root/"tests")]
    from desktop import VERSION
    import test_loop073 as loops
    import test_settled067 as recipe
    import executor
    assert Path(executor.__file__).resolve()==target/'payload/app/executor.py'
    results=[]
    for name, faults, steps in (
        ("P8 normal x3", [0,0,0], [recipe.wash(cycles=3)]),
        ("P1 infusion", [0], [recipe.infusion()]),
        ("P1 chip rinse", [0,0], [recipe.wash(chip=True,cycles=2)]),
        ("P8 then P1", [0,0,0], [recipe.infusion(condition=20,cycles=2)]),
        ("P8 isolated L1", [1], [recipe.wash()]),
        ("P8 isolated L2", [2], [recipe.wash()]),
        ("P1 isolated L2", [2], [recipe.infusion()]),
        ("P1 earlier outlier", ['B'], [recipe.infusion()])):
        c=loops.PerDispense()
        try:
            c.setUp()
            c.script=faults
            c.t.project['steps']=steps
            waits=[]
            advance=c.t.runner.wait
            def wait(x):
                waits.append(round(x,7))
                advance(x)
            c.t.runner.wait=wait
            s=c.t.execute()
            assert s['state']=='completed' and not s['recoveryRequired']
            frames=[(p,frame.hex()) for p,frame in c.t.rig.frames]
            writes=[(port,frame.hex()) for port,frame in c.t.rig.frames if frame[1]!=3]
            assert len(writes)==len(c.t.commands)
            results.append([name,len(frames),len(c.t.commands),len(c.stops),len(waits),
                hashlib.sha256(json.dumps([frames,waits]).encode()).hexdigest()])
        finally:
            c.doCleanups()
    print(json.dumps([VERSION,results]))
elif __name__=='__main__':
    def report(path,version):
        line=subprocess.check_output([sys.executable,'-I','-B',str(Path(__file__).resolve()),
                                      '--memory-case',str(path.resolve())],text=True)
        actual,rows=json.loads(line)
        if actual!=version:raise ValueError("Wrong version: "+actual)
        return rows
    prior=report(Path(sys.argv[1]),'0.8.5')
    new=report(Path(sys.argv[2]) if len(sys.argv)>2 else root,'1.0.0')
    assert len(prior)==len(new)==8
    for before,after in zip(prior,new):
        assert before[0]==after[0] and before[2:]==after[2:],(before,after)
        assert after[1]==before[1],(before,after)
    print('In-memory V0.8.5 and V1.0.0: case, original requests, new requests, writes, STOPs, runner waits, digest')
    for before,row in zip(prior,new): print(row[0],before[1],*row[1:])
    print('PASS: same ordered RTU request bytes and programmed Runner waits in all eight simulations. No physical timing measurements.')
