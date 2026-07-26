"""FastAPI backend for the mem2skills demo.

Serves a single-page UI (static/) plus a read-only JSON API over the active data
source, and a POST /api/verify that runs the *real* RLVR sandbox verifier.

Run it:
    uv run mem2skills-demo            # console script
    uv run python app.py              # equivalent
    uv run uvicorn app:app --reload   # dev with autoreload
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import data_source
import verifier_bridge
from status_map import STATUS_MAP, STAGES, VALUE_PROP

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"

app = FastAPI(title="mem2skills demo", version="0.1.0")


@app.get("/api/meta")
def meta() -> dict:
    src = data_source.get_source()
    return {
        "backend": src.kind,
        "origin": getattr(src, "origin", "unknown"),
        "value_prop": VALUE_PROP,
        "stages": STAGES,
    }


@app.get("/api/overview")
def overview() -> dict:
    return data_source.get_source().overview()


@app.get("/api/sessions")
def sessions(limit: int = 40) -> list[dict]:
    return data_source.get_source().sessions(limit=limit)


@app.get("/api/episodes")
def episodes(limit: int = 30) -> list[dict]:
    return data_source.get_source().episodes(limit=limit)


@app.get("/api/episodes/{episode_id}")
def episode_detail(episode_id: str) -> dict:
    detail = data_source.get_source().episode_detail(episode_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="episode not found")
    return detail


@app.get("/api/patterns")
def patterns(limit: int = 60) -> list[dict]:
    return data_source.get_source().patterns(limit=limit)


@app.get("/api/skills")
def skills(limit: int = 300) -> list[dict]:
    return data_source.get_source().skills(limit=limit)


@app.get("/api/skills/{skill_id}")
def skill_detail(skill_id: str) -> dict:
    detail = data_source.get_source().skill_detail(skill_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="skill not found")
    return detail


@app.get("/api/lifecycle")
def lifecycle() -> dict:
    return data_source.get_source().lifecycle()


@app.get("/api/obsidian")
def obsidian() -> dict:
    """The Obsidian vault export, built in memory by the real exporter (no writes)."""
    return data_source.get_source().obsidian_graph()


@app.get("/api/recall/info")
def recall_info() -> dict:
    """Can prompt-time recall run here? (needs schema v5 / skills_fts)."""
    return data_source.get_source().recall_info()


@app.get("/api/learning")
def learning() -> dict:
    """Continual-learning loop state: impressions, attributed outcomes, evidence."""
    return data_source.get_source().learning()


class RecallRequest(BaseModel):
    query: str
    k: int = 5


@app.post("/api/recall")
def recall(req: RecallRequest) -> dict:
    """Run the real recall_skills + render_context, read-only, over the active set.

    Free-text is safe here: recall_skills tokenizes the raw prompt itself and
    binds it as a SQL parameter, and the connection cannot write.
    """
    query = req.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="query is required")
    return data_source.get_source().recall(query, k=max(1, min(req.k, 20)))


@app.get("/api/status-map")
def status_map() -> dict:
    """The honest real-vs-placeholder capability map (from ARCHITECTURE.md)."""
    return {"stages": STAGES, "capabilities": STATUS_MAP}


@app.get("/api/verify/presets")
def verify_presets() -> list[dict]:
    return verifier_bridge.PRESETS


class VerifyRequest(BaseModel):
    preset_id: str | None = None
    skill_id: str | None = None


@app.post("/api/verify")
def verify(req: VerifyRequest) -> dict:
    """Run the real RLVR sandbox verifier on a preset or a stored skill."""
    if req.preset_id:
        return verifier_bridge.verify_preset(req.preset_id)
    if req.skill_id:
        detail = data_source.get_source().skill_detail(req.skill_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="skill not found")
        # Try to recover a concrete command from the stored allowed-tools.
        tools = detail["skill"].get("allowed_tools") or []
        command = tools[0] if tools else detail["skill"].get("skill_name", "true")
        return verifier_bridge.verify_skill_command(detail["skill"]["skill_name"], str(command))
    raise HTTPException(status_code=400, detail="provide preset_id or skill_id")


# -- static SPA -------------------------------------------------------------

@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


app.mount("/", StaticFiles(directory=STATIC), name="static")


@app.exception_handler(404)
def spa_fallback(request, exc):  # noqa: ANN001
    # API 404s stay JSON; everything else falls back to the SPA shell.
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "not found"}, status_code=404)
    return FileResponse(STATIC / "index.html")


def main() -> None:
    import uvicorn

    print("\n  mem2skills demo → http://0.0.0.0:8080\n")
    uvicorn.run(app, host="0.0.0.0", port=8080, log_level="info")


if __name__ == "__main__":
    main()
