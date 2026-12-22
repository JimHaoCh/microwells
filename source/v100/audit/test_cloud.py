"""Run all tests. With no graphical display, report native Tk tests as skipped."""
import argparse, gc, os, sys, unittest, tkinter
from pathlib import Path
root=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("--extracted-payload", type=Path,
                    help="Test the extracted EXE modules instead of the source tree")
args=parser.parse_args()
payload=(args.extracted_payload or root/"payload").resolve()
sys.path[:0]=[str(payload/"app"),str(payload/"vendor"),str(root/"tests")]
from importlib.util import find_spec
import desktop
if (Path(desktop.__file__).resolve() != payload/"app/desktop/__init__.py" or
        Path(find_spec("serial").origin).resolve() != payload/"vendor/serial/__init__.py" or
        desktop.VERSION != "1.0.0"):
    raise SystemExit("Incorrect test module path or version")
print("Testing", "extracted binary payload" if args.extracted_payload else "source tree",
      "Microwell Flow", desktop.VERSION, flush=True)
desktop.__path__.append(str(root/"tests/fixtures/desktop"))
if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
    standard_init=tkinter.Tk.__init__
    def init(self,*args,**kwargs):
        if kwargs.get("useTk",True):
            raise unittest.SkipTest("Requires a native graphical display")
        return standard_init(self,*args,**kwargs)
    tkinter.Tk.__init__=init
suite=unittest.defaultTestLoader.discover(str(root/'tests'))
class DesktopResult(unittest.TextTestResult):
    def stopTest(self, test):
        super().stopTest(test)
        # A single interpreter hosts many disposable Tk roots in this suite.
        # Reclaim the preceding test's destroyed Tcl objects on the main thread.
        gc.collect()


# Optionally parallelize *by test module*. Validate the complete ID list
# against discovery and include all individual outcomes in the parent log.
jobs=int(os.environ.get('MICROWELL_TEST_JOBS','1'))
if not 1 <= jobs <= 12:
    raise ValueError('Use 1 to 12 workers')
if jobs>1:
    import subprocess, time, re, collections
    from concurrent.futures import ThreadPoolExecutor
    def flatten(group):
        for item in group:
            if isinstance(item,unittest.TestSuite):
                yield from flatten(item)
            else:
                yield item
    tests=list(flatten(suite))
    parts=[[] for _ in range(jobs)]
    by_module={}
    for case in tests:
        by_module.setdefault(type(case).__module__,[]).append(case)
    for group in sorted(by_module.values(),key=len,reverse=True):
        min(parts,key=len).extend(group)
    if 'MICROWELL_TEST_WORKER' in os.environ:
        suite=unittest.TestSuite(parts[int(os.environ['MICROWELL_TEST_WORKER'])])
    else:
        start=time.monotonic()
        def launch(i):
            env=dict(os.environ,MICROWELL_TEST_WORKER=str(i))
            p=subprocess.run([sys.executable,'-B',str(Path(__file__).resolve()),*sys.argv[1:]],
                    stdout=subprocess.PIPE,stderr=subprocess.STDOUT,env=env,timeout=550)
            raw=p.stdout.decode('utf8')
            if p.returncode:
                print(raw,flush=True)
                raise SystemExit(p.returncode)
            lines=[line for line in raw.splitlines() if line.startswith('test_')]
            result=re.search(r'^passed (\d+) skipped (\d+)$',raw,re.M)
            if not result or not re.search(r'^OK(?: \(skipped=\d+\))?$',raw,re.M):
                raise RuntimeError(raw)
            ids=collections.Counter(line.split(" ... ",1)[0] for line in lines)
            if ids!=collections.Counter(map(str,parts[i])):
                raise RuntimeError('Discovered and executed tests differ in group '+str(i))
            return lines,int(result[1]),int(result[2])
        print('Independent processes by test module:',jobs,flush=True)
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            passes=skips=0
            for lines,ok,skip in pool.map(launch,range(jobs)):
                if len(lines)!=ok+skip:
                    raise RuntimeError('Incomplete test output')
                for line in lines:
                    print(line)
                sys.stdout.flush()
                passes+=ok
                skips+=skip
        if len(tests)!=passes+skips:
            raise RuntimeError('Incomplete test count')
        print('Ran %d tests in %.3fs' % (len(tests),time.monotonic()-start))
        print('OK (skipped=%d)' % skips if skips else 'OK')
        print('passed', passes, 'skipped', skips)
        sys.exit(0)

result=unittest.TextTestRunner(verbosity=2, resultclass=DesktopResult).run(suite)
print("passed",result.testsRun-len(result.skipped)-len(result.errors)-len(result.failures),"skipped",len(result.skipped))
sys.exit(0 if result.wasSuccessful() else 1)
