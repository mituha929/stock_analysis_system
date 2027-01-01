"""Independent V3 strategies, AI, alerts and notifications API."""

from contextlib import asynccontextmanager
import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.ai_rules import router as ai_router
from app.api.alerts import router as alerts_router
from app.api.notifications import router as notifications_router
from app.api.rules import router as rules_router
from app.api.saved_screeners import router as strategies_router
from app.api.scheduled_screeners import router as scheduled_screeners_router
from app.api.screener import router as screener_router, scan_lock
from app.api.v3_ai_actions import router as v3_ai_actions_router
from app.api.v3_market_data import router as v3_market_data_router
from app.services.alert_observation import observe_alert
from app.services.alert_service import AlertService
from app.services.saved_screener_store import SavedScreenerStore
from app.services.scheduled_screener import ScheduledScreenerService
from app.services.screener_repository import ScreenerRepository
from app.services.v3_alert_handoff import handoff_alerts
from app.services.v3_market_data_adapter import V3CompositeStrategyStore
from app.services.v3_watchlist import read_v1_quote, read_v1_watchlist


load_dotenv()
STATIC = Path(__file__).resolve().parent / "static"
DATA = STATIC.parent.parent / "data"


@asynccontextmanager
async def lifespan(app: FastAPI):
    path = Path(os.getenv("CAPITAL_V3_STRATEGY_DB") or DATA / "v3_strategies.sqlite3")
    legacy = Path(os.getenv("CAPITAL_ALERT_DB") or DATA / "alerts.sqlite3")
    if path.resolve() == legacy.resolve() or (path.exists() and legacy.exists() and path.samefile(legacy)):
        raise RuntimeError("8001 與 8000 必須使用不同的 SQLite 檔案")
    app.state.saved_screener_store = SavedScreenerStore.standalone(path, legacy)
    app.state.v3_composite_strategy_store = V3CompositeStrategyStore(path)
    app.state.watchlist_reader = read_v1_watchlist
    alerts = AlertService(path, lambda alert: observe_alert(alert, None, alerts.clock(), quote_reader=read_v1_quote))
    handoff_alerts(path, legacy)
    app.state.alert_service = alerts
    alerts.start()
    sched = ScheduledScreenerService(
        path,
        app.state.saved_screener_store,
        scan_lock=scan_lock,
        repository_factory=ScreenerRepository,
        watchlist_reader=read_v1_watchlist,
    )
    app.state.scheduled_screener_service = sched
    sched.start()
    try:
        yield
    finally:
        await asyncio.to_thread(sched.stop)
        await asyncio.to_thread(alerts.stop)


app = FastAPI(title="V3 選股、策略與提醒", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
for router in (
    rules_router,
    screener_router,
    strategies_router,
    ai_router,
    alerts_router,
    notifications_router,
    v3_market_data_router,
    v3_ai_actions_router,
    scheduled_screeners_router,
):
    app.include_router(router)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/api/v1/health", tags=["系統"])
def health():
    return {"status": "ok", "service": "v3-strategy", "pid": os.getpid()}


@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/v3")


@app.get("/v3", include_in_schema=False, response_class=HTMLResponse)
def workspace():
    html = (STATIC / "v3.html").read_text(encoding="utf-8")
    return HTMLResponse(html.replace("<body>", '<body data-v3-mode="standalone">', 1),
                        headers={"Cache-Control": "no-cache"})


@app.get("/notifications", include_in_schema=False, response_class=HTMLResponse)
def notification_center():
    html = (STATIC / "notifications.html").read_text(encoding="utf-8")
    for path in ("/dashboard", "/data-status"):
        html = html.replace(f'href="{path}"', f'href="http://127.0.0.1:8000{path}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})
