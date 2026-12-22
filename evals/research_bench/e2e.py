"""B4 multi-topic end-to-end benchmark.

Runs the research-lead agent through managed /research cycles on several public topics against a
running EasyResearch app (a demo data folder, never the user's library). OpenAlex searches stay
behind the app's approval screen, so a person approves them between `start` and `resume`.

  python evals/research_bench/e2e.py start  --port 8765   # launch one session per topic
  python evals/research_bench/e2e.py status --port 8765   # pending approvals and session state
  python evals/research_bench/e2e.py resume --port 8765   # continue every session after approvals
  python evals/research_bench/e2e.py report --port 8765   # metrics from logs and cycle records
"""

import argparse
import datetime as dt
import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import BENCH, ROOT, claude_executable, read_json, require, subscription_record, write_json

HERE = BENCH / "e2e"
TOPICS = HERE / "topics.json"
STATE = HERE / "results" / "state.json"
LOGS = HERE / "results" / "logs"
STAGES = ("planning", "literature_search", "close_reading", "hypothesis", "verification", "experiment",
          "report")


def api(port, path):
    with urlopen(f"http://127.0.0.1:{port}{path}", timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def environment(port, state):
    health = api(port, "/api/health")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_"))}
    env.update({"EASYRESEARCH_CLAUDE_API_PORT": str(port),
                "EASYRESEARCH_CLAUDE_WORKSPACE_SCOPE": health["workspace_scope"],
                "EASYRESEARCH_CLAUDE_SESSION_TOKEN": state["token"], "PYTHONIOENCODING": "utf-8"})
    return env


def launch(executable, message, log, env, session=None, resume=False):
    args = [executable, "-p", message, "--strict-mcp-config", "--mcp-config", ".mcp.json",
            "--agent", "research-lead", "--allowedTools", "mcp__easyresearch", "Agent", "Skill",
            "--max-turns", "150", "--output-format", "stream-json", "--verbose"]
    if resume:
        args[3:3] = ["--resume", session]
    elif session:
        args[3:3] = ["--session-id", session]
    log.parent.mkdir(parents=True, exist_ok=True)
    handle = open(log, "a", encoding="utf-8")
    return subprocess.Popen(args, cwd=ROOT, env=env, stdout=handle, stderr=subprocess.STDOUT)


def start(port):
    require(not STATE.exists(), f"{STATE} exists; remove it to start a new round")
    executable = claude_executable()
    state = {"date": dt.date.today().isoformat(), "port": port, "token": secrets.token_hex(32),
             "claude": subscription_record(executable), "runs": []}
    env = environment(port, state)
    procs = []
    for topic in read_json(TOPICS):
        session = __import__("uuid").uuid4().hex
        session = f"{session[:8]}-{session[8:12]}-{session[12:16]}-{session[16:20]}-{session[20:]}"
        log = LOGS / f"{topic['id']}.jsonl"
        procs.append(launch(executable, f"/research {topic['topic']}", log, env, session=session))
        state["runs"].append({"id": topic["id"], "topic": topic["topic"], "session": session, "log": str(log),
                              "turns_started": 1})
    write_json(STATE, state)
    for proc in procs:
        proc.wait()
    print(f"{len(procs)} sessions stopped; open Claude 연구·승인 to review pending requests, then run resume")


def resume(port, message):
    state = read_json(STATE)
    executable = claude_executable()
    env = environment(port, state)
    procs = []
    for run in state["runs"]:
        procs.append(launch(executable, message, Path(run["log"]), env, session=run["session"], resume=True))
        run["turns_started"] += 1
    write_json(STATE, state)
    for proc in procs:
        proc.wait()
    print("all sessions stopped; run status or report")


def parse_log(path):
    tools, agents, cost, results = {}, {}, 0.0, []
    cycle = None
    for line in open(path, encoding="utf-8", errors="replace"):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "assistant":
            for block in event["message"].get("content", []):
                if block.get("type") == "tool_use":
                    name = block["name"].replace("mcp__easyresearch__", "")
                    tools[name] = tools.get(name, 0) + 1
                    if name == "Agent":
                        kind = block["input"].get("subagent_type", "?")
                        agents[kind] = agents.get(kind, 0) + 1
        if event.get("type") == "user":
            for block in event["message"].get("content", []) if isinstance(event["message"].get("content"), list) else []:
                found = re.search(r'"cycle_id":\s*"([0-9a-f-]{36})"', json.dumps(block))
                cycle = cycle or (found.group(1) if found else None)
        if event.get("type") == "result":
            cost += event.get("total_cost_usd") or 0
            results.append({"turns": event.get("num_turns"), "duration_ms": event.get("duration_ms"),
                            "is_error": event.get("is_error")})
    return {"tools": tools, "workers": agents, "cost_usd_equivalent": round(cost, 3), "invocations": results,
            "cycle_id": cycle}


def cycle_for(port, topic):
    items = api(port, "/api/research-cycles?limit=200")["items"]
    matches = [c for c in items if c["topic"].strip() == topic.strip()]
    return max(matches, key=lambda c: c["created_at"]) if matches else None


def status(port):
    state = read_json(STATE)
    pending = api(port, "/api/research-approvals")["requests"]
    print(f"pending approvals: {sum(r['status'] == 'approval_required' for r in pending)}")
    for run in state["runs"]:
        parsed = parse_log(run["log"])
        cycle = cycle_for(port, run["topic"])
        print(run["id"], cycle and cycle["id"][:8], cycle and cycle["current_stage"], cycle and cycle["revision"],
              parsed["workers"], parsed["cost_usd_equivalent"])


def report(port):
    state = read_json(STATE)
    approvals_seen = {}
    rows = []
    for run in state["runs"]:
        parsed = parse_log(run["log"])
        stages, revision = [], None
        found = cycle_for(port, run["topic"])
        if found:
            parsed["cycle_id"] = found["id"]
            cycle = api(port, f"/api/research-cycles/{found['id']}?limit=200")
            stages = [e["stage"] for e in cycle.get("events", [])]
            revision = found["revision"]
        reached = max((STAGES.index(s) for s in stages if s in STAGES), default=-1)
        rows.append({"id": run["id"], "topic": run["topic"], "cycle_id": parsed["cycle_id"],
                     "stage_events": stages, "furthest_stage": STAGES[reached] if reached >= 0 else None,
                     "revision": revision, "human_resumes": run["turns_started"] - 1,
                     "workers": parsed["workers"], "tools": parsed["tools"],
                     "verify_quote_calls": parsed["tools"].get("verify_quote", 0),
                     "arxiv_imports": parsed["tools"].get("research_import_public_arxiv", 0),
                     "openalex_requests": parsed["tools"].get("search_literature", 0)
                     + parsed["tools"].get("get_related", 0),
                     "cost_usd_equivalent": parsed["cost_usd_equivalent"],
                     "active_minutes": round(sum((r["duration_ms"] or 0) for r in parsed["invocations"]) / 60000, 1)})
    reached = [r["furthest_stage"] for r in rows]
    summary = {"topics": len(rows),
               "furthest_stage_counts": {s: reached.count(s) for s in STAGES if s in reached},
               "mean_openalex_approvals": round(sum(r["openalex_requests"] for r in rows) / len(rows), 2),
               "mean_human_resumes": round(sum(r["human_resumes"] for r in rows) / len(rows), 2),
               "mean_cost_usd_equivalent": round(sum(r["cost_usd_equivalent"] for r in rows) / len(rows), 3),
               "mean_active_minutes": round(sum(r["active_minutes"] for r in rows) / len(rows), 1),
               "worker_calls": {k: sum(r["workers"].get(k, 0) for r in rows)
                                for k in sorted({k for r in rows for k in r["workers"]})}}
    out = {"benchmark": "B4 multi-topic end-to-end", "date": state["date"], "claude": state["claude"],
           "summary": summary, "runs": rows}
    path = HERE / "results" / f"result-{state['date']}.json"
    write_json(path, out)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"saved {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("start", "status", "resume", "report"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--message", default=(
        "The OpenAlex requests you queued were reviewed in the app. Redeem each pending request once with "
        "approval_status and continue the managed cycle. Delegate close reading to paper-analyst and citation "
        "checks to citation-checker. Stop at the next point that needs a person's decision and summarize."))
    args = parser.parse_args()
    {"start": lambda: start(args.port), "status": lambda: status(args.port),
     "resume": lambda: resume(args.port, args.message), "report": lambda: report(args.port)}[args.command]()


if __name__ == "__main__":
    main()
