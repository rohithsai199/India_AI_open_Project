from contextlib import asynccontextmanager
import logging
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from slowapi.errors import RateLimitExceeded

from app.config import settings
from app.database import Base, SessionLocal, engine
from app.models import Order, User
from app.routers import auth, eval as eval_router, orders, payments, riders, support
from app.services.dispatch_worker import dispatch_worker
from app.services.tracking_hub import compute_order_tracking_payload, tracking_hub
from app.utils.errors import register_exception_handlers
from app.utils.rate_limiter import limiter, rate_limit_exceeded_handler
from app.utils.security import decode_access_token

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    await dispatch_worker.start()
    try:
        yield
    finally:
        await dispatch_worker.stop()


app = FastAPI(
    title=settings.PROJECT_NAME,
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
register_exception_handlers(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(eval_router.router)
app.include_router(orders.router)
app.include_router(riders.router)
app.include_router(payments.router)
app.include_router(support.router)


@app.get("/", tags=["System"])
def root():
    return {
        "service": "Tomato Live Dispatch & Tracking API",
        "status": "ok",
        "docs": "/docs",
        "health": "/health",
    }


@app.get("/health", tags=["System"])
def health():
    return {"status": "ok", "service": "tomato-live"}


@app.websocket("/ws/orders/{order_id}")
async def track_order_websocket(websocket: WebSocket, order_id: int):
    token = websocket.query_params.get("token")
    if not token:
        auth_header = websocket.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header.split(" ", 1)[1].strip()

    if not token:
        await websocket.close(code=1008)
        return

    try:
        payload = decode_access_token(token)
        sub = payload.get("sub")
        if not sub:
            await websocket.close(code=1008)
            return
    except Exception:
        await websocket.close(code=1008)
        return

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == str(sub)).first()
        order = db.query(Order).filter(Order.id == order_id).first()
        if not user or not order:
            await websocket.close(code=1008)
            return
        if user.role == "customer" and order.customer_id != user.id:
            await websocket.close(code=1008)
            return
        initial_snapshot = compute_order_tracking_payload(
            db, order, event_type="order.snapshot"
        )

    await tracking_hub.connect_ws(order_id, websocket)
    try:
        await websocket.send_json(initial_snapshot)
        while True:
            await websocket.receive_text()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        tracking_hub.disconnect_ws(order_id, websocket)
