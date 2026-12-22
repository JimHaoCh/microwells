"""Check the EXE's own Python files on the host interpreter. No Windows binary or physical serial I/O."""
import io, os, sys, subprocess, tempfile, zipfile
from pathlib import Path
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'build'))
import package
if not __debug__:
    raise SystemExit("Run without -O")
data=package.OUTPUT.read_bytes()
items=package.common_files()
package.verify(data,items)
common=package.payload(data,'common')
assert package.resource_members(common)==items
assert not any(Path(k).stem in package.EXCLUDE for k in items)
with tempfile.TemporaryDirectory() as d:
    folder=Path(d)
    with zipfile.ZipFile(io.BytesIO(common)) as z:
        z.extractall(folder)
    app=folder/'payload/app'
    env=dict(os.environ,PYTHONPATH=os.pathsep.join(map(str,[app,folder/'payload/vendor',root/'tests'])),
             LOCALAPPDATA=str(folder/'profile'),APPDATA=str(folder/'profile'),HOME=d,PYTHONNOUSERSITE='1')
    def run(*args,expected=0):
        p=subprocess.run([sys.executable,'-B',*args],cwd=d,env=env,timeout=600)
        assert p.returncode==expected,(args[0],p.returncode)
    run('-c',"""
import importlib,sys
from pathlib import Path
import serial,desktop
assert serial.VERSION=='3.5' and desktop.VERSION=='1.0.0'
app=Path.cwd()/'payload/app'
assert Path(serial.__file__).resolve().is_relative_to(app.parent/'vendor')
paths=list(app.rglob('*.py'))
for f in paths:
    name='.'.join(f.relative_to(app).with_suffix('').parts)
    m=importlib.import_module(name.removesuffix('.__init__'))
    assert Path(m.__file__).resolve()==f
print('Imported',len(paths),'packaged application modules plus pySerial',serial.VERSION,'with host Python',sys.version.split()[0],flush=True)
""")
    for arg in ('--smoke','--check-hardware-stack','--offline','--unknown'):
        run('-m','desktop',arg,expected=2)
    assert not (folder/'profile').exists()
    print('Retired/unknown switches rejected at Python entry point.',flush=True)
    run('-c',"""
from desktop import rc_pair
from test_auto036 import LinkedFlow
t=LinkedFlow()
try:
    t.setUp()
    t.project=rc_pair.candidate(t.project,'isolated',lambda a,b:a)
    try:
        result=t.execute()
        assert [v for _,r,v in t.commands if r==2]==[7,8]
        assert [v for _,r,v in t.commands if r==4]==[10,0]
        assert result['state']=='completed'
        print('P7 to P8 one 10 uL cycle completed against an in-memory transport.',flush=True)
    finally:
        t.tearDown()
finally:
    t.doCleanups()
""")
    # Discover all tests, including new 1.0.0 checks. Test fixtures stay
    # outside the EXE. The runner verifies the actual imported module paths.
    run(str(root/'audit/test_cloud.py'), '--extracted-payload', str(folder/'payload'))
    print("PASS. Host Python only. No Windows runtime, USB adapters, or physical equipment tested.")
