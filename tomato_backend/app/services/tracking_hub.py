import asyncio
import json
import logging
from typing import Any, Dict, Optional, Set

from fastapi import WebSocket
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Order, Restaurant, Rider, utcnow
from app.services.location_store import location_store
from app.utils.geo import estimate_eta_seconds, haversine_km

logger = logging.getLogger(__name__)


def compute_order_tracking_payload(
    db: Session,
    order: Order,
    event_type: str = "order.snapshot",
) -> Dict[str, Any]:
    """Compute live order status, rider coordinates, and dynamic ETA."""
    restaurant = db.query(Restaurant).filter(Restaurant.id == order.restaurant_id).first()
    rider = db.query(Rider).filter(Rider.id == order.rider_id).first() if order.rider_id else None

    rider_lat: Optional[float] = None
    rider_lng: Optional[float] = None
    rider_online = False

    if rider is not None:
        loc = location_store.get_location(rider.id)
        if loc:
            rider_lat, rider_lng, _, rider_online = loc
        elif rider.lat is not None and rider.lng is not None:
            rider_lat, rider_lng = rider.lat, rider.lng

    distance_km: Optional[float] = None
    eta_seconds: Optional[int] = None

    if order.status == "DELIVERED":
        distance_km = 0.0
        eta_seconds = 0
    elif order.status == "CANCELLED":
        distance_km = None
        eta_seconds = None
    elif order.status == "PICKED_UP" and rider_lat is not None and rider_lng is not None:
        distance_km = round(
            haversine_km(rider_lat, rider_lng, order.delivery_lat, order.delivery_lng),
            3,
        )
        eta_seconds = estimate_eta_seconds(distance_km, settings.RIDER_AVG_SPEED_KMH)
    elif restaurant is not None:
        rest_to_cust = haversine_km(
            restaurant.lat, restaurant.lng, order.delivery_lat, order.delivery_lng
        )
        if rider_lat is not None and rider_lng is not None:
            rider_to_rest = haversine_km(rider_lat, rider_lng, restaurant.lat, restaurant.lng)
            distance_km = round(rider_to_rest + rest_to_cust, 3)
            prep_buffer = 180 if order.status in ("PLACED", "ACCEPTED") else 0
            eta_seconds = estimate_eta_seconds(
                distance_km, settings.RIDER_AVG_SPEED_KMH, prep_buffer_seconds=prep_buffer
            )
        else:
            distance_km = round(rest_to_cust, 3)
            prep_buffer = 300 if order.status in ("PLACED", "ACCEPTED") else 120
            eta_seconds = estimate_eta_seconds(
                distance_km, settings.RIDER_AVG_SPEED_KMH, prep_buffer_seconds=prep_buffer
            )

    return {
        "event": event_type,
        "order_id": order.id,
        "status": order.status,
        "payment_status": order.payment_status,
        "rider_id": order.rider_id,
        "rider_location": (
            {"lat": rider_lat, "lng": rider_lng, "online": rider_online}
            if rider_lat is not None and rider_lng is not None
            else None
        ),
        "delivery_location": {"lat": order.delivery_lat, "lng": order.delivery_lng},
        "distance_km": distance_km,
        "eta_seconds": eta_seconds,
        "eta_minutes": round(eta_seconds / 60, 1) if eta_seconds is not None else None,
        "timestamp": utcnow().isoformat() + "Z",
    }


class TrackingHub:
    """Manages SSE queues and WebSocket subscribers per order_id."""

    def __init__(self) -> None:
        self._sse_subscribers: Dict[int, Set[asyncio.Queue]] = {}
        self._ws_subscribers: Dict[int, Set[WebSocket]] = {}

    def subscribe_sse(self, order_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._sse_subscribers.setdefault(order_id, set()).add(q)
        return q

    def unsubscribe_sse(self, order_id: int, q: asyncio.Queue) -> None:
        subs = self._sse_subscribers.get(order_id)
        if subs:
            subs.discard(q)
            if not subs:
                self._sse_subscribers.pop(order_id, None)

    async def connect_ws(self, order_id: int, websocket: WebSocket) -> None:
        await websocket.accept()
        self._ws_subscribers.setdefault(order_id, set()).add(websocket)

    def disconnect_ws(self, order_id: int, websocket: WebSocket) -> None:
        subs = self._ws_subscribers.get(order_id)
        if subs:
            subs.discard(websocket)
            if not subs:
                self._ws_subscribers.pop(order_id, None)

    async def publish(self, order_id: int, payload: Dict[str, Any]) -> None:
        # Push to SSE queues
        for q in list(self._sse_subscribers.get(order_id, ())):
            try:
                if q.full():
                    q.get_nowait()
                q.put_nowait(payload)
            except Exception:
                pass

        # Push to WebSocket clients
        dead_ws = []
        serialized = json.dumps(payload)
        for ws in list(self._ws_subscribers.get(order_id, ())):
            try:
                await ws.send_text(serialized)
            except Exception:
                dead_ws.append(ws)
        for ws in dead_ws:
            self.disconnect_ws(order_id, ws)


tracking_hub = TrackingHub()
