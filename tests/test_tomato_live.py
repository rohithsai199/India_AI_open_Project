import asyncio
import hashlib
import hmac
import json
import time
from datetime import timedelta

import httpx
import pytest

from app.database import SessionLocal
from app.main import app
from app.models import DispatchOffer, utcnow
from app.services.location_store import location_store


def sign_webhook(body_dict: dict, secret: str = "whsec_aiopen_r2_test", ts: int | None = None) -> tuple[bytes, str]:
    raw = json.dumps(body_dict).encode("utf-8")
    t = ts if ts is not None else int(time.time())
    sig_payload = f"{t}.".encode("utf-8") + raw
    v1 = hmac.new(secret.encode("utf-8"), sig_payload, hashlib.sha256).hexdigest()
    return raw, f"t={t},v1={v1}"


@pytest.mark.asyncio
async def test_eval_actors_and_consistent_error_format():
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post(
                "/api/eval/actors",
                json={
                    "riders": 2,
                    "restaurants": 1,
                    "customers": 1,
                    "near": {"lat": 12.9716, "lng": 77.5946},
                    "rider_capacity": 2,
                },
            )
            assert res.status_code == 201
            data = res.json()
            assert len(data["riders"]) == 2
            assert data["riders"][0]["capacity"] == 2
            assert len(data["restaurants"]) == 1
            assert len(data["customers"]) == 1

            # Missing auth returns consistent error format
            unauth = await client.get("/api/orders/1")
            assert unauth.status_code == 401
            err = unauth.json()
            assert "error" in err
            assert "code" in err["error"]
            assert "message" in err["error"]


@pytest.mark.asyncio
async def test_order_idempotency_payment_webhook_and_state_machine():
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            actors = (
                await client.post(
                    "/api/eval/actors",
                    json={
                        "riders": 1,
                        "restaurants": 1,
                        "customers": 1,
                        "near": {"lat": 12.9716, "lng": 77.5946},
                        "rider_capacity": 2,
                    },
                )
            ).json()

            cust_hdr = {"Authorization": f"Bearer {actors['customers'][0]['token']}"}
            rest_hdr = {"Authorization": f"Bearer {actors['restaurants'][0]['token']}"}
            rest_id = actors["restaurants"][0]["id"]

            order_body = {
                "restaurant_id": rest_id,
                "items": [{"name": "Margherita", "quantity": 2, "price": 250.0}],
                "delivery_lat": 12.9800,
                "delivery_lng": 77.6000,
            }

            # Idempotent order creation
            r1 = await client.post(
                "/api/orders",
                json=order_body,
                headers={**cust_hdr, "Idempotency-Key": "idem-order-1"},
            )
            assert r1.status_code == 201
            order1 = r1.json()
            assert order1["status"] == "PLACED"
            assert order1["total"] == 500.0

            r2 = await client.post(
                "/api/orders",
                json=order_body,
                headers={**cust_hdr, "Idempotency-Key": "idem-order-1"},
            )
            assert r2.status_code == 201
            assert r2.json()["id"] == order1["id"]

            # Different payload with same Idempotency-Key -> 409
            r_conflict = await client.post(
                "/api/orders",
                json={**order_body, "delivery_lat": 12.99},
                headers={**cust_hdr, "Idempotency-Key": "idem-order-1"},
            )
            assert r_conflict.status_code == 409

            # Cannot accept order before payment succeeds
            r_unpaid = await client.post(
                f"/api/orders/{order1['id']}/status",
                json={"status": "ACCEPTED"},
                headers=rest_hdr,
            )
            assert r_unpaid.status_code == 402

            # Forged webhook rejected
            wh_body = {
                "id": "evt_1",
                "type": "payment.succeeded",
                "data": {"order_id": order1["id"], "amount": 500.0},
            }
            raw, bad_sig = sign_webhook(wh_body, secret="wrong_secret")
            r_forged = await client.post(
                "/api/payments/webhook",
                content=raw,
                headers={"X-Signature": bad_sig, "Content-Type": "application/json"},
            )
            assert r_forged.status_code == 401

            # Expired timestamp webhook rejected
            raw, old_sig = sign_webhook(wh_body, ts=int(time.time()) - 1000)
            r_old = await client.post(
                "/api/payments/webhook",
                content=raw,
                headers={"X-Signature": old_sig, "Content-Type": "application/json"},
            )
            assert r_old.status_code == 401

            # Valid payment webhook -> ACCEPTED & idempotent replay
            raw, good_sig = sign_webhook(wh_body)
            r_wh = await client.post(
                "/api/payments/webhook",
                content=raw,
                headers={"X-Signature": good_sig, "Content-Type": "application/json"},
            )
            assert r_wh.status_code == 200
            assert r_wh.json()["status"] == "ACCEPTED"

            r_wh_replay = await client.post(
                "/api/payments/webhook",
                content=raw,
                headers={"X-Signature": good_sig, "Content-Type": "application/json"},
            )
            assert r_wh_replay.status_code == 200
            assert r_wh_replay.json()["idempotent_replay"] is True

            # Illegal transition ACCEPTED -> DELIVERED rejected
            r_illegal = await client.post(
                f"/api/orders/{order1['id']}/status",
                json={"status": "DELIVERED"},
                headers=rest_hdr,
            )
            assert r_illegal.status_code == 409


@pytest.mark.asyncio
async def test_rider_offline_after_60s_and_dispatch_offer_timeout_fallback():
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            actors = (
                await client.post(
                    "/api/eval/actors",
                    json={
                        "riders": 2,
                        "restaurants": 1,
                        "customers": 1,
                        "near": {"lat": 12.9716, "lng": 77.5946},
                        "rider_capacity": 2,
                    },
                )
            ).json()

            r1_id, r1_tok = actors["riders"][0]["id"], actors["riders"][0]["token"]
            r2_id, r2_tok = actors["riders"][1]["id"], actors["riders"][1]["token"]
            rest_id = actors["restaurants"][0]["id"]
            rest_hdr = {"Authorization": f"Bearer {actors['restaurants'][0]['token']}"}
            cust_hdr = {"Authorization": f"Bearer {actors['customers'][0]['token']}"}

            # Rider 1 is closer, Rider 2 is slightly farther
            await client.post(
                f"/api/riders/{r1_id}/location",
                json={"lat": 12.9717, "lng": 77.5947},
                headers={"Authorization": f"Bearer {r1_tok}"},
            )
            await client.post(
                f"/api/riders/{r2_id}/location",
                json={"lat": 12.9750, "lng": 77.5980},
                headers={"Authorization": f"Bearer {r2_tok}"},
            )

            # Create & pay order -> READY
            order = (
                await client.post(
                    "/api/orders",
                    json={"restaurant_id": rest_id, "total": 200.0},
                    headers={**cust_hdr, "Idempotency-Key": "timeout-order-1"},
                )
            ).json()
            raw, sig = sign_webhook(
                {"id": "evt_to_1", "type": "payment.succeeded", "data": {"order_id": order["id"], "amount": 200.0}}
            )
            await client.post(
                "/api/payments/webhook",
                content=raw,
                headers={"X-Signature": sig, "Content-Type": "application/json"},
            )
            await client.post(
                f"/api/orders/{order['id']}/status",
                json={"status": "READY"},
                headers=rest_hdr,
            )

            # Wait briefly for worker to offer to nearest rider (Rider 1)
            await asyncio.sleep(0.4)
            offers_r1 = (
                await client.get(
                    f"/api/riders/{r1_id}/offers",
                    headers={"Authorization": f"Bearer {r1_tok}"},
                )
            ).json()["offers"]
            assert len(offers_r1) == 1
            offer1_id = offers_r1[0]["offer_id"]

            # Wait for 2s test timeout to expire Rider 1's offer and move to Rider 2
            await asyncio.sleep(2.3)

            # Late accept by Rider 1 must fail!
            late_res = await client.post(
                f"/api/riders/{r1_id}/offers/{offer1_id}/accept",
                headers={"Authorization": f"Bearer {r1_tok}"},
            )
            assert late_res.status_code in (409, 410)

            # Rider 2 should now have the offer
            offers_r2 = (
                await client.get(
                    f"/api/riders/{r2_id}/offers",
                    headers={"Authorization": f"Bearer {r2_tok}"},
                )
            ).json()["offers"]
            assert len(offers_r2) == 1

            # Verify 60s silence marks rider offline
            with location_store._lock:
                lat, lng, ts = location_store._locations[r1_id]
                location_store._locations[r1_id] = (lat, lng, ts - timedelta(seconds=65))
            assert location_store.is_online(r1_id) is False


@pytest.mark.asyncio
async def test_concurrent_dispatch_races_no_double_assignment_and_capacity_limit():
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            actors = (
                await client.post(
                    "/api/eval/actors",
                    json={
                        "riders": 2,
                        "restaurants": 1,
                        "customers": 1,
                        "near": {"lat": 12.9716, "lng": 77.5946},
                        "rider_capacity": 1,
                    },
                )
            ).json()

            r1_id, r1_tok = actors["riders"][0]["id"], actors["riders"][0]["token"]
            r2_id, r2_tok = actors["riders"][1]["id"], actors["riders"][1]["token"]
            rest_id = actors["restaurants"][0]["id"]
            rest_hdr = {"Authorization": f"Bearer {actors['restaurants'][0]['token']}"}
            cust_hdr = {"Authorization": f"Bearer {actors['customers'][0]['token']}"}

            # Create 2 orders and mark READY
            order_ids = []
            for idx in range(2):
                o = (
                    await client.post(
                        "/api/orders",
                        json={"restaurant_id": rest_id, "total": 150.0},
                        headers={**cust_hdr, "Idempotency-Key": f"race-ord-{idx}"},
                    )
                ).json()
                raw, sig = sign_webhook(
                    {"id": f"evt_race_{idx}", "type": "payment.succeeded", "data": {"order_id": o["id"], "amount": 150.0}}
                )
                await client.post(
                    "/api/payments/webhook",
                    content=raw,
                    headers={"X-Signature": sig, "Content-Type": "application/json"},
                )
                await client.post(
                    f"/api/orders/{o['id']}/status",
                    json={"status": "READY"},
                    headers=rest_hdr,
                )
                order_ids.append(o["id"])

            # Create two simultaneous PENDING offers for order_ids[0] to both riders to simulate a race
            with SessionLocal() as db:
                exp = utcnow() + timedelta(seconds=30)
                o1 = DispatchOffer(order_id=order_ids[0], rider_id=r1_id, status="PENDING", expires_at=exp)
                o2 = DispatchOffer(order_id=order_ids[0], rider_id=r2_id, status="PENDING", expires_at=exp)
                db.add_all([o1, o2])
                db.commit()
                db.refresh(o1)
                db.refresh(o2)
                off1_id, off2_id = o1.id, o2.id

            # Race both riders accepting the same order concurrently
            res1, res2 = await asyncio.gather(
                client.post(
                    f"/api/riders/{r1_id}/offers/{off1_id}/accept",
                    headers={"Authorization": f"Bearer {r1_tok}"},
                ),
                client.post(
                    f"/api/riders/{r2_id}/offers/{off2_id}/accept",
                    headers={"Authorization": f"Bearer {r2_tok}"},
                ),
            )
            codes = sorted([res1.status_code, res2.status_code])
            assert codes == [200, 409]

            winner_id = r1_id if res1.status_code == 200 else r2_id
            winner_tok = r1_tok if res1.status_code == 200 else r2_tok

            # Winner has capacity=1; trying to accept a 2nd order must be rejected
            with SessionLocal() as db:
                exp = utcnow() + timedelta(seconds=30)
                o_cap = DispatchOffer(order_id=order_ids[1], rider_id=winner_id, status="PENDING", expires_at=exp)
                db.add(o_cap)
                db.commit()
                db.refresh(o_cap)
                cap_off_id = o_cap.id

            cap_res = await client.post(
                f"/api/riders/{winner_id}/offers/{cap_off_id}/accept",
                headers={"Authorization": f"Bearer {winner_tok}"},
            )
            assert cap_res.status_code == 409


@pytest.mark.asyncio
async def test_live_tracking_sse_and_ai_support():
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            actors = (
                await client.post(
                    "/api/eval/actors",
                    json={
                        "riders": 1,
                        "restaurants": 1,
                        "customers": 1,
                        "near": {"lat": 12.9716, "lng": 77.5946},
                        "rider_capacity": 2,
                    },
                )
            ).json()

            cust_hdr = {"Authorization": f"Bearer {actors['customers'][0]['token']}"}
            rest_id = actors["restaurants"][0]["id"]

            order = (
                await client.post(
                    "/api/orders",
                    json={"restaurant_id": rest_id, "total": 300.0},
                    headers={**cust_hdr, "Idempotency-Key": "track-ord-1"},
                )
            ).json()

            # AI Support grounded check
            sup_res = await client.post(
                "/api/support/ask",
                json={"order_id": order["id"], "question": "where is my order?"},
                headers=cust_hdr,
            )
            assert sup_res.status_code == 200
            sup_data = sup_res.json()
            assert "PLACED" in sup_data["answer"]
            assert sup_data["delay_classification"] == "PAYMENT_PENDING"
            assert "get_order_details" in sup_data["tools_called"]

            # SSE tracking stream returns initial snapshot
            async with client.stream(
                "GET",
                f"/api/orders/{order['id']}/track?once=true",
                headers=cust_hdr,
            ) as sse_res:
                assert sse_res.status_code == 200
                async for line in sse_res.aiter_lines():
                    if line.startswith("data:"):
                        payload = json.loads(line.removeprefix("data:").strip())
                        assert payload["order_id"] == order["id"]
                        assert payload["status"] == "PLACED"
                        assert payload["eta_seconds"] is not None
                        break
