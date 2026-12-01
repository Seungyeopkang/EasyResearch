"""Reproducible local baseline and opt-in isolated code execution.

The built-in baseline is trusted static code. Arbitrary or model-generated code
must only go through the Docker path. Containers share a host kernel and are
not a complete boundary against hostile code; use a dedicated VM for that.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Sequence


BASELINE_CODE = '''import json, random, math, sys
payload = json.load(sys.stdin)
values = payload["values"]
rng = random.Random(payload["seed"])
indices = list(range(len(values)))
rng.shuffle(indices)
cut = max(1, min(len(indices) - 1, int(len(indices) * 0.8)))
train = [values[i] for i in indices[:cut]]
test = [values[i] for i in indices[cut:]]
prediction = sum(train) / len(train)
rmse = math.sqrt(sum((v - prediction) ** 2 for v in test) / len(test))
print(json.dumps({"baseline": "train_mean", "prediction": prediction, "test_rmse": rmse, "train_count": len(train), "test_count": len(test)}, sort_keys=True))
'''
OUTPUT_LIMIT = 128 * 1024
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")

# The locked runner intentionally uses only a fixed local Docker endpoint.  The
# endpoint is passed on every Docker CLI invocation so a caller's Docker
# context or DOCKER_HOST cannot redirect code or data to a remote daemon.
_LOCKED_ENDPOINT_LINUX = "unix:///var/run/docker.sock"
_LOCKED_ENDPOINT_WINDOWS = (
    "npipe:////./pipe/dockerDesktopLinuxEngine",
    "npipe:////./pipe/docker_engine",
)
_LOCKED_CHILD_OUTPUT_LIMIT = 48 * 1024

# This process is PID 1 in the container. It reads a bounded request, runs the
# proposal as a separate process, and kills its process group at the watchdog
# deadline. Its response contains only a bounded, base64 encoded stdout frame;
# user code never executes in the host process.
_LOCKED_SUPERVISOR = r'''import base64, json, os, signal, subprocess, sys, threading
LIMIT = 48 * 1024
def frame(status, exit_code, output=b"", truncated=False):
    value = {"protocol": 1, "status": status, "exit_code": exit_code,
             "stdout_b64": base64.b64encode(output).decode("ascii"),
             "stdout_truncated": bool(truncated)}
    sys.stdout.write(json.dumps(value, separators=(",", ":")) + "\n")
    sys.stdout.flush()
def drain(stream, save):
    kept = bytearray()
    truncated = False
    while True:
        chunk = stream.read(8192)
        if not chunk:
            break
        if save:
            left = LIMIT - len(kept)
            if len(chunk) > left:
                truncated = True
            if left > 0:
                kept.extend(chunk[:left])
    return bytes(kept), truncated
try:
    raw = sys.stdin.buffer.read(256 * 1024 + 1)
    if len(raw) > 256 * 1024:
        raise ValueError()
    request = json.loads(raw.decode("utf-8"))
    code = request["code"]
    seconds = request["watchdog_seconds"]
    if request.get("task") == "metric":
        payload = json.dumps({"data": request["data"], "seed": request["seed"]},
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
    else:
        payload = json.dumps({"train_values": request["values"], "seed": request["seed"],
                              "test_count": request["test_count"]},
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
    child = subprocess.Popen([sys.executable, "-I", "-c", code],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, start_new_session=True)
    captured = {}
    out_thread = threading.Thread(target=lambda: captured.update(stdout=drain(child.stdout, True)), daemon=True)
    err_thread = threading.Thread(target=lambda: drain(child.stderr, False), daemon=True)
    out_thread.start()
    err_thread.start()
    def write_child_input():
        try:
            child.stdin.write(payload)
            child.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass
    writer = threading.Thread(target=write_child_input, daemon=True)
    writer.start()
    try:
        child.wait(timeout=seconds)
        status = "completed"
    except subprocess.TimeoutExpired:
        status = "timeout"
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except OSError:
            child.kill()
        child.wait()
    writer.join(timeout=1)
    out_thread.join(timeout=2)
    err_thread.join(timeout=2)
    stdout, truncated = captured.get("stdout", (b"", False))
    frame(status, child.returncode, stdout, truncated)
except BaseException:
    frame("supervisor_failed", None)
'''


class CodexProviderError(Exception):
    """Provider-reported availability or authentication failure."""

    def __init__(self, code: str):
        if code not in {"codex_unavailable", "codex_auth_required", "codex_unsafe_configuration", "codex_timeout", "codex_failed"}:
            raise ValueError("unsupported provider error")
        super().__init__(code)
        self.code = code


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _payload(values: Sequence[float], seed: int) -> bytes:
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**32:
        raise ValueError("seed must be an integer from 0 to 2**32 - 1")
    if not 2 <= len(values) <= 10000:
        raise ValueError("values must contain 2 to 10000 finite numbers")
    numbers = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value) > 1e100:
            raise ValueError("values must contain finite numbers with magnitude at most 1e100")
        numbers.append(float(value))
    return json.dumps({"seed": seed, "values": numbers}, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _run(command: list, data: bytes, timeout: int, cleanup: Optional[Callable[[], bool]] = None,
         env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    started = _now()
    tick = time.monotonic()
    output: Dict[str, bytearray] = {"stdout": bytearray(), "stderr": bytearray()}
    truncated = {"stdout": False, "stderr": False}
    timed_out = False
    try:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env)
    except OSError as exc:
        return {"status": "unavailable", "error": type(exc).__name__, "exit_code": None,
                "started_at": started, "finished_at": _now(), "duration_seconds": time.monotonic() - tick,
                "stdout": "", "stderr": "", "output_truncated": truncated}

    def read_stream(name: str, stream: Any) -> None:
        while True:
            chunk = stream.read(8192)
            if not chunk:
                break
            remaining = OUTPUT_LIMIT - len(output[name])
            if len(chunk) > remaining:
                truncated[name] = True
            if remaining > 0:
                output[name].extend(chunk[:remaining])
        stream.close()

    threads = [threading.Thread(target=read_stream, args=(name, stream), daemon=True)
               for name, stream in (("stdout", proc.stdout), ("stderr", proc.stderr))]
    for thread in threads:
        thread.start()

    def write_input() -> None:
        try:
            proc.stdin.write(data)
            proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass

    writer = threading.Thread(target=write_input, daemon=True)
    writer.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        proc.wait()
    cleanup_ok = True
    if timed_out and cleanup is not None:
        cleanup_ok = cleanup()
    writer.join(timeout=1)
    for thread in threads:
        thread.join(timeout=2)
    return {"status": "timeout" if timed_out else "completed" if proc.returncode == 0 else "failed",
            "exit_code": proc.returncode, "started_at": started, "finished_at": _now(),
            "duration_seconds": time.monotonic() - tick,
            "stdout": bytes(output["stdout"]).decode("utf-8", errors="replace"),
            "stderr": bytes(output["stderr"]).decode("utf-8", errors="replace"),
            "output_truncated": truncated, "cleanup_ok": cleanup_ok}


def run_baseline(values: Sequence[float], seed: int = 42, timeout: int = 10) -> Dict[str, Any]:
    """Run the built-in mean predictor; callers must save the returned record."""
    if not 1 <= timeout <= 60:
        raise ValueError("timeout must be between 1 and 60 seconds")
    data = _payload(values, seed)
    command = [sys.executable, "-I", "-c", BASELINE_CODE]
    record = _run(command, data, timeout)
    record.update({"kind": "fixed_baseline", "seed": seed, "command": command,
                   "code_sha256": _hash(BASELINE_CODE.encode("utf-8")), "data_sha256": _hash(data),
                   "input_data": json.loads(data.decode("utf-8")),
                   "environment": {"python": sys.version, "platform": platform.platform(), "processor": platform.processor()},
                   "timeout_seconds": timeout})
    return record


def run_container(code: str, values: Sequence[float], image_digest: str, seed: int = 42,
                  timeout: int = 30) -> Dict[str, Any]:
    """Run explicit code with no host mounts or network in a local Docker image.

    Image must be a locally present immutable ``sha256:...`` image ID containing
    Python. Pulling is disabled. Never fall back to running code on the host.
    """
    if not isinstance(code, str) or not code or len(code.encode("utf-8")) > 64 * 1024:
        raise ValueError("code must be nonempty and at most 64 KiB")
    if not _DIGEST.fullmatch(image_digest):
        raise ValueError("image_digest must be an immutable local sha256 image ID")
    if not 1 <= timeout <= 120:
        raise ValueError("timeout must be between 1 and 120 seconds")
    data = _payload(values, seed)
    docker = shutil.which("docker")
    common = {"kind": "isolated_code", "seed": seed, "image_digest": image_digest,
              "code_sha256": _hash(code.encode("utf-8")), "data_sha256": _hash(data),
              "input_data": json.loads(data.decode("utf-8")),
              "timeout_seconds": timeout, "environment": {"host_platform": platform.platform(), "image_id": image_digest}}
    if docker is None:
        return dict(common, status="unavailable", error="docker_not_installed", exit_code=None,
                    command=None, stdout="", stderr="")
    name = "easyresearch-" + uuid.uuid4().hex
    command = [docker, "run", "--rm", "--name", name, "--pull", "never", "--network", "none",
               "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
               "--pids-limit", "64", "--memory", "256m", "--cpus", "1", "--user", "65534:65534",
               "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m", "--env", "PYTHONHASHSEED=" + str(seed),
               "--entrypoint", "python", "-i", image_digest, "-I", "-c", code]

    def cleanup() -> bool:
        try:
            result = subprocess.run([docker, "rm", "-f", name], capture_output=True, timeout=10)
            return result.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    result = _run(command, data, timeout, cleanup)
    result.update(common)
    result["command"] = command
    if result["status"] == "failed":
        error_text = result["stderr"].lower()
        if "cannot connect to the docker daemon" in error_text or "failed to connect to the docker api" in error_text:
            result["status"] = "unavailable"
            result["error"] = "docker_daemon_unavailable"
    return result


def _locked_docker_env() -> Dict[str, str]:
    """Return an environment that cannot select a Docker context or TLS host."""
    return {key: value for key, value in os.environ.items()
            if not key.upper().startswith("DOCKER_")}


def _locked_docker(docker: str, endpoint: str, args: Sequence[str], *,
                   input_data: Optional[bytes] = None, timeout: int = 10,
                   config_dir: str) -> subprocess.CompletedProcess:
    """Run the Docker CLI with a fresh config and an explicit local endpoint."""
    command = [docker, "--config", config_dir, "--host", endpoint, *args]
    return subprocess.run(command, input=input_data, capture_output=True,
                          timeout=timeout, env=_locked_docker_env(), check=False)


def locked_container_fingerprint() -> str:
    """Fingerprint the authoritative module so policy or parser edits need re-approval."""
    try:
        with open(__file__, "rb") as source:
            module_bytes = source.read()
    except OSError as exc:
        raise RuntimeError("locked runner source fingerprint unavailable") from exc
    return "sha256:" + _hash(module_bytes)


def _locked_result(*, status: str, exit_code: Optional[int], code_sha256: str,
                   image_digest: str, data_sha256: str, container_input_sha256: str,
                   train_count: Optional[int], test_count: Optional[int], started_at: str, tick: float,
                   environment: Optional[Dict[str, Any]] = None, error: Optional[str] = None,
                   test_rmse: Optional[float] = None,
                   metric_value: Optional[float] = None) -> Dict[str, Any]:
    result = {
        "status": status,
        "exit_code": exit_code,
        "code_sha256": code_sha256,
        "image_digest": image_digest,
        "data_sha256": data_sha256,
        "container_input_sha256": container_input_sha256,
        "test_rmse": test_rmse,
        "train_count": train_count,
        "test_count": test_count,
        "environment": environment or {"host_os": platform.system(), "host_arch": platform.machine()},
        "started_at": started_at,
        "finished_at": _now(),
        "duration_seconds": time.monotonic() - tick,
        "error": error,
    }
    if metric_value is not None:
        result["metric_value"] = metric_value
    return result


def _locked_error_detail(stdout: Any) -> Optional[str]:
    """Recognize daemon availability errors without returning Docker text."""
    if not isinstance(stdout, str):
        return None
    lowered = stdout.lower()
    if ("cannot connect to the docker daemon" in lowered or
            "failed to connect to the docker api" in lowered or
            "error during connect" in lowered):
        return "docker_daemon_unavailable"
    return None


def _locked_decode_frame(stdout: str) -> Optional[Dict[str, Any]]:
    """Extract a bounded, versioned frame from the trusted container supervisor."""
    try:
        frame = json.loads(stdout)
        if (not isinstance(frame, dict) or
                set(frame) != {"protocol", "status", "exit_code", "stdout_b64", "stdout_truncated"} or
                frame.get("protocol") != 1 or
                frame.get("status") not in {"completed", "timeout", "supervisor_failed"}):
            return None
        encoded = frame.get("stdout_b64")
        if not isinstance(encoded, str):
            return None
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > _LOCKED_CHILD_OUTPUT_LIMIT:
            return None
        exit_code = frame.get("exit_code")
        if exit_code is not None and (isinstance(exit_code, bool) or not isinstance(exit_code, int)):
            return None
        if not isinstance(frame.get("stdout_truncated"), bool):
            return None
        return {"status": frame["status"], "exit_code": exit_code,
                "stdout": raw, "stdout_truncated": frame["stdout_truncated"]}
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _locked_decode_predictions(stdout: bytes, test_count: int) -> Optional[list]:
    """Parse only the proposal's JSON predictions and reject unsafe numbers."""
    try:
        prediction_record = json.loads(stdout.decode("utf-8"))
        if (not isinstance(prediction_record, dict) or
                set(prediction_record) != {"predictions"}):
            return None
        predictions = prediction_record["predictions"]
        if not isinstance(predictions, list) or len(predictions) != test_count:
            return None
        normalized = []
        for value in predictions:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            try:
                number = float(value)
            except (OverflowError, ValueError):
                return None
            if not math.isfinite(number):
                return None
            normalized.append(number)
        return normalized
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def run_locked_container(code: str, values: Sequence[float], image_digest: str,
                         seed: int = 42, timeout: int = 15) -> Dict[str, Any]:
    """Run a locked CPU prediction experiment through a local Linux Docker engine.

    The host fixes a reproducible train/test split and sends only the training
    values, seed, test count, reviewed code, and watchdog duration to a bounded
    in-container supervisor. User code must read the JSON input and print one
    JSON object of the form ``{"predictions": [number, ...]}``. The host alone
    retains the holdout values and computes RMSE.
    """
    if not isinstance(code, str) or not code:
        raise ValueError("code must be nonempty and at most 64 KiB")
    try:
        code_bytes = code.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("code must be valid UTF-8") from exc
    if len(code_bytes) > 64 * 1024:
        raise ValueError("code must be nonempty and at most 64 KiB")
    if not isinstance(image_digest, str) or not _DIGEST.fullmatch(image_digest):
        raise ValueError("image_digest must be an immutable local sha256 image ID")
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 120:
        raise ValueError("timeout must be between 1 and 120 seconds")

    full_data = _payload(values, seed)
    normalized = json.loads(full_data.decode("utf-8"))
    numbers = normalized["values"]
    if len(numbers) > 512:
        raise ValueError("values must contain 2 to 512 finite numbers")
    indices = list(range(len(numbers)))
    random.Random(seed).shuffle(indices)
    cut = max(1, min(len(indices) - 1, int(len(indices) * 0.8)))
    train_indices, test_indices = indices[:cut], indices[cut:]
    train_values = [numbers[index] for index in train_indices]
    test_values = [numbers[index] for index in test_indices]

    code_hash = _hash(code_bytes)
    data_hash = _hash(full_data)
    request = {
        "code": code,
        "values": train_values,
        "seed": seed,
        "test_count": len(test_values),
        "watchdog_seconds": timeout,
    }
    container_data = json.dumps(request, sort_keys=True, separators=(",", ":"),
                                ensure_ascii=False, allow_nan=False).encode("utf-8")
    input_hash = _hash(container_data)
    started = _now()
    tick = time.monotonic()
    base = {
        "code_sha256": code_hash,
        "image_digest": image_digest,
        "data_sha256": data_hash,
        "container_input_sha256": input_hash,
        "train_count": len(train_values),
        "test_count": len(test_values),
    }

    def failed(status: str, error: str, exit_code: Optional[int] = None,
               environment: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return _locked_result(status=status, exit_code=exit_code, started_at=started,
                              tick=tick, error=error, environment=environment, **base)

    windows = sys.platform == "win32"
    docker = shutil.which("docker.exe" if windows else "docker")
    if docker is None:
        return failed("unavailable", "docker_not_installed")

    endpoints = _LOCKED_ENDPOINT_WINDOWS if windows else (_LOCKED_ENDPOINT_LINUX,)
    endpoint_info = None
    selected_endpoint = None
    reachable_non_linux = False
    reachable_linux_without_wsl2 = False
    try:
        with tempfile.TemporaryDirectory(prefix="easyresearch-docker-config-") as config_dir:
            for endpoint in endpoints:
                try:
                    probe = _locked_docker(
                        docker, endpoint,
                        ["info", "--format", "{{.OSType}}\t{{.KernelVersion}}\t{{.ServerVersion}}"],
                        timeout=8, config_dir=config_dir)
                except (OSError, subprocess.TimeoutExpired):
                    continue
                if probe.returncode != 0:
                    continue
                parts = probe.stdout.decode("utf-8", errors="replace").strip().split("\t", 2)
                if len(parts) != 3:
                    continue
                engine_os, kernel, engine_version = (part.strip() for part in parts)
                if engine_os.lower() != "linux":
                    reachable_non_linux = True
                    continue
                if windows and "wsl2" not in kernel.lower():
                    reachable_linux_without_wsl2 = True
                    continue
                selected_endpoint = endpoint
                endpoint_info = {
                    "host_os": platform.system(),
                    "host_arch": platform.machine(),
                    "engine_os": "linux",
                    "engine_kernel": kernel[:160],
                    "engine_version": engine_version[:80],
                    "endpoint_kind": "windows_named_pipe" if windows else "linux_unix_socket",
                }
                break

            if selected_endpoint is None:
                if reachable_linux_without_wsl2:
                    return failed("unavailable", "docker_wsl2_required")
                if reachable_non_linux:
                    return failed("unavailable", "docker_linux_engine_required")
                return failed("unavailable", "docker_daemon_unavailable")

            try:
                inspected = _locked_docker(
                    docker, selected_endpoint,
                    ["image", "inspect", "--format",
                     '{{.Id}}\t{{json (index .Config "Volumes")}}',
                     image_digest],
                    timeout=8, config_dir=config_dir)
            except (OSError, subprocess.TimeoutExpired):
                return failed("unavailable", "docker_image_unavailable", environment=endpoint_info)
            if inspected.returncode != 0:
                return failed("unavailable", "docker_image_unavailable", environment=endpoint_info)
            inspected_fields = inspected.stdout.decode("utf-8", errors="replace").strip().split("\t", 1)
            if len(inspected_fields) != 2:
                return failed("unavailable", "docker_image_unavailable", environment=endpoint_info)
            actual_image_id, volumes_text = (field.strip() for field in inspected_fields)
            if actual_image_id != image_digest:
                return failed("unavailable", "docker_image_id_mismatch", environment=endpoint_info)
            try:
                volumes = json.loads(volumes_text) if volumes_text not in {"<nil>", ""} else None
            except (TypeError, json.JSONDecodeError):
                return failed("unavailable", "docker_image_unavailable", environment=endpoint_info)
            if volumes not in (None, {}):
                return failed("unavailable", "docker_image_declares_volumes", environment=endpoint_info)

            name = "easyresearch-locked-" + uuid.uuid4().hex
            command = [
                "run", "--rm", "--name", name, "--pull", "never", "--network", "none",
                "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--runtime", "runc", "--no-healthcheck",
                "--pids-limit", "32", "--memory", "256m", "--cpus", "1",
                "--user", "65534:65534", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
                "--log-driver", "none", "-i",
                "--env", "PYTHONHASHSEED=" + str(seed),
                "--env", "CUDA_VISIBLE_DEVICES=",
                "--env", "NVIDIA_VISIBLE_DEVICES=void",
                "--env", "NVIDIA_DRIVER_CAPABILITIES=none",
                "--env", "CUDA_DEVICE_ORDER=PCI_BUS_ID",
                "--entrypoint", "python", image_digest, "-I", "-c", _LOCKED_SUPERVISOR,
            ]

            def cleanup() -> bool:
                try:
                    removed = _locked_docker(
                        docker, selected_endpoint, ["rm", "-f", name],
                        timeout=8, config_dir=config_dir)
                    return removed.returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    return False

            try:
                execution = _run(
                    [docker, "--config", config_dir, "--host", selected_endpoint, *command],
                    container_data, timeout + 8, cleanup, env=_locked_docker_env())
            except (OSError, subprocess.TimeoutExpired):
                return failed("unavailable", "docker_daemon_unavailable", environment=endpoint_info)

            if execution["status"] == "timeout":
                error = "container_timeout" if execution.get("cleanup_ok", False) else "container_cleanup_failed"
                return failed("timeout", error, execution.get("exit_code"), endpoint_info)
            if execution["status"] != "completed":
                daemon_error = _locked_error_detail(
                    execution.get("stderr", "") + execution.get("stdout", ""))
                if daemon_error:
                    return failed("unavailable", daemon_error, execution.get("exit_code"), endpoint_info)
                if execution["status"] == "unavailable":
                    return failed("unavailable", "docker_daemon_unavailable",
                                  execution.get("exit_code"), endpoint_info)
                return failed("failed", "container_failed", execution.get("exit_code"), endpoint_info)
            daemon_error = _locked_error_detail(
                execution.get("stderr", "") + execution.get("stdout", ""))
            if daemon_error:
                return failed("unavailable", daemon_error, execution.get("exit_code"), endpoint_info)
            frame = _locked_decode_frame(execution.get("stdout", ""))
            if frame is None:
                return failed("failed", "container_failed", execution.get("exit_code"), endpoint_info)
            if frame["status"] == "timeout":
                return failed("timeout", "container_timeout", frame["exit_code"], endpoint_info)
            if frame["status"] != "completed":
                return failed("failed", "container_failed", frame["exit_code"], endpoint_info)
            if frame["exit_code"] != 0:
                return failed("failed", "container_failed", frame["exit_code"], endpoint_info)
            if frame["stdout_truncated"]:
                return failed("failed", "invalid_predictions", frame["exit_code"], endpoint_info)
            predictions = _locked_decode_predictions(frame["stdout"], len(test_values))
            if predictions is None:
                return failed("failed", "invalid_predictions", execution.get("exit_code"), endpoint_info)
            errors = [expected - prediction for expected, prediction in zip(test_values, predictions)]
            if not all(math.isfinite(error_value) for error_value in errors):
                return failed("failed", "invalid_predictions", execution.get("exit_code"), endpoint_info)
            rmse = math.hypot(*errors) / math.sqrt(len(errors))
            if not math.isfinite(rmse):
                return failed("failed", "invalid_predictions", execution.get("exit_code"), endpoint_info)
            return _locked_result(status="completed", exit_code=frame["exit_code"],
                                  started_at=started, tick=tick, environment=endpoint_info,
                                  test_rmse=rmse, **base)
    except OSError:
        return failed("unavailable", "docker_daemon_unavailable")


def _json_object_bytes(value: Any, *, limit: int = 16 * 1024) -> bytes:
    """Serialize a bounded, plain JSON object for generic training input."""
    if not isinstance(value, dict):
        raise ValueError("data must be a JSON object")
    seen = set()
    nodes = 0

    def inspect(item: Any, depth: int = 0) -> None:
        nonlocal nodes
        nodes += 1
        if depth > 32 or nodes > 10000:
            raise ValueError("data exceeds the JSON structure limit")
        if isinstance(item, dict):
            identity = id(item)
            if identity in seen:
                raise ValueError("data must not contain circular references")
            seen.add(identity)
            if any(not isinstance(key, str) for key in item):
                raise ValueError("data object keys must be strings")
            for child in item.values():
                inspect(child, depth + 1)
            seen.remove(identity)
        elif isinstance(item, list):
            identity = id(item)
            if identity in seen:
                raise ValueError("data must not contain circular references")
            seen.add(identity)
            for child in item:
                inspect(child, depth + 1)
            seen.remove(identity)
        elif item is None or isinstance(item, (str, bool, int)):
            return
        elif isinstance(item, float) and math.isfinite(item):
            return
        else:
            raise ValueError("data must contain only finite JSON values")

    inspect(value)
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("data must contain only valid JSON values") from exc
    if len(encoded) > limit:
        raise ValueError(f"data must be at most {limit} UTF-8 bytes")
    return encoded


def _locked_decode_metric(stdout: bytes, metric_name: str) -> Optional[float]:
    """Parse one finite scalar from the approved named-metric stdout frame."""
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    try:
        output = json.loads(stdout.decode("utf-8"), object_pairs_hook=unique_object)
        if (not isinstance(output, dict) or set(output) != {"metrics"} or
                not isinstance(output["metrics"], dict) or
                set(output["metrics"]) != {metric_name}):
            return None
        value = output["metrics"][metric_name]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        number = float(value)
        return number if math.isfinite(number) and abs(number) <= 1e100 else None
    except (ValueError, TypeError, OverflowError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def run_locked_metric_container(code: str, data: Dict[str, Any], image_digest: str,
                                metric_name: str, seed: int = 42,
                                timeout: int = 60) -> Dict[str, Any]:
    """Run a bounded CPU training task and accept one named stdout metric.

    The immutable local image is inspected and then run through the same locked
    Linux Docker endpoint and supervised, no-mount, no-network container as the
    fixed RMSE runner. The child receives only ``{"data": ..., "seed": ...}``
    on stdin and must print ``{"metrics": {metric_name: number}}`` to stdout.
    The scalar is self-reported by the child; this runner validates its shape,
    provenance, and numeric bounds but cannot independently verify evaluation.
    """
    if not isinstance(code, str) or not code:
        raise ValueError("code must be nonempty and at most 8 KiB")
    try:
        code_bytes = code.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("code must be valid UTF-8") from exc
    if len(code_bytes) > 8 * 1024 or "\x00" in code:
        raise ValueError("code must be nonempty and at most 8 KiB")
    if not isinstance(image_digest, str) or not _DIGEST.fullmatch(image_digest):
        raise ValueError("image_digest must be an immutable local sha256 image ID")
    if (not isinstance(metric_name, str) or
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", metric_name)):
        raise ValueError("metric_name must be a short identifier")
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**32:
        raise ValueError("seed must be an integer from 0 to 2**32 - 1")
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 180:
        raise ValueError("timeout must be between 1 and 180 seconds")

    data_bytes = _json_object_bytes(data)
    normalized_data = json.loads(data_bytes.decode("utf-8"))
    code_hash = _hash(code_bytes)
    data_hash = _hash(data_bytes)
    request = {
        "task": "metric",
        "code": code,
        "data": normalized_data,
        "seed": seed,
        "metric_name": metric_name,
        "watchdog_seconds": timeout,
    }
    container_data = json.dumps(request, sort_keys=True, separators=(",", ":"),
                                ensure_ascii=False, allow_nan=False).encode("utf-8")
    input_hash = _hash(container_data)
    started = _now()
    tick = time.monotonic()
    base = {
        "code_sha256": code_hash,
        "image_digest": image_digest,
        "data_sha256": data_hash,
        "container_input_sha256": input_hash,
        "train_count": None,
        "test_count": None,
    }

    def failed(status: str, error: str, exit_code: Optional[int] = None,
               environment: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return _locked_result(status=status, exit_code=exit_code, started_at=started,
                              tick=tick, error=error, environment=environment, **base)

    windows = sys.platform == "win32"
    docker = shutil.which("docker.exe" if windows else "docker")
    if docker is None:
        return failed("unavailable", "docker_not_installed")

    endpoints = _LOCKED_ENDPOINT_WINDOWS if windows else (_LOCKED_ENDPOINT_LINUX,)
    endpoint_info = None
    selected_endpoint = None
    reachable_non_linux = False
    reachable_linux_without_wsl2 = False
    try:
        with tempfile.TemporaryDirectory(prefix="easyresearch-docker-config-") as config_dir:
            for endpoint in endpoints:
                try:
                    probe = _locked_docker(
                        docker, endpoint,
                        ["info", "--format", "{{.OSType}}\t{{.KernelVersion}}\t{{.ServerVersion}}"],
                        timeout=8, config_dir=config_dir)
                except (OSError, subprocess.TimeoutExpired):
                    continue
                if probe.returncode != 0:
                    continue
                parts = probe.stdout.decode("utf-8", errors="replace").strip().split("\t", 2)
                if len(parts) != 3:
                    continue
                engine_os, kernel, engine_version = (part.strip() for part in parts)
                if engine_os.lower() != "linux":
                    reachable_non_linux = True
                    continue
                if windows and "wsl2" not in kernel.lower():
                    reachable_linux_without_wsl2 = True
                    continue
                selected_endpoint = endpoint
                endpoint_info = {
                    "host_os": platform.system(),
                    "host_arch": platform.machine(),
                    "engine_os": "linux",
                    "engine_kernel": kernel[:160],
                    "engine_version": engine_version[:80],
                    "endpoint_kind": "windows_named_pipe" if windows else "linux_unix_socket",
                }
                break

            if selected_endpoint is None:
                if reachable_linux_without_wsl2:
                    return failed("unavailable", "docker_wsl2_required")
                if reachable_non_linux:
                    return failed("unavailable", "docker_linux_engine_required")
                return failed("unavailable", "docker_daemon_unavailable")

            try:
                inspected = _locked_docker(
                    docker, selected_endpoint,
                    ["image", "inspect", "--format",
                     '{{.Id}}\t{{json (index .Config "Volumes")}}', image_digest],
                    timeout=8, config_dir=config_dir)
            except (OSError, subprocess.TimeoutExpired):
                return failed("unavailable", "docker_image_unavailable", environment=endpoint_info)
            if inspected.returncode != 0:
                return failed("unavailable", "docker_image_unavailable", environment=endpoint_info)
            inspected_fields = inspected.stdout.decode("utf-8", errors="replace").strip().split("\t", 1)
            if len(inspected_fields) != 2:
                return failed("unavailable", "docker_image_unavailable", environment=endpoint_info)
            actual_image_id, volumes_text = (field.strip() for field in inspected_fields)
            if actual_image_id != image_digest:
                return failed("unavailable", "docker_image_id_mismatch", environment=endpoint_info)
            try:
                volumes = json.loads(volumes_text) if volumes_text not in {"<nil>", ""} else None
            except (TypeError, json.JSONDecodeError):
                return failed("unavailable", "docker_image_unavailable", environment=endpoint_info)
            if volumes not in (None, {}):
                return failed("unavailable", "docker_image_declares_volumes", environment=endpoint_info)

            name = "easyresearch-locked-" + uuid.uuid4().hex
            command = [
                "run", "--rm", "--name", name, "--pull", "never", "--network", "none",
                "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--runtime", "runc", "--no-healthcheck",
                "--pids-limit", "64", "--memory", "1024m", "--cpus", "2",
                "--user", "65534:65534", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
                "--log-driver", "none", "-i",
                "--env", "PYTHONHASHSEED=" + str(seed),
                "--env", "CUDA_VISIBLE_DEVICES=",
                "--env", "NVIDIA_VISIBLE_DEVICES=void",
                "--env", "NVIDIA_DRIVER_CAPABILITIES=none",
                "--env", "CUDA_DEVICE_ORDER=PCI_BUS_ID",
                "--entrypoint", "python", image_digest, "-I", "-c", _LOCKED_SUPERVISOR,
            ]

            def cleanup() -> bool:
                try:
                    removed = _locked_docker(
                        docker, selected_endpoint, ["rm", "-f", name],
                        timeout=8, config_dir=config_dir)
                    return removed.returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    return False

            try:
                execution = _run(
                    [docker, "--config", config_dir, "--host", selected_endpoint, *command],
                    container_data, timeout + 8, cleanup, env=_locked_docker_env())
            except (OSError, subprocess.TimeoutExpired):
                return failed("unavailable", "docker_daemon_unavailable", environment=endpoint_info)

            if execution["status"] == "timeout":
                error = "container_timeout" if execution.get("cleanup_ok", False) else "container_cleanup_failed"
                return failed("timeout", error, execution.get("exit_code"), endpoint_info)
            if execution["status"] != "completed":
                daemon_error = _locked_error_detail(execution.get("stderr", "") + execution.get("stdout", ""))
                if daemon_error:
                    return failed("unavailable", daemon_error, execution.get("exit_code"), endpoint_info)
                if execution["status"] == "unavailable":
                    return failed("unavailable", "docker_daemon_unavailable", execution.get("exit_code"), endpoint_info)
                return failed("failed", "container_failed", execution.get("exit_code"), endpoint_info)
            daemon_error = _locked_error_detail(execution.get("stderr", "") + execution.get("stdout", ""))
            if daemon_error:
                return failed("unavailable", daemon_error, execution.get("exit_code"), endpoint_info)
            frame = _locked_decode_frame(execution.get("stdout", ""))
            if frame is None:
                return failed("failed", "container_failed", execution.get("exit_code"), endpoint_info)
            if frame["status"] == "timeout":
                return failed("timeout", "container_timeout", frame["exit_code"], endpoint_info)
            if frame["status"] != "completed" or frame["exit_code"] != 0:
                return failed("failed", "container_failed", frame["exit_code"], endpoint_info)
            if frame["stdout_truncated"]:
                return failed("failed", "invalid_metric_output", frame["exit_code"], endpoint_info)
            metric_value = _locked_decode_metric(frame["stdout"], metric_name)
            if metric_value is None:
                return failed("failed", "invalid_metric_output", frame["exit_code"], endpoint_info)
            result = _locked_result(status="completed", exit_code=frame["exit_code"],
                                    started_at=started, tick=tick, environment=endpoint_info,
                                    metric_value=metric_value, **base)
            result["metric_name"] = metric_name
            return result
    except OSError:
        return failed("unavailable", "docker_daemon_unavailable")


def request_codex_proposal(prompt: str, *, user_requested: bool,
                           provider: Optional[Callable[[str], str]] = None) -> Dict[str, Any]:
    """Ask an explicitly configured provider for a proposal; never execute it.

    Provider integration, authentication, model configuration, and disclosure
    of data sent externally belong to the caller. This function does not imply
    that an installed CLI or an authenticated account is available.
    """
    if not user_requested:
        return {"status": "not_requested", "proposal": None}
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt must not be empty")
    if provider is None:
        return {"status": "unavailable", "error": "codex_provider_not_configured", "proposal": None}
    try:
        proposal = provider(prompt)
        if not isinstance(proposal, str) or not proposal.strip():
            return {"status": "failed", "error": "empty_proposal", "proposal": None}
        return {"status": "proposed", "proposal": proposal, "executed": False}
    except CodexProviderError as exc:
        return {"status": "unavailable", "error": exc.code, "proposal": None}
    except Exception:
        return {"status": "failed", "error": "codex_provider_failed", "proposal": None}


def codex_cli_proposal(prompt: str, timeout: int = 120) -> str:
    """Codex provider for explicit proposal requests, with a fail-closed check.

    Only the caller-supplied prompt and the fixed instruction are sent; callers
    must present that scope to the user. No files are attached. CLI tool flags
    must be verifiably disabled before making any model request. This relies on
    the installed CLI honestly reporting its effective features.
    """
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode("utf-8")) > 8192:
        raise ValueError("prompt must be nonempty and at most 8 KiB")
    if not 1 <= timeout <= 300:
        raise ValueError("timeout must be between 1 and 300 seconds")
    # On Windows, invoke a native executable directly, never a .cmd or .ps1
    # wrapper which the OS could interpret through a command shell.
    executable = shutil.which("codex.exe" if sys.platform == "win32" else "codex")
    if not executable:
        raise CodexProviderError("codex_unavailable")
    features = ("shell_tool", "unified_exec", "code_mode_host", "plugins", "apps", "browser_use", "computer_use", "hooks", "multi_agent")
    flags = []
    for feature in features:
        flags.extend(["--disable", feature])
    check = _run([executable] + flags + ["features", "list"], b"", 10)
    if check["status"] != "completed" or check.get("output_truncated", {}).get("stdout"):
        raise CodexProviderError("codex_unsafe_configuration")
    states = {}
    for line in check["stdout"].splitlines():
        parts = line.split()
        if len(parts) >= 3:
            states[parts[0]] = parts[-1]
    if any(states.get(feature) != "false" for feature in features):
        raise CodexProviderError("codex_unsafe_configuration")
    instruction = ("Propose a small CPU research experiment as text only. "
                   "Do not run commands, open files, use tools, or execute code. "
                   "State assumptions and provide code for later independent review.\n\n"
                   "User request:\n" + prompt)
    with tempfile.TemporaryDirectory(prefix="easyresearch-codex-") as directory:
        command = ([executable, "--ask-for-approval", "never"] + flags +
                   ["exec", "--ignore-user-config", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "--cd", directory, "-"])
        result = _run(command, instruction.encode("utf-8"), timeout)
    if result["status"] == "timeout":
        raise CodexProviderError("codex_timeout")
    if result["status"] != "completed":
        message = result.get("stderr", "").lower()
        if any(value in message for value in ("not logged in", "not authenticated", "authentication required", "unauthorized", "401")):
            raise CodexProviderError("codex_auth_required")
        raise CodexProviderError("codex_failed")
    if result.get("output_truncated", {}).get("stdout") or not result["stdout"].strip():
        raise CodexProviderError("codex_failed")
    return result["stdout"].strip()
