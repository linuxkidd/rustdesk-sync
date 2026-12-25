"""Run the test suites side by side, and show the output of those that fail.

    python tests/all.py [--container IMAGE ...]    (or the .deb/.rpm in containers)
"""
import glob
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if sys.argv[1:2] == ["--container"]:
    jobs = {i: ["smoke_build.py", "--container", i] for i in sys.argv[2:]}
else:
    jobs = {os.path.basename(f): [f] for f in sorted(glob.glob(os.path.join(HERE, "test_*.py")))
            if "dashboard" not in f or "--dashboard" in sys.argv}
start, running, failed = time.time(), {}, []
for name, (script, *args) in jobs.items():
    out = open(os.path.join(HERE, f".{len(running)}.log"), "w+", encoding="utf-8", errors="replace")
    running[name] = out, subprocess.Popen([sys.executable, os.path.join(HERE, script), *args], stdout=out,
                                          stderr=subprocess.STDOUT, env={**os.environ, "PYTHONUTF8": "1"})
sys.stdout.reconfigure(errors="replace")
for name, (out, p) in running.items():
    try:
        code = p.wait(timeout=max(1, 600 - (time.time() - start)))
    except subprocess.TimeoutExpired:
        p.kill()
        code = "timed out"
    print(f"{name}: {'ok' if code == 0 else f'FAILED ({code})'}  [{time.time() - start:.0f}s]", flush=True)
    out.seek(0)
    if code != 0:
        failed.append(name)
        print(out.read()[-8000:])
    out.close()
    os.remove(out.name)
sys.exit(f"failed: {', '.join(failed)}" if failed else 0)
