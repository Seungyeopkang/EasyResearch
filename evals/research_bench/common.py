"""Shared helpers for the research benchmarks: public PDF cache, page text, Claude Code calls."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.request import Request, urlopen

from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[2]
BENCH = Path(__file__).resolve().parent
CACHE = Path(os.environ.get("EASYRESEARCH_BENCH_CACHE", Path(tempfile.gettempdir()) / "easyresearch-bench-cache"))
MAX_DOWNLOAD = 40 * 1024 * 1024
USER_AGENT = "EasyResearch-benchmark/1.0 (public PDF fetch)"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fetch_arxiv_pdf(arxiv_id: str, expected_sha: str | None = None) -> Path:
    """Download a public arXiv PDF once into the cache; stop if a pinned hash changed."""
    require(re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", arxiv_id) is not None, f"bad arXiv id {arxiv_id}")
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"{arxiv_id}.pdf"
    if not path.exists():
        request = Request(f"https://arxiv.org/pdf/{arxiv_id}", headers={"User-Agent": USER_AGENT})
        with urlopen(request, timeout=60) as response:
            data = response.read(MAX_DOWNLOAD + 1)
        require(len(data) <= MAX_DOWNLOAD and data[:5] == b"%PDF-", f"{arxiv_id}: not a PDF or too large")
        path.write_bytes(data)
        time.sleep(3)  # arXiv asks automated clients to pace requests
    digest = sha256(path.read_bytes())
    require(expected_sha is None or digest == expected_sha, f"{arxiv_id}: PDF changed ({digest})")
    return path


def page_texts(path: Path) -> list[str]:
    reader = PdfReader(str(path))
    return [(page.extract_text() or "") for page in reader.pages]


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def claude_executable() -> str:
    default = Path(os.environ.get("USERPROFILE", "~")).expanduser() / ".local" / "bin" / "claude.exe"
    return os.environ.get("EASYRESEARCH_CLAUDE", str(default) if default.exists() else "claude")


def _clean_env():
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_"))}
    env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def subscription_record(executable: str) -> dict:
    """Refuse to run unless Claude Code is signed in with a paid claude.ai subscription (no API key)."""
    env = _clean_env()
    auth = json.loads(subprocess.run([executable, "auth", "status"], env=env, capture_output=True,
                                     check=True, encoding="utf-8", timeout=30).stdout)
    summary = {k: auth.get(k) for k in ("loggedIn", "authMethod", "apiProvider", "subscriptionType")}
    require(summary["loggedIn"] is True and summary["authMethod"] == "claude.ai"
            and summary["apiProvider"] == "firstParty"
            and str(summary["subscriptionType"]).casefold() not in {"", "free", "none", "unknown"},
            "A signed-in claude.ai subscription is required; API keys are not used")
    version = subprocess.run([executable, "--version"], env=env, capture_output=True, check=True,
                             encoding="utf-8", timeout=30).stdout.strip()
    return {"auth": summary, "cli_version": version}


def agent_definition(name: str) -> tuple[str | None, str]:
    """Model and prompt body of a project agent file in .claude/agents/."""
    text = (ROOT / ".claude" / "agents" / f"{name}.md").read_text(encoding="utf-8")
    match = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    require(match is not None, f"agent {name} has no frontmatter")
    model = re.search(r"^model:\s*(\S+)", match.group(1), re.M)
    return (model.group(1) if model else None), match.group(2).strip()


def call_claude(executable: str, prompt: str, schema: dict, *, agent: str | None = None,
                model: str | None = None, system_prompt: str | None = None, timeout: int = 600) -> dict:
    """One no-tool Claude Code call in an empty temp workspace, returning structured output and usage."""
    env = _clean_env()
    with tempfile.TemporaryDirectory(prefix="easyresearch-bench-") as work:
        work_path = Path(work)
        (work_path / "mcp.json").write_text('{"mcpServers":{}}', encoding="utf-8")
        args = [executable, "-p", "--no-session-persistence", "--strict-mcp-config",
                "--mcp-config", str(work_path / "mcp.json"), "--permission-mode", "dontAsk", "--tools", "",
                "--disable-slash-commands", "--output-format", "json", "--json-schema", json.dumps(schema)]
        args += ["--setting-sources", ""]
        cwd = work_path
        if agent:
            # Use the project agent's own instructions and model, without its tools.
            agent_model, agent_prompt = agent_definition(agent)
            model = model or agent_model
            system_prompt = agent_prompt + ("\n\n" + system_prompt if system_prompt else "") + (
                "\n\nIn this benchmark run you have no tools; all evidence is in the message. "
                "Return the result through the structured output format instead of the text receipt.")
        if model:
            args += ["--model", model]
        if system_prompt:
            args += ["--system-prompt", system_prompt]
        started = time.time()
        response = subprocess.run(args, input=prompt, cwd=cwd, env=env, capture_output=True,
                                  encoding="utf-8", timeout=timeout)
    require(response.returncode == 0, f"Claude Code exited {response.returncode}: {response.stderr[-500:]}")
    result = json.loads(response.stdout)
    require(result.get("type") == "result" and not result.get("is_error")
            and isinstance(result.get("structured_output"), dict),
            f"no structured output: {str(result.get('result'))[:300]}")
    return {
        "output": result["structured_output"],
        "models": sorted(result.get("modelUsage", {})),
        "usage": result.get("usage", {}),
        "cost_usd_equivalent": result.get("total_cost_usd"),
        "duration_s": round(time.time() - started, 1),
    }


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))
