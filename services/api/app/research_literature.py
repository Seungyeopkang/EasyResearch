"""Approved external literature requests and local quote verification."""

from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from . import scholarly, storage
from .pdf_processing import locate_quote

router = APIRouter()
OPENALEX_WORKS = "https://api.openalex.org/works"


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: StrictStr = Field(min_length=1, max_length=300)
    limit: StrictInt = Field(default=10, ge=1, le=25)


class RelatedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    work_id: StrictStr = Field(min_length=1, max_length=128)
    direction: Literal["references", "cited_by"] = "references"
    limit: StrictInt = Field(default=10, ge=1, le=25)


class VerifyQuoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paper_id: StrictStr = Field(min_length=1, max_length=128)
    page: StrictInt = Field(ge=1)
    quote: StrictStr = Field(min_length=1, max_length=10000)


def _model_payload(payload: Any) -> dict:
    if isinstance(payload, BaseModel):
        return payload.model_dump()
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    return payload


def _normalize_request(action: str, payload: Any) -> dict:
    raw = _model_payload(payload)
    if action == "search_literature":
        req = SearchRequest(**raw)
        query = " ".join(req.q.split())
        if not query:
            raise ValueError("q must contain non-whitespace text")
        return {"q": query, "limit": req.limit}
    if action == "get_related":
        req = RelatedRequest(**raw)
        try:
            work_id = scholarly.normalize_openalex_work_id(req.work_id)
        except ValueError as exc:
            raise ValueError("work_id must be an OpenAlex work identifier") from exc
        return {"work_id": work_id, "direction": req.direction, "limit": req.limit}
    raise ValueError("Unsupported literature action")


def request_preview(action: str, payload: Any) -> dict:
    """Return the exact OpenAlex request destination and its normalized inputs.

    No network operation happens here. API-key authorization is attached by the
    local adapter at execution time and never appears in the preview.
    """
    params = _normalize_request(action, payload)
    if action == "search_literature":
        destination = OPENALEX_WORKS + "?" + urlencode({"search": params["q"], "per-page": params["limit"]})
    elif params["direction"] == "cited_by":
        destination = OPENALEX_WORKS + "?" + urlencode({
            "filter": "cites:" + params["work_id"], "per-page": params["limit"]})
    else:
        destination = OPENALEX_WORKS + "/{}?{}".format(
            params["work_id"], urlencode({"select": "id,referenced_works"}))
    return {"destination": destination, "payload": None, "parameters": params}


def _work_id(source_id: Any) -> str | None:
    try:
        return scholarly.normalize_openalex_work_id(source_id)
    except (AttributeError, ValueError):
        return None


def _metadata_result(item: dict) -> dict:
    identifier = _work_id(item.get("source_id"))
    if not identifier:
        raise scholarly.ScholarlyError("openalex", "invalid_response", "The service returned a record without a work identifier.")
    return {
        "id": identifier,
        "source_id": "https://openalex.org/" + identifier,
        "evidence_level": "abstract" if item.get("abstract") else "bibliographic_metadata",
        "title": item.get("title"),
        "authors": item.get("authors") or [],
        "year": item.get("year"),
        "doi": item.get("doi"),
        "url": item.get("url"),
        "abstract": item.get("abstract"),
    }


def execute(action: str, normalized_parameters: Any) -> dict:
    """Execute an already previewed request using scholarly's key, cache and budget."""
    params = _normalize_request(action, normalized_parameters)
    try:
        if action == "search_literature":
            records = scholarly.search_openalex(
                params["q"], limit=params["limit"], allow_redirects=False)
            results = [_metadata_result(item) for item in records[:params["limit"]]]
            return {"status": "ok", "provider": "openalex", "query": params["q"],
                    "count": len(results), "results": results}

        related = scholarly.related_openalex(params["work_id"], params["direction"], params["limit"])
        if params["direction"] == "references":
            results = []
            for item in related["results"]:
                identifier = _work_id(item.get("source_id"))
                if identifier:
                    results.append({"id": identifier, "source_id": "https://openalex.org/" + identifier,
                                    "evidence_level": "reference_identifier"})
        else:
            results = [_metadata_result(item) for item in related["results"]]
        return {"status": "ok", "provider": "openalex", "work_id": params["work_id"],
                "direction": params["direction"], "count": len(results), "results": results}
    except scholarly.ScholarlyError as exc:
        return {"status": "error", "provider": "openalex", "error": {"code": exc.code}}


def _quote_unavailable(paper_id: str, page: int, source_sha256: str | None = None) -> dict:
    result = {"paper_id": paper_id, "requested_page": page, "status": "unavailable",
              "fallback_used": False, "matches": []}
    if source_sha256:
        result["source_sha256"] = source_sha256
    return result


@router.post("/api/research-literature/verify-quote")
def verify_quote(payload: VerifyQuoteRequest):
    """Compare a quote with stored extracted text on the requested physical page ±1.

    Page numbers in the public contract are 1-based physical PDF pages. Response
    data contains offsets and locations only; it never echoes the quote or page text.
    """
    if not payload.quote.strip():
        raise HTTPException(422, "A quote with non-whitespace text is required.")
    with storage.transaction() as con:
        paper = con.execute(
            "SELECT file_id,page_count FROM papers WHERE id=? AND deleted_at IS NULL",
            (payload.paper_id,),
        ).fetchone()
        if not paper:
            raise HTTPException(404, "Paper not found.")
        if paper["page_count"] is not None and payload.page > paper["page_count"]:
            raise HTTPException(422, "Physical page is outside the PDF.")
        if not paper["file_id"]:
            return _quote_unavailable(payload.paper_id, payload.page)
        file_row = con.execute("SELECT sha256 FROM files WHERE id=?", (paper["file_id"],)).fetchone()
        source_sha256 = file_row["sha256"] if file_row and isinstance(file_row["sha256"], str) else None
        if not source_sha256 or not re.fullmatch(r"[a-f0-9]{64}", source_sha256):
            return _quote_unavailable(payload.paper_id, payload.page)
        first_page = max(1, payload.page - 1)
        last_page = min(payload.page + 1, paper["page_count"] or payload.page + 1)
        rows = con.execute(
            "SELECT page_index,text FROM pages WHERE paper_id=? AND page_index BETWEEN ? AND ? ORDER BY page_index",
            (payload.paper_id, first_page - 1, last_page - 1),
        ).fetchall()

    nonempty = [(row["page_index"] + 1, row["text"] or "") for row in rows if (row["text"] or "").strip()]
    if not nonempty:
        return _quote_unavailable(payload.paper_id, payload.page, source_sha256)
    requested_available = any(physical_page == payload.page for physical_page, _text in nonempty)

    candidates = []
    for physical_page, text in nonempty:
        match = locate_quote(text, payload.quote)
        for candidate in match["candidates"]:
            candidates.append({"page": physical_page, "start": candidate["start"], "end": candidate["end"],
                              **({"match_kind": candidate["match_kind"]} if candidate.get("match_kind") else {})})
    requested = [candidate for candidate in candidates if candidate["page"] == payload.page]
    if requested:
        selected = requested
        fallback_used = False
    else:
        selected = candidates
        fallback_used = True
    if len(selected) > 1:
        status = "ambiguous"
    elif not selected:
        status = "not_found" if requested_available else "unavailable"
    else:
        candidate = selected[0]
        source_text = next(text for page, text in nonempty if page == candidate["page"])
        status = "exact" if source_text[candidate["start"]:candidate["end"]] == payload.quote else "normalized"
    return {"paper_id": payload.paper_id, "requested_page": payload.page,
            "status": status, "fallback_used": fallback_used, "matches": selected,
            "source_sha256": source_sha256}
