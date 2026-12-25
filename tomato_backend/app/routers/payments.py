import hashlib
import hmac
import json
import time
from fastapi import APIRouter, Depends, Header, Request, status
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import Order, OrderEvent, WebhookEvent, utcnow
from app.schemas import PaymentWebhookRequest
from app.services.tracking_hub import compute_order_tracking_payload, tracking_hub
from app.utils.errors import APIError

router = APIRouter(prefix="/api/payments", tags=["Payments"])


def _verify_webhook_signature(raw_body: bytes, signature_header: str | None) -> int:
    if not signature_header:
        raise APIError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="MISSING_SIGNATURE",
            message="Missing X-Signature header",
        )

    parts: dict[str, str] = {}
    for item in signature_header.split(","):
        if "=" in item:
            k, v = item.strip().split("=", 1)
            parts[k.strip()] = v.strip()

    t_str = parts.get("t")
    v1 = parts.get("v1")
    if not t_str or not v1 or not t_str.isdigit():
        raise APIError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="INVALID_SIGNATURE_FORMAT",
            message="X-Signature must follow format: t=<unix>,v1=<hex>",
        )

    timestamp = int(t_str)
    now_unix = int(time.time())
    if abs(now_unix - timestamp) > settings.WEBHOOK_TOLERANCE_SECONDS:
        raise APIError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="WEBHOOK_TIMESTAMP_EXPIRED",
            message="Webhook timestamp is outside the allowed tolerance window",
        )

    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    expected_sig = hmac.new(
        settings.PAYMENT_WEBHOOK_SECRET.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected_sig, v1.lower()):
        raise APIError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="INVALID_SIGNATURE",
            message="Webhook HMAC signature verification failed",
        )

    return timestamp


@router.post("/webhook")
async def payment_webhook(
    request: Request,
    x_signature: str | None = Header(default=None, alias="X-Signature"),
    db: Session = Depends(get_db),
):
    raw_body = await request.body()
    _verify_webhook_signature(raw_body, x_signature)

    try:
        payload_dict = json.loads(raw_body.decode("utf-8"))
        payload = PaymentWebhookRequest(**payload_dict)
    except Exception as exc:
        raise APIError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_WEBHOOK_PAYLOAD",
            message=f"Invalid webhook JSON payload: {exc}",
        )

    # Idempotency check on webhook event ID
    existing = db.query(WebhookEvent).filter(WebhookEvent.event_id == payload.id).first()
    if existing:
        return {
            "received": True,
            "idempotent_replay": True,
            "event_id": payload.id,
            "order_id": existing.order_id,
        }

    order = db.query(Order).filter(Order.id == payload.data.order_id).first()
    if not order:
        raise APIError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="ORDER_NOT_FOUND",
            message=f"Order {payload.data.order_id} not found",
        )

    if payload.type == "payment.succeeded":
        if (
            payload.data.amount is not None
            and abs(float(order.total) - float(payload.data.amount)) > 0.01
        ):
            raise APIError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="PAYMENT_AMOUNT_MISMATCH",
                message="Paid amount does not match order total",
            )

        order.payment_status = "SUCCEEDED"
        from_status = order.status
        if order.status == "PLACED":
            order.status = "ACCEPTED"
            order.updated_at = utcnow()
            db.add(
                OrderEvent(
                    order_id=order.id,
                    event_type="order.status.changed",
                    from_status=from_status,
                    to_status="ACCEPTED",
                    actor_role="payment_webhook",
                    details_json=json.dumps({"event_id": payload.id}),
                )
            )
    elif payload.type == "payment.failed":
        order.payment_status = "FAILED"
        db.add(
            OrderEvent(
                order_id=order.id,
                event_type="payment.failed",
                actor_role="payment_webhook",
                details_json=json.dumps({"event_id": payload.id}),
            )
        )

    db.add(
        WebhookEvent(
            event_id=payload.id,
            event_type=payload.type,
            order_id=order.id,
            payload_json=raw_body.decode("utf-8"),
        )
    )
    db.commit()
    db.refresh(order)

    tracking_payload = compute_order_tracking_payload(
        db, order, event_type="payment.webhook"
    )
    await tracking_hub.publish(order.id, tracking_payload)

    return {
        "received": True,
        "idempotent_replay": False,
        "event_id": payload.id,
        "order_id": order.id,
        "status": order.status,
        "payment_status": order.payment_status,
    }
