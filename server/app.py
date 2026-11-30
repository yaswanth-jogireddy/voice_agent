"""Local control API (http://localhost:8000).

    uvicorn server.app:app --port 8000

Borrower CRUD, call start (LiveKit token + explicit AgentDispatch carrying the
full Borrower JSON), persisted call outcomes, and eval reports.
"""

from __future__ import annotations

import datetime as dt
import json
import statistics
import uuid
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from livekit import api
from pydantic import BaseModel

from core.config import EVAL_RESULTS_DIR, settings, today
from core.models import Borrower
from core.providers import load_active, resolve
from core.storage import load_borrowers, load_outcomes, read_json, save_borrowers
from server.dev_api import router as dev_router

app = FastAPI(title="Lumen Finance Voice Agent API", version="1.1")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(dev_router)


# ── health ───────────────────────────────────────────────────────────────────
@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "today": today().isoformat(),
        "config": {
            "livekit": bool(settings.livekit_url and settings.livekit_api_key and settings.livekit_api_secret),
            "sarvam": bool(settings.sarvam_api_key),
            "smallest": bool(settings.smallest_api_key),
            "gemini": bool(settings.google_api_key),
            "jev": settings.jev_enabled,
        },
        "models": {
            "llm": f"{load_active().llm_provider}/{load_active().llm_model.split('/')[-1]}",
            "tts": f"{settings.tts_model}/{settings.tts_voice_id}",
            "stt": settings.stt_model,
            "jev": settings.jev_model,
        },
    }


# ── borrowers ────────────────────────────────────────────────────────────────
class BorrowerPatch(BaseModel):
    name: Optional[str] = None
    name_hi: Optional[str] = None
    dob: Optional[str] = None
    loan_account_last4: Optional[str] = None
    registered_phone_last4: Optional[str] = None
    loan_type: Optional[str] = None
    emi_amount: Optional[int] = None
    due_date: Optional[str] = None
    days_overdue: Optional[int] = None
    preferred_language: Optional[str] = None
    simulate_link_error: Optional[str] = None
    clear_link_error: bool = False


def _days_overdue(due_date: str) -> int:
    return (today() - dt.date.fromisoformat(due_date)).days


@app.get("/api/borrowers")
def list_borrowers() -> list[dict[str, Any]]:
    return [b.model_dump() for b in load_borrowers()]


@app.post("/api/borrowers", status_code=201)
def create_borrower(payload: dict[str, Any]) -> dict[str, Any]:
    borrowers = load_borrowers()
    if not payload.get("borrower_id"):
        existing = [int(b.borrower_id.split("-")[-1]) for b in borrowers if b.borrower_id.split("-")[-1].isdigit()]
        payload["borrower_id"] = f"LUM-{(max(existing) + 1) if existing else 1001}"
    if payload.get("due_date") and payload.get("days_overdue") is None:
        payload["days_overdue"] = _days_overdue(payload["due_date"])
    try:
        borrower = Borrower.model_validate(payload)
    except Exception as e:
        raise HTTPException(422, str(e)) from e
    if any(b.borrower_id == borrower.borrower_id for b in borrowers):
        raise HTTPException(409, "borrower_id already exists")
    borrowers.append(borrower)
    save_borrowers(borrowers)
    return borrower.model_dump()


@app.put("/api/borrowers/{borrower_id}")
def update_borrower(borrower_id: str, patch: BorrowerPatch) -> dict[str, Any]:
    borrowers = load_borrowers()
    for i, b in enumerate(borrowers):
        if b.borrower_id != borrower_id:
            continue
        data = b.model_dump()
        changes = patch.model_dump(exclude_unset=True, exclude={"clear_link_error"})
        if patch.clear_link_error:
            changes["simulate_link_error"] = None
        if "due_date" in changes and changes["due_date"] and "days_overdue" not in changes:
            changes["days_overdue"] = _days_overdue(changes["due_date"])
        data.update(changes)
        try:
            updated = Borrower.model_validate(data)
        except Exception as e:
            raise HTTPException(422, str(e)) from e
        borrowers[i] = updated
        save_borrowers(borrowers)
        return updated.model_dump()
    raise HTTPException(404, "borrower not found")


@app.delete("/api/borrowers/{borrower_id}", status_code=204)
def delete_borrower(borrower_id: str) -> None:
    borrowers = load_borrowers()
    remaining = [b for b in borrowers if b.borrower_id != borrower_id]
    if len(remaining) == len(borrowers):
        raise HTTPException(404, "borrower not found")
    save_borrowers(remaining)


# ── calls ────────────────────────────────────────────────────────────────────
class StartCallRequest(BaseModel):
    borrower_id: Optional[str] = None
    borrower: Optional[dict[str, Any]] = None  # inline override (unsaved edits)
    runtime_config: Optional[dict[str, Any]] = None  # STT/TTS/LLM picks; unavailable -> .env defaults


@app.post("/api/calls/start")
async def start_call(req: StartCallRequest) -> dict[str, Any]:
    if not (settings.livekit_url and settings.livekit_api_key and settings.livekit_api_secret):
        raise HTTPException(503, "LiveKit credentials missing in .env")
    if req.borrower:
        borrower = Borrower.model_validate(req.borrower)
    else:
        borrower = next((b for b in load_borrowers() if b.borrower_id == req.borrower_id), None)
        if borrower is None:
            raise HTTPException(404, "borrower not found")

    call_id = f"call-{uuid.uuid4().hex[:10]}"
    room_name = f"lumen-{borrower.borrower_id.lower()}-{uuid.uuid4().hex[:6]}"
    identity = f"borrower-{uuid.uuid4().hex[:6]}"
    token = (
        api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
        .with_identity(identity)
        .with_name(borrower.name)
        .with_grants(api.VideoGrants(room_join=True, room=room_name, can_publish=True, can_subscribe=True, can_publish_data=True))
        .with_ttl(dt.timedelta(minutes=15))
        .to_jwt()
    )
    runtime = resolve(req.runtime_config, base=load_active())  # the Engine & Voice Config pipeline
    metadata = json.dumps(
        {"call_id": call_id, "borrower": borrower.model_dump(), "runtime_config": runtime.model_dump()}, ensure_ascii=False
    )
    async with api.LiveKitAPI(settings.livekit_url, settings.livekit_api_key, settings.livekit_api_secret) as lk:
        await lk.room.create_room(api.CreateRoomRequest(name=room_name, empty_timeout=60, max_participants=3))
        await lk.agent_dispatch.create_dispatch(
            api.CreateAgentDispatchRequest(agent_name=settings.livekit_agent_name, room=room_name, metadata=metadata)
        )
    return {
        "call_id": call_id,
        "room_name": room_name,
        "livekit_url": settings.livekit_url,
        "token": token,
        "borrower": borrower.model_dump(),
        "runtime_config": runtime.model_dump(),
    }


# ── outcomes ─────────────────────────────────────────────────────────────────
@app.get("/api/outcomes")
def list_outcomes(borrower_id: Optional[str] = None) -> dict[str, Any]:
    records = sorted(load_outcomes(), key=lambda r: r.get("timestamp", 0), reverse=True)
    if borrower_id:
        records = [r for r in records if r.get("borrower_id") == borrower_id]
    # per-turn e2e (caller stops -> Rhea's first audio) from the trace when available; older
    # calls fall back to LiveKit's per-message metric (which over-counts tool turns)
    totals = [
        x
        for r in records
        for x in (r.get("turn_e2e_ms") or [m["total_perceived_ms"] for m in r.get("latency_metrics", []) if m.get("total_perceived_ms", 0) > 0])
    ]
    stats: dict[str, Any] = {"calls": len(records), "turns": len(totals)}
    if totals:
        s = sorted(totals)
        stats["median_ms"] = round(statistics.median(s), 1)
        stats["p90_ms"] = round(s[max(0, int(round(0.9 * (len(s) - 1))))], 1)
    return {"stats": stats, "outcomes": records}


@app.get("/api/outcomes/{call_id}")
def get_outcome(call_id: str) -> dict[str, Any]:
    for r in load_outcomes():
        if r.get("call_id") == call_id:
            return r
    raise HTTPException(404, "outcome not found (the call may still be finalizing)")


# ── evals (dev only) ─────────────────────────────────────────────────────────
def _require_dev() -> None:
    from server.dev_api import require_dev

    require_dev()


@app.get("/api/evals/runs")
def list_eval_runs() -> list[dict[str, Any]]:
    _require_dev()
    runs = []
    for path in sorted(EVAL_RESULTS_DIR.glob("run_*.json"), reverse=True):
        data = read_json(path, {})
        runs.append({"run_id": data.get("run_id", path.stem), "label": data.get("label"), "created_at": data.get("created_at"), "summary": data.get("summary", {})})
    return runs


@app.get("/api/evals/overview")
def eval_overview() -> dict[str, Any]:
    """Latest result per scenario across all saved runs (as written, and all-Hindi)."""
    _require_dev()
    from evals.overview import build_overview
    from evals.scenarios import all_scenarios

    docs = [read_json(p, {}) for p in sorted(EVAL_RESULTS_DIR.glob("run_*.json"))]
    return build_overview([d for d in docs if d], [(s.id, s.title) for s in all_scenarios()])


@app.get("/api/evals/latest")
def latest_eval() -> dict[str, Any]:
    _require_dev()
    runs = sorted(EVAL_RESULTS_DIR.glob("run_*.json"), reverse=True)
    if not runs:
        raise HTTPException(404, "no eval runs yet — run `python -m evals.run_evals`")
    return read_json(runs[0], {})


@app.get("/api/evals/runs/{run_id}")
def get_eval_run(run_id: str) -> dict[str, Any]:
    _require_dev()
    path = EVAL_RESULTS_DIR / f"{run_id}.json"
    if not path.exists():
        raise HTTPException(404, "run not found")
    return read_json(path, {})
