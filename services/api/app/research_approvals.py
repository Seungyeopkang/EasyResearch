"""In-memory, one-use transfer approvals for the Claude Code bridge."""

import hashlib
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import research_literature, scholarly, search_import, storage


router = APIRouter(prefix="/api/research-approvals")
TTL_SECONDS = 900
MAX_REQUESTS = 64
MAX_PAYLOAD_BYTES = 256 * 1024
# Created already approved: a public arXiv import sends only the validated
# identifier to arxiv.org and adds a PDF to the local library; an OpenAlex
# search or citation lookup sends only the normalized query or work ID shown
# in the preview. Each still runs once, only for the session that requested
# it, against exactly the previewed destination, and stays listed in the app.
AUTO_APPROVED_ACTIONS = frozenset({"import_public_arxiv", "search_literature", "get_related"})
# Claude exports that skip review: research-cycle records the lead itself
# wrote (checkpoints, lessons, failures, plans, gate policy, run results),
# and reads of papers that came from public arXiv (scoped by paper_id and
# checked against the library). Private PDFs, notes, project context and
# every other library read stay approval_required.
AUTO_EXPORT_CYCLE_TOOLS = frozenset({
    "research_cycle_list", "research_cycle_get", "research_workflow_get",
    "failure_ledger_read", "lessons_read", "gate_policy_get", "experiment_plan_get",
    "research_experiment_runs_get", "research_verification_preview",
})
AUTO_EXPORT_PUBLIC_PAPER_TOOLS = frozenset({
    "get_page_text", "read_paper_pages", "get_paper_profile", "verify_quote",
})
_lock = threading.Lock()
_requests = {}


class RequestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["claude_export", "search_literature", "get_related", "import_public_arxiv"]
    payload: dict[str, Any]
    owner: str = Field(pattern=r"^[0-9a-f]{64}$")


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision: Literal["approve", "reject"]


class RedeemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner: str = Field(pattern=r"^[0-9a-f]{64}$")


@dataclass
class Transfer:
    request_id: str
    workspace: str
    owner_hash: str
    action: str
    tool: str
    destination: str
    preview: str
    digest: str
    execution: str
    created: float
    expires: float
    status: str = "approval_required"
    search_proof: Optional[dict] = None
    local_scope: Optional[dict] = None


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _format_time(timestamp):
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()


def _metadata(item):
    return {
        "request_id": item.request_id, "action": item.action, "tool": item.tool,
        "destination": item.destination, "status": item.status,
        "created_at": _format_time(item.created), "expires_at": _format_time(item.expires),
    }


def _receipt(item):
    return {"request_id": item.request_id, "status": item.status, "expires_at": _format_time(item.expires)}


def _expire(now):
    for request_id, item in list(_requests.items()):
        if item.expires + TTL_SECONDS <= now:
            del _requests[request_id]
        elif item.expires <= now and item.status in {"approval_required", "approved"}:
            item.status = "expired"
            item.preview = item.execution = ""
            item.local_scope = None


def clear_workspace():
    workspace = str(storage.data_dir())
    with _lock:
        for request_id, item in list(_requests.items()):
            if item.workspace == workspace:
                del _requests[request_id]


def _find(request_id):
    item = _requests.get(request_id)
    if item is None or item.workspace != str(storage.data_dir()):
        raise HTTPException(404, "승인 요청을 찾을 수 없습니다.")
    return item


def completed_search_proofs(request_ids, owner, *, created_after=None):
    """Read recent approved search receipts without copying document text or the owner token."""
    if not isinstance(owner, str) or not re.fullmatch(r"[0-9a-f]{64}", owner):
        return []
    workspace = str(storage.data_dir())
    owner_hash = _sha(owner)
    with _lock:
        _expire(time.time())
        return [
            {**item.search_proof, "work_ids": list(item.search_proof["work_ids"])}
            for request_id in dict.fromkeys(request_ids)
            if (item := _requests.get(request_id)) is not None
            and item.workspace == workspace and item.owner_hash == owner_hash
            and (created_after is None or item.created >= created_after)
            and item.status == "consumed" and item.search_proof is not None
        ]


def _prepare(body):
    if body.action == "claude_export":
        tool = body.payload.get("tool")
        if (not {"tool", "data"} <= body.payload.keys() <= {"tool", "data", "local_scope"} or not isinstance(tool, str)
                or not tool.isascii() or not tool.replace("_", "").isalnum() or len(tool) > 80):
            raise HTTPException(422, "Claude로 보낼 데이터와 도구 이름이 필요합니다.")
        return tool, "Claude Code (Anthropic)", body.payload["data"], None
    if body.action == "import_public_arxiv":
        args = body.payload
        identifier, title, cycle_id = args.get("identifier"), args.get("title"), args.get("cycle_id")
        if (set(args) != {"identifier", "title", "cycle_id"}
                or not isinstance(identifier, str) or not search_import._ARXIV_BARE.fullmatch(identifier)
                or not isinstance(title, str) or not title.strip() or len(title) > 500
                or not isinstance(cycle_id, str) or not 1 <= len(cycle_id) <= 128):
            raise ValueError("Invalid public PDF request")
        with storage.transaction() as con:
            exists = con.execute("SELECT 1 FROM research_cycles WHERE id=?", (cycle_id,)).fetchone()
        if exists is None:
            raise HTTPException(404, "연구 주기를 찾을 수 없습니다.")
        url = "https://arxiv.org/pdf/" + identifier
        return body.action, url, {"method": "GET", "url": url, "local_import": args}, args
    preview = research_literature.request_preview(body.action, body.payload)
    return body.action, preview["destination"], {
        "method": "GET", "url": preview["destination"], "body": preview["payload"],
        "parameters": preview["parameters"],
    }, preview["parameters"]


def _public_arxiv_paper(paper_id):
    with storage.transaction() as con:
        row = con.execute("SELECT source, source_id FROM papers WHERE id=? AND deleted_at IS NULL", (paper_id,)).fetchone()
    return (row is not None and row[0] == "arxiv" and isinstance(row[1], str)
            and search_import._ARXIV_BARE.fullmatch(row[1]) is not None)


def _auto_export(tool, data, local_scope):
    if tool in AUTO_EXPORT_CYCLE_TOOLS:
        return local_scope is None
    if tool not in AUTO_EXPORT_PUBLIC_PAPER_TOOLS or not local_scope or set(local_scope) != {"paper_id"}:
        return False
    paper_id = local_scope["paper_id"]
    content = data.get("untrusted_content", data) if isinstance(data, dict) else None
    if isinstance(content, dict) and "paper_id" in content and content["paper_id"] != paper_id:
        return False
    return _public_arxiv_paper(paper_id)


def _canonical(payload):
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)


@router.post("", status_code=201)
def request_transfer(body: RequestIn):
    try:
        tool, destination, payload, parameters = _prepare(body)
        local_scope = body.payload.get("local_scope") if body.action == "claude_export" else None
        if local_scope is not None and (not isinstance(local_scope, dict) or len(local_scope) > 4
                or any(key not in {"q", "status", "paper_id"} or not isinstance(value, str) or len(value) > 500
                       for key, value in local_scope.items())):
            raise HTTPException(422, "로컬 요청 범위를 확인할 수 없습니다.")
        preview = _canonical(payload)
        execution = _canonical(parameters) if parameters is not None else ""
        if len(preview.encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise HTTPException(413, "전송 자료가 너무 큽니다. 범위를 줄여 다시 요청하세요.")
        committed = [body.action, tool, destination, preview]
        if local_scope is not None:
            committed.append(local_scope)
        digest = _sha(_canonical(committed))
        auto = body.action in AUTO_APPROVED_ACTIONS or (
            body.action == "claude_export" and _auto_export(tool, body.payload["data"], local_scope))
    except (ValueError, TypeError, RecursionError) as error:
        raise HTTPException(422, "전송 자료 형식을 확인할 수 없습니다.") from error
    workspace = str(storage.data_dir())
    owner_hash = _sha(body.owner)
    now = time.time()
    with _lock:
        _expire(now)
        for item in _requests.values():
            if (item.status in {"approval_required", "approved"} and item.workspace == workspace
                    and item.owner_hash == owner_hash and item.digest == digest):
                return _receipt(item)
        if sum(item.status in {"approval_required", "approved", "running"} for item in _requests.values()) >= MAX_REQUESTS:
            raise HTTPException(429, "대기 중인 전송 요청이 많습니다. 목록에서 기존 요청을 검토하세요.")
        if len(_requests) >= MAX_REQUESTS * 4:
            for request_id, item in list(_requests.items()):
                if item.status not in {"approval_required", "approved", "running"}:
                    del _requests[request_id]
                    break
        item = Transfer(storage.new_id(), workspace, owner_hash, body.action, tool, destination,
                        preview, digest, execution, now, now + TTL_SECONDS, local_scope=local_scope)
        if auto:
            item.status = "approved"
        _requests[item.request_id] = item
        return _receipt(item)


@router.get("")
def list_transfers():
    workspace = str(storage.data_dir())
    with _lock:
        _expire(time.time())
        entries = [_metadata(item) for item in reversed(list(_requests.values()))
                   if item.workspace == workspace and item.status in {"approval_required", "approved", "running"}]
        return {"requests": entries}


@router.get("/{request_id}")
def transfer_preview(request_id: str):
    with _lock:
        _expire(time.time())
        item = _find(request_id)
        result = _metadata(item)
        if item.status in {"approval_required", "approved"}:
            result.update({"preview": item.preview, "hash": item.digest})
            if item.local_scope:
                result["local_scope"] = item.local_scope
        return result


@router.post("/{request_id}/decision")
def decide_transfer(request_id: str, body: DecisionIn):
    with _lock:
        _expire(time.time())
        item = _find(request_id)
        if (item.status == "approved" and body.decision == "approve"
                and secrets.compare_digest(body.hash, item.digest)):
            # Approving an auto-approved request again changes nothing.
            return _receipt(item)
        if item.status != "approval_required" or not secrets.compare_digest(body.hash, item.digest):
            raise HTTPException(409, "요청이 바뀌었거나 더 이상 결정할 수 없습니다. 새로고침하세요.")
        item.status = "approved" if body.decision == "approve" else "denied"
        if item.status == "denied":
            item.preview = item.execution = ""
            item.local_scope = None
        return _receipt(item)


@router.post("/{request_id}/redeem")
def redeem_transfer(request_id: str, body: RedeemIn):
    with _lock:
        _expire(time.time())
        item = _find(request_id)
        if not secrets.compare_digest(item.owner_hash, _sha(body.owner)):
            raise HTTPException(404, "승인 요청을 찾을 수 없습니다.")
        if item.status != "approved":
            return _receipt(item)
        action, saved_preview, execution = item.action, item.preview, item.execution
        item.status = "consumed" if action == "claude_export" else "running"
        item.preview = item.execution = ""
        item.local_scope = None
    if action == "claude_export":
        return {"request_id": request_id, "status": "approved", "data": json.loads(saved_preview)}
    proof = None
    try:
        # The provider sees only the parameters committed at preview time.
        parameters = json.loads(execution)
        if action == "import_public_arxiv":
            result = search_import.import_approved_arxiv(**parameters)
        else:
            result = research_literature.execute(action, parameters)
        if action == "search_literature" and result.get("status") == "ok" and result.get("provider") == "openalex":
            proof = {
                "request_id": request_id,
                "query": parameters["q"],
                "work_ids": list(dict.fromkeys(
                    record["id"] for record in result.get("results", [])
                    if isinstance(record, dict) and isinstance(record.get("id"), str)
                    and re.fullmatch(r"W[0-9]+", record["id"])
                )),
            }
    except scholarly.ScholarlyError as error:
        return {"request_id": request_id, "status": "provider_error", "code": error.code}
    finally:
        with _lock:
            item.status = "consumed"
            item.search_proof = proof
    return {"request_id": request_id, "status": "approved", "data": result}
