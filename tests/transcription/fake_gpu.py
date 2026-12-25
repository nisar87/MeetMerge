"""A stand-in for the remote GPU tool (ARCHITECTURE 12): a small script used as the command template.

It takes the same arguments as the gpu-job preset, "uploads" the inputs into a pretend remote folder, runs
the uploaded job.py there (with stub models, so no GPU and no network), brings `out` back and exits with
a chosen code. What it saw (arguments, folder content, uploaded bytes) is written to a record file so the
tests can check what would have left the PC. The real gpu-job tool is never run by tests.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPT = r'''
import importlib.util, json, os, shutil, sys, time
from pathlib import Path

args = sys.argv[1:]
mode = os.environ.get("FAKE_GPU_MODE", "ok")
base = Path(os.environ["FAKE_GPU_DIR"])
inputs, pips, out, gpu, minutes, script = [], [], "gpu-results", "L4", "60", None
i = 0
while i < len(args):
    a = args[i]
    if a in ("--in", "--pip", "--out", "--gpu", "--max"):
        v = args[i + 1]; i += 2
        if a == "--in": inputs.append(v)
        elif a == "--pip": pips.append(v)
        elif a == "--out": out = v
        elif a == "--gpu": gpu = v
        else: minutes = v
    else:
        script = a; i += 1

remote = base / "remote_content"          # stands for /content on the GPU machine
shutil.rmtree(remote, ignore_errors=True)
remote.mkdir(parents=True)
record = {"argv": args, "cwd": os.getcwd(), "cwd_files": sorted(os.listdir(".")), "inputs": inputs, "pips": pips, "out": out,
          "gpu": gpu, "minutes": minutes, "script": script, "mode": mode, "uploaded": {}}
for name in inputs + [script]:
    data = Path(name).read_bytes()         # relative to the working directory, like the real tool
    (remote / Path(name).name).write_bytes(data)
    record["uploaded"][Path(name).name] = data.hex()
(base / "record.json").write_text(json.dumps(record))

run_no = len(list(base.glob("run_*.json"))) + 1       # every run is kept: a long meeting needs several
import soundfile
record["seconds"] = {}
for stem in ("system", "mic"):
    if (remote / (stem + ".flac")).exists():
        record["seconds"][stem] = soundfile.info(str(remote / (stem + ".flac"))).duration
(base / ("run_%02d.json" % run_no)).write_text(json.dumps(record))
fail_run, _, fail_mode = os.environ.get("FAKE_GPU_FAIL_RUN", "").partition(":")
if fail_run == str(run_no):
    mode = fail_mode

def err(text):
    sys.stderr.write(text + "\n"); sys.stderr.flush()

if mode == "exit127":
    err("/bin/bash: line 1: /home/user/.local/bin/gpu-job: No such file or directory"); sys.exit(127)
if mode == "no_gpu":
    err("gpu-job: could not get a L4, see the message above. Try again in 15 minutes"); sys.exit(75)
if mode in ("timeout124", "timeout137"):
    print('MRJOB {"stage": "transcribing", "fraction": 0.2}', flush=True)
    err("gpu-job: stopped after %s minutes" % minutes); sys.exit(int(mode[-3:]))
if mode == "upload_fail":
    err("error: upload of system.flac failed: connection reset"); sys.exit(1)
if mode == "other":
    print("some tool output"); err("something unexpected happened"); sys.exit(5)
if mode == "busy":
    err("gpu-job: another GPU job is running, waiting for it to finish"); time.sleep(float(os.environ.get("FAKE_GPU_BUSY_SECONDS", "0.6")))
if mode == "hang":
    print('MRJOB {"stage": "transcribing", "fraction": 0.1}', flush=True)
    stop = base / "stop_requested"
    end = time.time() + 60
    while time.time() < end and not stop.exists():
        time.sleep(0.05)
    if stop.exists():
        (base / "gpu_switched_off").write_text("yes"); err("gpu-job: GPU is off"); sys.exit(130)
    sys.exit(1)

# ---- run the uploaded job.py on the "remote machine", with stub models
spec = importlib.util.spec_from_file_location("job", str(remote / Path(script).name))
job = importlib.util.module_from_spec(spec); spec.loader.exec_module(job)
params = json.loads((remote / "params.json").read_text(encoding="utf-8"))

def report(stage, fraction):
    obj = {"stage": stage}
    if fraction is not None: obj["fraction"] = round(fraction, 3)
    print("MRJOB " + json.dumps(obj), flush=True)

def transcribe(audio, stream, p, on_fraction):
    on_fraction(0.5); on_fraction(1.0)
    w = lambda s, e, t: {"start": s, "end": e, "text": t, "prob": 0.9}
    if stream == "system":
        return [{"start": 0.1, "end": 0.9, "text": "Hello there. Hi Anna.",
                 "words": [w(0.1, 0.2, " Hello"), w(0.2, 0.4, " there."), w(0.6, 0.7, " Hi"), w(0.7, 0.9, " Anna.")]}], "en"
    return [{"start": 0.45, "end": 0.55, "text": "Yes.", "words": [w(0.45, 0.55, " Yes.")]}], "en"

remote_out = remote / "out"
def profiles(audio, turns, p):
    # raw speaker 0 is Anna in odd runs and Ben in even runs: only the voice tells them apart
    anna, ben = {"seconds": 9.0, "vector": [1.0, 0.05, 0.0]}, {"seconds": 9.0, "vector": [0.0, 0.1, 1.0]}
    return {0: anna, 1: ben} if run_no % 2 else {0: ben, 1: anna}

print("installing packages ...", flush=True)
if mode == "real":                         # the real job.py with real (small) models on this PC's CPU
    params["device"], params["compute_type"] = "cpu", "int8"
    job.run(params, str(remote), str(remote_out), report, models_dir=os.environ["FAKE_GPU_MODELS"])
    shutil.copytree(remote_out, out, dirs_exist_ok=True)
    sys.exit(0)
rc = 0
try:
    if mode == "script_error":
        def transcribe(audio, stream, p, on_fraction):
            raise RuntimeError("CUDA failed with error out of memory")
    job.run(params, str(remote), str(remote_out), report, transcribe_fn=transcribe, diarize_fn=lambda a, p: [(0.0, 0.5, 0), (0.5, 1.0, 1)], profile_fn=profiles)
except job.JobError as e:
    err("job failed: %s" % e); rc = 1

if mode == "lost_results":
    err("gpu-job: could not bring the results back"); sys.exit(1)
os.makedirs(out, exist_ok=True)
for f in remote_out.iterdir():
    shutil.copyfile(f, Path(out) / f.name)
if mode == "bad_result":
    (Path(out) / "result.json").write_text('{"schema_version": 1, "segments": "nonsense"}')
if mode == "no_result":
    (Path(out) / "result.json").unlink()
if mode == "nonzero_with_result":
    rc = 9
err("gpu-job: results saved in " + out)
sys.exit(rc)
'''

CANCEL_SCRIPT = r'''
import os, sys
from pathlib import Path
base = Path(sys.argv[1])
(base / "cancel_command_ran").write_text(" ".join(sys.argv[2:]))
(base / "stop_requested").write_text("1")
'''


def install(folder: Path) -> tuple[str, str, Path]:
    """Write the two scripts into `folder`. Returns (command template, cancel command, folder of the records)."""
    folder.mkdir(parents=True, exist_ok=True)
    tool = folder / "fake_gpu_job.py"
    cancel = folder / "fake_cancel.py"
    tool.write_text(SCRIPT, encoding="utf-8")
    cancel.write_text(CANCEL_SCRIPT, encoding="utf-8")
    py = Path(sys.executable).as_posix()
    template = f'"{py}" "{tool.as_posix()}" --max {{minutes}} --gpu {{gpu}} {{inputs}} {{pips}} --out {{out}} {{job}}'
    cancel_command = f'"{py}" "{cancel.as_posix()}" "{folder.as_posix()}" -INT'
    return template, cancel_command, folder


def read_record(folder: Path) -> dict:
    return json.loads((folder / "record.json").read_text(encoding="utf-8"))
