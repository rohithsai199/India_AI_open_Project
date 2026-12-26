import asyncio
import json
import logging
from datetime import timedelta
from typing import Dict, Optional, Set, Tuple

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.models import DispatchOffer, Order, OrderEvent, Restaurant, Rider, utcnow
from app.services.location_store import location_store
from app.services.tracking_hub import compute_order_tracking_payload, tracking_hub
from app.utils.errors import APIError
from app.utils.geo import haversine_km

logger = logging.getLogger(__name__)


class DispatchWorker:
    """Queue-driven asynchronous dispatch worker.

    Orders entering READY status are enqueued here (never dispatched inline inside
    the HTTP request handler). Offers expire after DISPATCH_OFFER_TIMEOUT_SECONDS
    and automatically advance to the next nearest available rider.
    """

    def __init__(self) -> None:
        self._queue: Optional[asyncio.Queue[int]] = None
        self._worker_task: Optional[asyncio.Task] = None
        self._timeout_tasks: Dict[int, asyncio.Task] = {}
        self._running = False
        self._accept_lock: Optional[asyncio.Lock] = None

    def _ensure_async_primitives(self) -> None:
        if self._queue is None:
            self._queue = asyncio.Queue()
        if self._accept_lock is None:
            self._accept_lock = asyncio.Lock()

    async def start(self) -> None:
        if self._running:
            return
        self._queue = asyncio.Queue()
        self._accept_lock = asyncio.Lock()
        self._running = True
        self._worker_task = asyncio.create_task(self._run_loop(), name="tomato-dispatch-worker")
        # Recover any READY unassigned orders on startup
        with SessionLocal() as db:
            pending_orders = (
                db.query(Order.id)
                .filter(Order.status == "READY", Order.rider_id.is_(None))
                .all()
            )
            for (oid,) in pending_orders:
                await self.enqueue_order(oid)
        logger.info("DispatchWorker started")

    async def stop(self) -> None:
        self._running = False
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None
        for task in list(self._timeout_tasks.values()):
            task.cancel()
        self._timeout_tasks.clear()
        self._queue = None
        self._accept_lock = None
        logger.info("DispatchWorker stopped")

    async def enqueue_order(self, order_id: int) -> None:
        self._ensure_async_primitives()
        assert self._queue is not None
        await self._queue.put(order_id)

    async def _run_loop(self) -> None:
        assert self._queue is not None
        while self._running:
            try:
                order_id = await asyncio.wait_for(
                    self._queue.get(), timeout=settings.DISPATCH_WORKER_POLL_SECONDS
                )
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            try:
                offer_id, requeue_delay = await asyncio.to_thread(
                    self._dispatch_order_sync, order_id
                )
                if offer_id is not None:
                    timeout_task = asyncio.create_task(
                        self._expire_offer_after_timeout(
                            offer_id, order_id, settings.DISPATCH_OFFER_TIMEOUT_SECONDS
                        )
                    )
                    self._timeout_tasks[offer_id] = timeout_task
                elif requeue_delay is not None:
                    asyncio.create_task(
                        self._requeue_after_delay(order_id, delay=requeue_delay)
                    )
            except Exception as exc:
                logger.exception(f"Dispatch error for order {order_id}: {exc}")
            finally:
                self._queue.task_done()

    def _compute_surge_multiplier(self, db: Session, available_riders: int) -> float:
        ready_count = (
            db.query(Order)
            .filter(Order.status == "READY", Order.rider_id.is_(None))
            .count()
        )
        if available_riders <= 0:
            return 1.5
        ratio = ready_count / max(available_riders, 1)
        if ratio >= 2.0:
            return 1.5
        if ratio >= 1.2:
            return 1.25
        return 1.0

    def _is_batch_compatible(
        self, db: Session, rider: Rider, restaurant: Restaurant, new_order: Order
    ) -> Tuple[bool, Optional[str]]:
        """Bonus: check if a rider with 1 active order can batch a 2nd order on a nearby route."""
        if rider.active_orders == 0 or rider.active_orders >= rider.capacity:
            return False, None
        existing = (
            db.query(Order)
            .filter(
                Order.rider_id == rider.id,
                Order.status.in_(["READY", "PICKED_UP"]),
            )
            .first()
        )
        if not existing:
            return False, None
        dist_drop = haversine_km(
            existing.delivery_lat,
            existing.delivery_lng,
            new_order.delivery_lat,
            new_order.delivery_lng,
        )
        dist_rest = haversine_km(
            existing.delivery_lat,
            existing.delivery_lng,
            restaurant.lat,
            restaurant.lng,
        )
        if dist_drop <= 3.0 or dist_rest <= 3.0:
            group_id = existing.batch_group_id or f"batch-{existing.id}"
            return True, group_id
        return False, None

    def _dispatch_order_sync(self, order_id: int) -> Tuple[Optional[int], Optional[float]]:
        with SessionLocal() as db:
            order = db.query(Order).filter(Order.id == order_id).first()
            if not order or order.status != "READY" or order.rider_id is not None:
                return None, None

            # Skip if there is already an active PENDING offer for this order
            now = utcnow()
            active_offer = (
                db.query(DispatchOffer)
                .filter(
                    DispatchOffer.order_id == order_id,
                    DispatchOffer.status == "PENDING",
                    DispatchOffer.expires_at > now,
                )
                .first()
            )
            if active_offer:
                return None, None

            restaurant = (
                db.query(Restaurant).filter(Restaurant.id == order.restaurant_id).first()
            )
            if not restaurant:
                return None, None

            # Exclude riders who already got an offer for this order that expired/rejected
            tried_rider_ids: Set[int] = {
                rid
                for (rid,) in db.query(DispatchOffer.rider_id)
                .filter(
                    DispatchOffer.order_id == order_id,
                    DispatchOffer.status.in_(["REJECTED", "EXPIRED"]),
                )
                .all()
            }
            # Also exclude riders who currently have a PENDING unexpired offer on any order
            # so simultaneous READY orders fan out across all available riders.
            busy_offered_rider_ids: Set[int] = {
                rid
                for (rid,) in db.query(DispatchOffer.rider_id)
                .filter(
                    DispatchOffer.status == "PENDING",
                    DispatchOffer.expires_at > now,
                )
                .all()
            }

            nearest = location_store.find_nearest_riders(
                restaurant.lat,
                restaurant.lng,
                radius_km=settings.DISPATCH_SEARCH_RADIUS_KM,
                limit=50,
            )

            # Fallback to wider radius if none in primary radius
            if not nearest:
                nearest = location_store.find_nearest_riders(
                    restaurant.lat,
                    restaurant.lng,
                    radius_km=50.0,
                    limit=50,
                )

            # Update surge multiplier on order
            surge = self._compute_surge_multiplier(db, len(nearest))
            if order.surge_multiplier != surge:
                setattr(order, "surge_multiplier", surge)

            chosen_rider: Optional[Rider] = None
            chosen_dist: float = 0.0
            batch_group: Optional[str] = None

            # Rank candidates: prefer free riders, or batch-compatible riders with remaining capacity
            for rid, dist in nearest:
                if rid in tried_rider_ids or rid in busy_offered_rider_ids:
                    continue
                rider = db.query(Rider).filter(Rider.id == rid).first()
                if not rider or rider.active_orders >= rider.capacity:
                    continue
                # Avoid overwhelming a single rider with simultaneous pending offers if free riders exist
                if rider.active_orders == 0:
                    chosen_rider = rider
                    chosen_dist = dist
                    break
                compatible, grp = self._is_batch_compatible(db, rider, restaurant, order)
                if compatible and chosen_rider is None:
                    chosen_rider = rider
                    chosen_dist = dist
                    batch_group = grp

            if not chosen_rider:
                no_rider_count = (
                    db.query(OrderEvent)
                    .filter(
                        OrderEvent.order_id == order.id,
                        OrderEvent.event_type == "dispatch.no_rider",
                    )
                    .count()
                )
                if no_rider_count == 0:
                    db.add(
                        OrderEvent(
                            order_id=order.id,
                            event_type="dispatch.no_rider",
                            details_json=json.dumps({"tried": len(tried_rider_ids), "surge": surge}),
                        )
                    )
                    db.commit()
                return None, 10.0

            attempt_num = (
                db.query(DispatchOffer)
                .filter(DispatchOffer.order_id == order_id)
                .count()
                + 1
            )
            expires_at = now + timedelta(seconds=settings.DISPATCH_OFFER_TIMEOUT_SECONDS)
            offer = DispatchOffer(
                order_id=order.id,
                rider_id=chosen_rider.id,
                status="PENDING",
                attempt_number=attempt_num,
                distance_km=round(chosen_dist, 3),
                expires_at=expires_at,
            )
            if batch_group:
                setattr(order, "batch_group_id", batch_group)

            db.add(offer)
            db.add(
                OrderEvent(
                    order_id=order.id,
                    event_type="dispatch.offered",
                    details_json=json.dumps(
                        {
                            "offer_id": offer.id,
                            "rider_id": chosen_rider.id,
                            "distance_km": round(chosen_dist, 3),
                            "attempt": attempt_num,
                            "surge": surge,
                            "batched": bool(batch_group),
                        }
                    ),
                )
            )
            db.commit()
            db.refresh(offer)
            return offer.id, None

    async def _requeue_after_delay(self, order_id: int, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            if self._running:
                await self.enqueue_order(order_id)
        except asyncio.CancelledError:
            pass

    async def _expire_offer_after_timeout(
        self, offer_id: int, order_id: int, timeout_seconds: int
    ) -> None:
        try:
            await asyncio.sleep(timeout_seconds)
            with SessionLocal() as db:
                now = utcnow()
                res = db.execute(
                    update(DispatchOffer)
                    .where(
                        DispatchOffer.id == offer_id,
                        DispatchOffer.status == "PENDING",
                    )
                    .values(status="EXPIRED", responded_at=now)
                )
                if (getattr(res, "rowcount", 0) or 0) > 0:
                    db.add(
                        OrderEvent(
                            order_id=order_id,
                            event_type="dispatch.offer_expired",
                            details_json=json.dumps({"offer_id": offer_id}),
                        )
                    )
                    db.commit()
                    await self.enqueue_order(order_id)
                else:
                    db.rollback()
        except asyncio.CancelledError:
            pass
        finally:
            self._timeout_tasks.pop(offer_id, None)

    async def accept_offer(
        self, db: Session, rider_id: int, offer_id: int
    ) -> Dict[str, object]:
        """Atomically accept a dispatch offer.

        Guarantees:
        1. Expired or non-pending offers cannot be accepted.
        2. No rider can exceed their capacity.
        3. No order can be assigned to two riders.
        """
        self._ensure_async_primitives()
        assert self._accept_lock is not None

        async with self._accept_lock:
            now = utcnow()
            offer = (
                db.query(DispatchOffer)
                .filter(
                    DispatchOffer.id == offer_id,
                    DispatchOffer.rider_id == rider_id,
                )
                .first()
            )
            if not offer:
                raise APIError(
                    status_code=404,
                    code="OFFER_NOT_FOUND",
                    message="Dispatch offer not found for this rider",
                )
            if offer.status != "PENDING":
                raise APIError(
                    status_code=409,
                    code="OFFER_NOT_PENDING",
                    message=f"Offer is already {offer.status}",
                )
            if offer.expires_at <= now:
                setattr(offer, "status", "EXPIRED")
                setattr(offer, "responded_at", now)
                db.commit()
                await self.enqueue_order(offer.order_id)
                raise APIError(
                    status_code=410,
                    code="OFFER_EXPIRED",
                    message="Dispatch offer has expired",
                )

            # 1. Atomically claim rider capacity
            cap_res = db.execute(
                update(Rider)
                .where(Rider.id == rider_id, Rider.active_orders < Rider.capacity)
                .values(active_orders=Rider.active_orders + 1)
            )
            if (getattr(cap_res, "rowcount", 0) or 0) == 0:
                db.rollback()
                raise APIError(
                    status_code=409,
                    code="RIDER_AT_CAPACITY",
                    message="Rider has reached maximum concurrent order capacity",
                )

            # 2. Atomically assign order only if still unassigned and READY
            ord_res = db.execute(
                update(Order)
                .where(
                    Order.id == offer.order_id,
                    Order.rider_id.is_(None),
                    Order.status == "READY",
                )
                .values(rider_id=rider_id, updated_at=now)
            )
            if (getattr(ord_res, "rowcount", 0) or 0) == 0:
                db.rollback()
                raise APIError(
                    status_code=409,
                    code="ORDER_ALREADY_ASSIGNED",
                    message="Order is already assigned to another rider or no longer READY",
                )

            # 3. Mark this offer ACCEPTED and cancel any sibling pending offers
            offer_res = db.execute(
                update(DispatchOffer)
                .where(
                    DispatchOffer.id == offer_id,
                    DispatchOffer.status == "PENDING",
                )
                .values(status="ACCEPTED", responded_at=now)
            )
            if (getattr(offer_res, "rowcount", 0) or 0) == 0:
                db.rollback()
                raise APIError(
                    status_code=409,
                    code="OFFER_ALREADY_PROCESSED",
                    message="Offer was already processed",
                )

            db.execute(
                update(DispatchOffer)
                .where(
                    DispatchOffer.order_id == offer.order_id,
                    DispatchOffer.id != offer_id,
                    DispatchOffer.status == "PENDING",
                )
                .values(status="CANCELLED", responded_at=now)
            )

            db.add(
                OrderEvent(
                    order_id=offer.order_id,
                    event_type="dispatch.assigned",
                    actor_role="rider",
                    actor_id=rider_id,
                    details_json=json.dumps({"offer_id": offer_id, "rider_id": rider_id}),
                )
            )
            db.commit()

            # Cancel timeout task if still pending
            t = self._timeout_tasks.pop(offer_id, None)
            if t:
                t.cancel()

            rider = db.query(Rider).filter(Rider.id == rider_id).first()
            order = db.query(Order).filter(Order.id == offer.order_id).first()

        if order:
            payload = compute_order_tracking_payload(
                db, order, event_type="dispatch.assigned"
            )
            await tracking_hub.publish(order.id, payload)

        return {
            "offer_id": offer_id,
            "order_id": offer.order_id,
            "rider_id": rider_id,
            "status": "ACCEPTED",
            "active_orders": rider.active_orders if rider else 1,
            "capacity": rider.capacity if rider else 2,
        }


dispatch_worker = DispatchWorker()
