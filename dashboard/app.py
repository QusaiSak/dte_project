import asyncio
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles

from dashboard.queries import COMPONENTS, STEP, Influx, ms

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"
DATA_DIR = Path(os.environ.get("DATA_DIR", PROJECT_ROOT / "data" / "processed"))
MODELS_DIR = Path(os.environ.get("MODELS_DIR", PROJECT_ROOT / "data" / "models"))
POLL_SECONDS = 0.5
PING_SECONDS = 15
MAX_HOURS = 7 * 24
REPLAY_END = (datetime.fromisoformat(os.environ["REPLAY_END"]).replace(tzinfo=timezone.utc)
              if os.environ.get("REPLAY_END") else None)

influx = Influx(
    url=os.environ.get("INFLUX_URL", "http://localhost:8086"),
    token=os.environ.get("INFLUX_TOKEN", "kelmarsh-local-token"),
    org=os.environ.get("INFLUX_ORG", "kelmarsh"),
    bucket=os.environ.get("INFLUX_BUCKET", "kelmarsh"),
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    influx.close()


app = FastAPI(title="Kelmarsh wind farm twin", lifespan=lifespan)


def newest_step() -> tuple[datetime, bool]:
    step = influx.latest()["step"]
    if step is None:
        raise HTTPException(status_code=404, detail="no replayed data yet")
    if REPLAY_END and step >= REPLAY_END - STEP:
        return REPLAY_END - STEP, True
    return step, False


@app.get("/api/meta")
def meta() -> dict:
    turbines = json.loads((DATA_DIR / "turbines.json").read_text())
    params_file = MODELS_DIR / "twin.json"
    params = json.loads(params_file.read_text())["turbines"] if params_file.exists() else {}
    for turbine in turbines:
        learned = params.get(str(turbine["turbine"]), {})
        turbine["power_curve"] = learned.get("power_curve")
        turbine["models"] = {}
        for component in COMPONENTS:
            path = MODELS_DIR / f"wt{turbine['turbine']}_{component}.json"
            if path.exists():
                model = json.loads(path.read_text())
                turbine["models"][component] = {"features": model.get("features"), "train_period": model.get("train_period"),
                                                "mae": (model.get("validation") or {}).get("mae")}
    return {"turbines": turbines}


@app.get("/api/live")
def live(quiet: bool = False, limit: int = Query(100, ge=1, le=500)) -> dict:
    step, finished = newest_step()
    return {
        "step": ms(step),
        "finished": finished,
        "replay_end": ms(REPLAY_END) if REPLAY_END else None,
        "farm": influx.farm(step),
        "turbines": influx.turbines(step),
        "log": influx.log(step, limit, quiet),
    }


def model_meta(number: int) -> dict:
    found = {}
    for component in COMPONENTS:
        path = MODELS_DIR / f"wt{number}_{component}.json"
        if path.exists():
            meta = json.loads(path.read_text())
            found[component] = {k: meta.get(k) for k in ("threshold", "load_bins", "load_factors", "smooth_minutes")}
    return found


@app.get("/api/turbine/{number}")
def turbine(number: int, hours: int = Query(24, ge=1, le=MAX_HOURS)) -> dict:
    return influx.turbine(number, newest_step()[0], hours, model_meta(number))


@app.get("/api/overview")
def overview(hours: int = Query(24, ge=1, le=MAX_HOURS)) -> dict:
    return influx.overview(newest_step()[0], hours)


@app.get("/api/stream")
async def stream(request: Request) -> StreamingResponse:
    async def updates():
        seen, quiet_for = None, 0.0
        while not await request.is_disconnected():
            try:
                latest = await asyncio.to_thread(influx.latest)
            except Exception as error:
                latest = {"error": type(error).__name__}
            latest = {k: ms(v) if hasattr(v, "timestamp") else v for k, v in latest.items()}
            if latest != seen:
                seen, quiet_for = latest, 0.0
                yield f"data: {json.dumps(latest)}\n\n"
            elif quiet_for >= PING_SECONDS:
                quiet_for = 0.0
                yield ": ping\n\n"
            await asyncio.sleep(POLL_SECONDS)
            quiet_for += POLL_SECONDS

    return StreamingResponse(updates(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
