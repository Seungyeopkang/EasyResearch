"""Connect the Claude research lead to one local EasyResearch library."""

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time
import webbrowser

from launch import missing_packages


ROOT = Path(__file__).resolve().parents[1]
API_DIR = ROOT / "services" / "api"


def workspace_at(port):
    """Only a refused connection means the port is available for our app."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/api/health")
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError
        health = json.loads(response.read(4097))
        if not isinstance(health, dict) or health.get("status") != "ok" or health.get("pdf_parser") != "pypdf":
            raise ValueError
        scope = health.get("workspace_scope")
        if not isinstance(scope, str) or not re.fullmatch(r"[a-f0-9]{64}", scope):
            raise ValueError
        return scope
    except ConnectionRefusedError:
        return None
    except (ValueError, OSError, http.client.HTTPException) as exc:
        raise RuntimeError(f"127.0.0.1:{port}에서 EasyResearch 서재를 확인할 수 없습니다.") from exc
    finally:
        connection.close()


def expected_workspace():
    folder = Path(os.environ.get("EASYRESEARCH_DATA_DIR", str(ROOT / "data"))).resolve()
    return hashlib.sha256(os.path.normcase(str(folder)).encode("utf-8")).hexdigest(), folder


def main(argv=None):
    parser = argparse.ArgumentParser(description="EasyResearch의 Claude Code 연구 세션을 시작합니다.")
    parser.add_argument("--port", type=int, default=8000, metavar="PORT")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port는 1에서 65535 사이여야 합니다.")
    name = "claude.exe" if os.name == "nt" else "claude"
    executable = shutil.which(name)
    if executable is None:
        try:
            local = Path.home() / ".local" / "bin" / name
            if local.is_file():
                executable = str(local)
        except RuntimeError:
            pass
    if executable is None:
        print("Claude Code 실행 파일을 찾을 수 없습니다.", file=sys.stderr)
        return 1

    process = None
    try:
        scope = workspace_at(args.port)
        expected_scope, folder = expected_workspace()
        if scope is None:
            if missing_packages():
                raise RuntimeError("API 의존성을 설치하거나 실행 중인 EasyResearch 앱의 포트를 지정하세요.")
            app_env = {**os.environ, "EASYRESEARCH_DATA_DIR": str(folder)}
            process = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                                        "--port", str(args.port), "--workers", "1", "--no-access-log"],
                                       cwd=API_DIR, env=app_env)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and process.poll() is None:
                scope = workspace_at(args.port)
                if scope is not None:
                    break
                time.sleep(0.2)
            if scope is None or process.poll() is not None:
                raise RuntimeError("EasyResearch 서버를 시작하지 못했습니다.")
        if (process is not None or "EASYRESEARCH_DATA_DIR" in os.environ) and scope != expected_scope:
            raise RuntimeError("지정한 보관함과 실행 중인 앱의 보관함이 다릅니다. 포트를 확인하세요.")

        environment = {**os.environ, "EASYRESEARCH_CLAUDE_API_PORT": str(args.port),
                       "EASYRESEARCH_CLAUDE_WORKSPACE_SCOPE": scope,
                       "EASYRESEARCH_CLAUDE_SESSION_TOKEN": secrets.token_hex(32)}
        approvals_url = f"http://127.0.0.1:{args.port}/#/claude-research"
        print(f"연구·승인 화면 {approvals_url}", flush=True)
        try:
            webbrowser.open(approvals_url)
        except webbrowser.Error:
            pass
        return subprocess.run([executable, "--strict-mcp-config", "--mcp-config", ".mcp.json",
                               "--agent", "research-lead"], cwd=ROOT, env=environment, check=False).returncode
    except (RuntimeError, OSError) as exc:
        print(f"연구 세션을 시작할 수 없습니다. {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
