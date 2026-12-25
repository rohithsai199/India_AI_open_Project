from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user
from app.models import DispatchOffer, Order, Rider, User, utcnow
from app.schemas import (
    AcceptOfferResponse,
    OfferItem,
    RiderLocationRequest,
    RiderLocationResponse,
    RiderOffersResponse,
)
from app.services.dispatch_worker import dispatch_worker
from app.services.location_store import location_store
from app.services.tracking_hub import compute_order_tracking_payload, tracking_hub
from app.utils.errors import APIError
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/api/riders", tags=["Riders & Dispatch"])


def _authorize_rider(current_user: User, rider_id: int, db: Session) -> Rider:
    rider = db.query(Rider).filter(Rider.id == rider_id).first()
    if not rider:
        raise APIError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="RIDER_NOT_FOUND",
            message=f"Rider {rider_id} not found",
        )
    if current_user.role != "admin" and rider.user_id != current_user.id:
        raise APIError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="You cannot act on behalf of another rider",
        )
    return rider


@router.post("/{rider_id}/location", response_model=RiderLocationResponse)
@limiter.limit("600/minute")
async def update_rider_location(
    request: Request,
    rider_id: int,
    payload: RiderLocationRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rider = _authorize_rider(current_user, rider_id, db)

    now = location_store.update_location(rider.id, payload.lat, payload.lng)
    # Debounce cold SQL checkpoint (every 15s) so high-frequency 5s pings scale on Redis GEO / memory
    if (
        rider.last_seen_at is None
        or (now - rider.last_seen_at).total_seconds() >= 15
    ):
        rider.lat = payload.lat
        rider.lng = payload.lng
        rider.last_seen_at = now
        db.commit()

    # Broadcast updated location and ETA to any live tracking subscribers of active orders
    active_orders = (
        db.query(Order)
        .filter(
            Order.rider_id == rider.id,
            Order.status.in_(["READY", "PICKED_UP"]),
        )
        .all()
    )
    for order in active_orders:
        tracking_payload = compute_order_tracking_payload(
            db, order, event_type="rider.location"
        )
        await tracking_hub.publish(order.id, tracking_payload)

    return RiderLocationResponse(
        rider_id=rider.id,
        lat=payload.lat,
        lng=payload.lng,
        online=True,
        active_orders=rider.active_orders,
        capacity=rider.capacity,
    )


@router.get("/{rider_id}/offers", response_model=RiderOffersResponse)
def get_rider_offers(
    rider_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _authorize_rider(current_user, rider_id, db)
    now = utcnow()
    offers = (
        db.query(DispatchOffer)
        .filter(
            DispatchOffer.rider_id == rider_id,
            DispatchOffer.status == "PENDING",
            DispatchOffer.expires_at > now,
        )
        .order_by(DispatchOffer.created_at.desc())
        .all()
    )
    return RiderOffersResponse(
        offers=[
            OfferItem(
                offer_id=o.id,
                order_id=o.order_id,
                status=o.status,
                distance_km=o.distance_km,
                expires_at=o.expires_at,
            )
            for o in offers
        ]
    )


@router.post("/{rider_id}/offers/{offer_id}/accept", response_model=AcceptOfferResponse)
async def accept_rider_offer(
    rider_id: int,
    offer_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _authorize_rider(current_user, rider_id, db)
    result = await dispatch_worker.accept_offer(db, rider_id=rider_id, offer_id=offer_id)
    return AcceptOfferResponse(**result)
