import asyncio
import hashlib
import json
from decimal import Decimal
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user
from app.models import (
    DispatchOffer,
    IdempotencyRecord,
    Order,
    OrderEvent,
    Restaurant,
    Rider,
    User,
    utcnow,
)
from app.schemas import CreateOrderRequest, OrderResponse, OrderStatusRequest
from app.services.dispatch_worker import dispatch_worker
from app.services.tracking_hub import compute_order_tracking_payload, tracking_hub
from app.utils.errors import APIError
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/api/orders", tags=["Orders"])

LEGAL_TRANSITIONS: dict[str, set[str]] = {
    "PLACED": {"ACCEPTED", "CANCELLED"},
    "ACCEPTED": {"READY", "CANCELLED"},
    "READY": {"PICKED_UP", "CANCELLED"},
    "PICKED_UP": {"DELIVERED"},
    "DELIVERED": set(),
    "CANCELLED": set(),
}


def _serialize_order(db: Session, order: Order) -> Dict[str, Any]:
    tracking = compute_order_tracking_payload(db, order)
    return {
        "id": order.id,
        "customer_id": order.customer_id,
        "restaurant_id": order.restaurant_id,
        "rider_id": order.rider_id,
        "status": order.status,
        "payment_status": order.payment_status,
        "total": float(order.total),
        "items": json.loads(order.items_json or "[]"),
        "delivery_lat": order.delivery_lat,
        "delivery_lng": order.delivery_lng,
        "delivery_address": order.delivery_address,
        "surge_multiplier": order.surge_multiplier,
        "batch_group_id": order.batch_group_id,
        "eta_seconds": tracking.get("eta_seconds"),
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "updated_at": order.updated_at.isoformat() if order.updated_at else None,
    }


def _authorize_order_access(user: User, order: Order, db: Session) -> None:
    if user.role == "admin":
        return
    if user.role == "customer" and order.customer_id == user.id:
        return
    if user.role == "restaurant":
        rest = db.query(Restaurant).filter(Restaurant.user_id == user.id).first()
        if rest and order.restaurant_id == rest.id:
            return
    if user.role == "rider":
        rider = db.query(Rider).filter(Rider.user_id == user.id).first()
        if rider and order.rider_id == rider.id:
            return
    raise APIError(
        status_code=status.HTTP_403_FORBIDDEN,
        code="ORDER_ACCESS_DENIED",
        message="You do not have access to this order",
    )


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit("120/minute")
def create_order(
    request: Request,
    response: Response,
    payload: CreateOrderRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if current_user.role not in ("customer", "admin"):
        raise APIError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="Only customers or admins can place orders",
        )

    if not idempotency_key or not idempotency_key.strip():
        raise APIError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="MISSING_IDEMPOTENCY_KEY",
            message="Idempotency-Key header is required",
        )

    idem_key = idempotency_key.strip()
    req_hash = hashlib.sha256(
        payload.model_dump_json().encode("utf-8")
    ).hexdigest()

    existing_idem = (
        db.query(IdempotencyRecord)
        .filter(
            IdempotencyRecord.actor_id == current_user.id,
            IdempotencyRecord.idempotency_key == idem_key,
        )
        .first()
    )
    if existing_idem:
        if existing_idem.request_hash != req_hash:
            raise APIError(
                status_code=status.HTTP_409_CONFLICT,
                code="IDEMPOTENCY_CONFLICT",
                message="Idempotency-Key already used with a different request payload",
            )
        response.status_code = existing_idem.response_status
        return json.loads(existing_idem.response_body)

    restaurant = (
        db.query(Restaurant).filter(Restaurant.id == payload.restaurant_id).first()
    )
    if not restaurant:
        raise APIError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="RESTAURANT_NOT_FOUND",
            message=f"Restaurant {payload.restaurant_id} not found",
        )

    if payload.total is not None:
        computed_total = payload.total
    elif payload.items:
        computed_total = sum(
            (item.price * item.quantity for item in payload.items),
            Decimal("0.00"),
        )
    else:
        computed_total = Decimal("100.00")

    items_serialized = json.dumps(
        [
            {"name": i.name, "quantity": i.quantity, "price": float(i.price)}
            for i in payload.items
        ]
    )

    order = Order(
        customer_id=current_user.id,
        restaurant_id=restaurant.id,
        status="PLACED",
        payment_status="PENDING",
        total=computed_total,
        items_json=items_serialized,
        delivery_lat=payload.delivery_lat,
        delivery_lng=payload.delivery_lng,
        delivery_address=payload.delivery_address,
    )
    db.add(order)
    db.flush()

    db.add(
        OrderEvent(
            order_id=order.id,
            event_type="order.placed",
            to_status="PLACED",
            actor_role=current_user.role,
            actor_id=current_user.id,
        )
    )

    serialized = _serialize_order(db, order)
    db.add(
        IdempotencyRecord(
            actor_id=current_user.id,
            idempotency_key=idem_key,
            request_hash=req_hash,
            response_status=status.HTTP_201_CREATED,
            response_body=json.dumps(serialized),
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing_idem = (
            db.query(IdempotencyRecord)
            .filter(
                IdempotencyRecord.actor_id == current_user.id,
                IdempotencyRecord.idempotency_key == idem_key,
            )
            .first()
        )
        if existing_idem:
            if existing_idem.request_hash != req_hash:
                raise APIError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="IDEMPOTENCY_CONFLICT",
                    message="Idempotency-Key already used with a different request payload",
                )
            response.status_code = existing_idem.response_status
            return json.loads(existing_idem.response_body)
        raise

    return serialized


@router.get("/{order_id}", response_model=OrderResponse)
def get_order(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise APIError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="ORDER_NOT_FOUND",
            message=f"Order {order_id} not found",
        )
    _authorize_order_access(current_user, order, db)
    return _serialize_order(db, order)


@router.post("/{order_id}/status", response_model=OrderResponse)
async def update_order_status(
    order_id: int,
    payload: OrderStatusRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise APIError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="ORDER_NOT_FOUND",
            message=f"Order {order_id} not found",
        )
    _authorize_order_access(current_user, order, db)

    target = payload.status
    current = order.status

    if target == current:
        return _serialize_order(db, order)

    if target not in LEGAL_TRANSITIONS.get(current, set()):
        raise APIError(
            status_code=status.HTTP_409_CONFLICT,
            code="ILLEGAL_STATE_TRANSITION",
            message=f"Cannot transition order from {current} to {target}",
        )

    if target == "ACCEPTED" and order.payment_status != "SUCCEEDED":
        raise APIError(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            code="PAYMENT_REQUIRED",
            message="Order cannot be accepted before payment succeeds",
        )

    if target in ("ACCEPTED", "READY") and current_user.role not in ("restaurant", "admin"):
        raise APIError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message=f"Only restaurant or admin can mark order {target}",
        )

    if target in ("PICKED_UP", "DELIVERED") and current_user.role not in ("rider", "admin"):
        raise APIError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message=f"Only assigned rider or admin can mark order {target}",
        )

    if target == "PICKED_UP" and order.rider_id is None:
        raise APIError(
            status_code=status.HTTP_409_CONFLICT,
            code="RIDER_NOT_ASSIGNED",
            message="Order cannot be marked PICKED_UP before a rider is assigned",
        )

    now = utcnow()
    order.status = target
    order.updated_at = now

    if target == "READY":
        order.ready_at = now
    elif target == "PICKED_UP":
        order.picked_up_at = now
    elif target == "DELIVERED":
        order.delivered_at = now

    if target in ("DELIVERED", "CANCELLED"):
        if order.rider_id is not None:
            db.execute(
                update(Rider)
                .where(Rider.id == order.rider_id, Rider.active_orders > 0)
                .values(active_orders=Rider.active_orders - 1)
            )
        if target == "CANCELLED":
            db.execute(
                update(DispatchOffer)
                .where(
                    DispatchOffer.order_id == order.id,
                    DispatchOffer.status == "PENDING",
                )
                .values(status="CANCELLED", responded_at=now)
            )

    db.add(
        OrderEvent(
            order_id=order.id,
            event_type="order.status.changed",
            from_status=current,
            to_status=target,
            actor_role=current_user.role,
            actor_id=current_user.id,
        )
    )
    db.commit()
    db.refresh(order)

    if target == "READY":
        await dispatch_worker.enqueue_order(order.id)

    tracking_payload = compute_order_tracking_payload(
        db, order, event_type="order.status"
    )
    await tracking_hub.publish(order.id, tracking_payload)

    return _serialize_order(db, order)


@router.get("/{order_id}/track")
async def track_order_sse(
    order_id: int,
    request: Request,
    once: bool = False,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise APIError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="ORDER_NOT_FOUND",
            message=f"Order {order_id} not found",
        )
    _authorize_order_access(current_user, order, db)

    initial_snapshot = compute_order_tracking_payload(
        db, order, event_type="order.snapshot"
    )

    async def event_generator():
        q = tracking_hub.subscribe_sse(order_id)
        try:
            yield f"event: {initial_snapshot['event']}\ndata: {json.dumps(initial_snapshot)}\n\n"
            if once:
                return
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(q.get(), timeout=1.0)
                    if event is None:
                        break
                    ev_name = event.get("event", "order.update")
                    yield f"event: {ev_name}\ndata: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    # Keepalive comment so proxies/clients stay connected
                    yield ": keepalive\n\n"
        finally:
            tracking_hub.unsubscribe_sse(order_id, q)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
