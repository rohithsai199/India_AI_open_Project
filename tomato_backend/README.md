# Tomato Live — Order Dispatch & Live Tracking Backend

Backend service for **Tomato Live** built with FastAPI, SQLAlchemy, Redis GEO (with in-memory spatial fallback), asynchronous queue-driven dispatch, SSE/WebSocket live tracking, signed payment webhooks, and tool-grounded AI support.

---

## Architecture

- **Order API (`app/routers/orders.py`)**: Idempotent order creation (`Idempotency-Key`), strict order state machine (`PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED` + `CANCELLED` rules), and SSE live tracking (`GET /api/orders/{id}/track`).
- **Async Dispatch Worker (`app/services/dispatch_worker.py`)**: Background `asyncio.Queue` worker started in FastAPI `lifespan` (never inside HTTP request handlers). Offers `READY` orders to the nearest available online rider, enforces a 30-second offer timeout (`DISPATCH_OFFER_TIMEOUT_SECONDS`), advances to the next rider on expiry, and supports 2-order route batching + surge-aware scoring.
- **Rider Location Store (`app/services/location_store.py`)**: High-frequency location ingestion (`POST /api/riders/{id}/location`) backed by Redis GEO (`GEOADD`/`GEOSEARCH`) with TTL presence keys (`RIDER_OFFLINE_SECONDS=60`) and a thread-safe in-memory Haversine fallback when Redis is not configured.
- **Realtime Gateway (`app/services/tracking_hub.py`, `app/main.py`)**:
  - **SSE**: `GET /api/orders/{id}/track`
  - **WebSocket**: `ws://<host>/ws/orders/{id}?token=<jwt>` (or `Authorization: Bearer <jwt>`)
  - Broadcasts `order.snapshot`, `order.status`, `dispatch.assigned`, and `rider.location` events with live distance and ETA.
- **Payment Webhook (`app/routers/payments.py`)**: Verifies `X-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>`, enforces replay tolerance (`WEBHOOK_TOLERANCE_SECONDS=300`), deduplicates by event `id`, and transitions `PLACED -> ACCEPTED` on `payment.succeeded`.
- **AI Support (`app/routers/support.py`, `app/services/support_agent.py`)**: `POST /api/support/ask` queries live DB and location tools (`get_order_details`, `get_rider_location_and_eta`, `get_dispatch_history`, `classify_delay_reason`) without inventing statuses.

---

## Setup & Running Locally

```bash
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --port 8000
```

- **OpenAPI / Swagger UI**: `http://127.0.0.1:8000/docs`
- **Health check**: `GET /health`

### Run Tests & Simulator

```bash
python -m pytest -v
python scripts/simulator.py --in-process
```

---

## Walkthrough Notes

1. **How double assignment is prevented:**
   `DispatchWorker.accept_offer` executes conditional atomic SQL updates inside a transaction:
   - `UPDATE riders SET active_orders = active_orders + 1 WHERE id = :rider_id AND active_orders < capacity`
   - `UPDATE orders SET rider_id = :rider_id WHERE id = :order_id AND rider_id IS NULL AND status = 'READY'`
   - `UPDATE dispatch_offers SET status = 'ACCEPTED' WHERE id = :offer_id AND status = 'PENDING'`
   If any condition fails (e.g. concurrent acceptance by another rider or capacity reached), the transaction rolls back and returns `409 Conflict`, guaranteeing zero double assignments and strict capacity enforcement.

2. **What happens when a rider accepts after the 30s timeout:**
   Each offer stores `expires_at = created_at + 30s` and schedules a background timeout task. On expiry, the offer is atomically marked `EXPIRED` and the order is re-enqueued for the next nearest rider. If a rider calls `/accept` after `expires_at`, the endpoint rejects it with `410 Gone` (`OFFER_EXPIRED`) or `409 Conflict` (`OFFER_NOT_PENDING`), so late acceptance can never steal an order.

3. **How location writes scale:**
   Location pings (`POST /api/riders/{id}/location`) write to Redis GEO (`GEOADD`) with a 60-second TTL presence key (`SETEX`) in `O(log N)` time, keeping nearest-rider queries (`GEOSEARCH`) fast without scanning SQL tables.
