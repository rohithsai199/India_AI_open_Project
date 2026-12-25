import json
import logging
import re
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.config import settings
from app.models import DispatchOffer, Order, OrderEvent, Restaurant, User, utcnow
from app.services.location_store import location_store
from app.services.tracking_hub import compute_order_tracking_payload

logger = logging.getLogger(__name__)


def tool_get_order_details(db: Session, order_id: int) -> Optional[Dict[str, Any]]:
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        return None
    restaurant = db.query(Restaurant).filter(Restaurant.id == order.restaurant_id).first()
    return {
        "order_id": order.id,
        "customer_id": order.customer_id,
        "restaurant_id": order.restaurant_id,
        "restaurant_name": restaurant.name if restaurant else None,
        "rider_id": order.rider_id,
        "status": order.status,
        "payment_status": order.payment_status,
        "total": float(order.total),
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "ready_at": order.ready_at.isoformat() if order.ready_at else None,
        "picked_up_at": order.picked_up_at.isoformat() if order.picked_up_at else None,
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
    }


def tool_get_rider_location_and_eta(db: Session, order_id: int) -> Dict[str, Any]:
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        return {"found": False}
    tracking = compute_order_tracking_payload(db, order, event_type="support.lookup")
    rider_online = False
    if order.rider_id is not None:
        rider_online = location_store.is_online(order.rider_id)
    return {
        "found": True,
        "rider_id": order.rider_id,
        "rider_online": rider_online,
        "rider_location": tracking.get("rider_location"),
        "distance_km": tracking.get("distance_km"),
        "eta_seconds": tracking.get("eta_seconds"),
        "eta_minutes": tracking.get("eta_minutes"),
    }


def tool_get_dispatch_history(db: Session, order_id: int) -> Dict[str, Any]:
    offers = (
        db.query(DispatchOffer)
        .filter(DispatchOffer.order_id == order_id)
        .order_by(DispatchOffer.created_at.asc())
        .all()
    )
    events = (
        db.query(OrderEvent)
        .filter(OrderEvent.order_id == order_id)
        .order_by(OrderEvent.created_at.asc())
        .all()
    )
    return {
        "offer_count": len(offers),
        "expired_offers": sum(1 for o in offers if o.status == "EXPIRED"),
        "rejected_offers": sum(1 for o in offers if o.status == "REJECTED"),
        "pending_offers": sum(1 for o in offers if o.status == "PENDING"),
        "no_rider_events": sum(1 for e in events if e.event_type == "dispatch.no_rider"),
    }


def tool_classify_delay_reason(
    order_details: Dict[str, Any],
    tracking_info: Dict[str, Any],
    dispatch_info: Dict[str, Any],
) -> str:
    status = order_details["status"]
    now = utcnow()

    if status == "DELIVERED":
        return "DELIVERED"
    if status == "CANCELLED":
        return "CANCELLED"
    if status == "PLACED":
        return "PAYMENT_PENDING"
    if status == "ACCEPTED":
        return "KITCHEN_PREP_IN_PROGRESS"
    if status == "READY":
        if order_details["rider_id"] is None:
            if dispatch_info["expired_offers"] > 0:
                return "DISPATCH_OFFER_TIMEOUT"
            if dispatch_info["no_rider_events"] > 0:
                return "DISPATCH_NO_RIDER_AVAILABLE"
            return "DISPATCH_PENDING"
        if not tracking_info.get("rider_online"):
            return "RIDER_OFFLINE"
        return "RIDER_EN_ROUTE_TO_RESTAURANT"
    if status == "PICKED_UP":
        if not tracking_info.get("rider_online"):
            return "RIDER_OFFLINE"
        picked_up_at = order_details.get("picked_up_at")
        if picked_up_at:
            from datetime import datetime

            dt = datetime.fromisoformat(picked_up_at)
            if (now - dt).total_seconds() > 1500:
                return "TRANSIT_DELAY"
        return "ON_TRACK"
    return "ON_TRACK"


def _extract_order_id(question: str, explicit_order_id: Optional[int]) -> Optional[int]:
    if explicit_order_id is not None:
        return explicit_order_id
    match = re.search(r"#?(\d+)", question)
    if match:
        return int(match.group(1))
    return None


def answer_support_question(
    db: Session,
    current_user: User,
    question: str,
    order_id: Optional[int] = None,
) -> Dict[str, Any]:
    tools_called: List[str] = []
    resolved_order_id = _extract_order_id(question, order_id)

    if resolved_order_id is None:
        return {
            "order_id": None,
            "answer": "Please provide your order ID so I can check your live order status and ETA.",
            "delay_classification": "UNKNOWN_ORDER",
            "tools_called": tools_called,
            "grounded_data": {},
        }

    tools_called.append("get_order_details")
    details = tool_get_order_details(db, resolved_order_id)
    if not details:
        return {
            "order_id": resolved_order_id,
            "answer": f"Order #{resolved_order_id} was not found in our system.",
            "delay_classification": "ORDER_NOT_FOUND",
            "tools_called": tools_called,
            "grounded_data": {},
        }

    if current_user.role == "customer" and details["customer_id"] != current_user.id:
        return {
            "order_id": resolved_order_id,
            "answer": f"You do not have permission to view details for Order #{resolved_order_id}.",
            "delay_classification": "ACCESS_DENIED",
            "tools_called": tools_called,
            "grounded_data": {},
        }

    tools_called.append("get_rider_location_and_eta")
    tracking = tool_get_rider_location_and_eta(db, resolved_order_id)

    tools_called.append("get_dispatch_history")
    dispatch_hist = tool_get_dispatch_history(db, resolved_order_id)

    tools_called.append("classify_delay_reason")
    delay_reason = tool_classify_delay_reason(details, tracking, dispatch_hist)

    grounded = {
        "order": details,
        "tracking": tracking,
        "dispatch": dispatch_hist,
        "delay_classification": delay_reason,
    }

    # Build strictly grounded response (never inventing status)
    status_str = details["status"]
    eta_min = tracking.get("eta_minutes")
    rider_id = details.get("rider_id")

    if status_str == "PLACED":
        base_answer = (
            f"Order #{resolved_order_id} is currently PLACED (payment status: {details['payment_status']}). "
            "It will move to ACCEPTED once payment succeeds."
        )
    elif status_str == "ACCEPTED":
        base_answer = (
            f"Order #{resolved_order_id} is ACCEPTED and being prepared by "
            f"{details.get('restaurant_name') or 'the restaurant'}."
            + (f" Estimated total time: {eta_min} minutes." if eta_min is not None else "")
        )
    elif status_str == "READY":
        if rider_id is None:
            reason_note = (
                "Previous rider offers timed out and we are offering it to the next nearest rider."
                if delay_reason == "DISPATCH_OFFER_TIMEOUT"
                else "We are actively matching the nearest available rider."
            )
            base_answer = f"Order #{resolved_order_id} is READY for pickup. {reason_note}"
        else:
            base_answer = (
                f"Order #{resolved_order_id} is READY and assigned to rider #{rider_id}. "
                + (
                    f"The rider is en route (ETA ~{eta_min} minutes)."
                    if eta_min is not None
                    else "Rider is heading to the restaurant."
                )
            )
    elif status_str == "PICKED_UP":
        base_answer = (
            f"Order #{resolved_order_id} has been PICKED_UP by rider #{rider_id}. "
            + (
                f"Estimated arrival in {eta_min} minutes ({tracking.get('distance_km')} km away)."
                if eta_min is not None
                else "Your rider is on the way."
            )
        )
    elif status_str == "DELIVERED":
        base_answer = f"Order #{resolved_order_id} has been DELIVERED."
    elif status_str == "CANCELLED":
        base_answer = f"Order #{resolved_order_id} was CANCELLED."
    else:
        base_answer = f"Order #{resolved_order_id} status is {status_str}."

    # Optional LLM phrasing refinement when GEMINI_API_KEY is configured
    final_answer = base_answer
    if settings.GEMINI_API_KEY:
        try:
            from google import genai

            client = genai.Client(api_key=settings.GEMINI_API_KEY)
            prompt = (
                "You are Tomato Live customer support. Answer the user's question using ONLY "
                "the verified JSON tool data below. Never invent or change any status, rider ID, "
                "or ETA. Keep it concise (2 sentences max).\n\n"
                f"Question: {question}\n"
                f"Verified Tool Data: {json.dumps(grounded)}"
            )
            resp = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=prompt,
            )
            if resp and resp.text and status_str in resp.text:
                final_answer = resp.text.strip()
        except Exception as exc:
            logger.debug(f"LLM phrasing skipped, using deterministic grounded answer: {exc}")

    return {
        "order_id": resolved_order_id,
        "answer": final_answer,
        "delay_classification": delay_reason,
        "tools_called": tools_called,
        "grounded_data": grounded,
    }
