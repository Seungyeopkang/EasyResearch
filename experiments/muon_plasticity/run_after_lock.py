"""Wait until the user has locked the experiment plan in the app, then run evaluation, replication, checks.

usage: run_after_lock.py CYCLE_ID PLAN_HASH DATA_DIR
Only reads the app. Stops without running anything if the plan is rejected or a different plan is locked.
"""
import hashlib
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
cycle, plan_hash, data = sys.argv[1:4]


def workflow():
    with urllib.request.urlopen(f"http://127.0.0.1:8765/api/research-cycles/{cycle}/workflow", timeout=30) as reply:
        return json.load(reply)["state"]


for _ in range(12 * 60 * 6):
    state = workflow()
    if state["stage"] == "report":
        break
    if state["phase"] != "awaiting_approval" or state["pending"]["artifact"].get("plan_hash") != plan_hash:
        sys.exit("The pending plan was rejected or replaced; nothing was run.")
    time.sleep(10)
else:
    sys.exit("No approval within 12 hours; nothing was run.")

with urllib.request.urlopen(f"http://127.0.0.1:8765/api/research-cycles/{cycle}/experiment-plan", timeout=30) as reply:
    locked = json.load(reply)
if plan_hash not in json.dumps(locked):
    sys.exit("The locked plan is not the reviewed one; nothing was run.")

files = [*sorted(HERE.glob("*.py")), HERE / "results" / "tune" / "chosen.json"]
stamp = {"cycle": cycle, "plan_hash": plan_hash, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
         "sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}
(HERE / "results" / "provenance.json").write_text(json.dumps(stamp, indent=1))
print("plan locked; starting", stamp["started"], flush=True)
for step in (["main_run.py", "--data", data], ["analyze.py", "main"], ["main_run.py", "--data", data, "--replication"],
             ["analyze.py", "replication"], ["decay_check.py", "--data", data]):
    print("==", " ".join(step), flush=True)
    subprocess.run([sys.executable, *step], cwd=HERE, check=True)
