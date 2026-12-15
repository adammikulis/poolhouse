"""Throwaway: the approval window build with the compiler's own words."""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "tests")
sys.path.insert(0, "scripts")
root = Path("app/native-approval").resolve()
real = subprocess.run


def loud(argv, *args, **kwargs):
    kwargs.pop("check", None)
    kwargs["capture_output"] = True
    kwargs["text"] = True
    done = real(argv, *args, **kwargs)
    if done.returncode:
        print("FAILED", [str(each) for each in argv][:6], done.returncode, flush=True)
        print((done.stdout or "")[-3000:], (done.stderr or "")[-6000:], flush=True)
        raise SystemExit(1)
    return done


subprocess.run = loud
import importlib.util
spec = importlib.util.spec_from_file_location("native_approval_build", root / "build.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)
import tempfile
with tempfile.TemporaryDirectory() as directory:
    env = {**os.environ, "HOME": directory, "TMPDIR": directory}
    build.compile_sources(Path(directory) / "approval", Path(directory), env=env)
    print("BUILT")
