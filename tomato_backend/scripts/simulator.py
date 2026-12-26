"""
G2 Simulator Script:
Creates 200 orders and 100 moving riders against a running Tomato Live server
(or via in-process ASGI if --in-process is passed), simulates rider pings,
order readiness, offer acceptance, and verifies zero double assignments.

Usage:
    python scripts/simulator.py --base-url http://127.0.0.1:8000
    python scripts/simulator.py --in-process
"""
import argparse
import asyncio
import hashlib
import hmac
import json
import random
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def sign_webhook(body_dict: dict, secret: str = "whsec_aiopen_r2_test") -> tuple[bytes, str]:
    raw = json.dumps(body_dict).encode("utf-8")
    t = int(time.time())
    sig_payload = f"{t}.".encode("utf-8") + raw
    v1 = hmac.new(secret.encode("utf-8"), sig_payload, hashlib.sha256).hexdigest()
    return raw, f"t={t},v1={v1}"


async def run_simulation(client: httpx.AsyncClient, num_orders: int = 200, num_riders: int = 100):
    t0 = time.perf_counter()
    print(f"Seeding {num_riders} riders, 5 restaurants, 10 customers...")
    actors = (
        await client.post(
            "/api/eval/actors",
            json={
                "riders": num_riders,
                "restaurants": 5,
                "customers": 10,
                "near": {"lat": 12.9716, "lng": 77.5946},
                "rider_capacity": 2,
            },
        )
    ).json()

    riders = actors["riders"]
    restaurants = actors["restaurants"]
    customers = actors["customers"]

    # Send initial location pings for all 100 riders
    await asyncio.gather(
        *[
            client.post(
                f"/api/riders/{r['id']}/location",
                json={
                    "lat": 12.9716 + random.uniform(-0.02, 0.02),
                    "lng": 77.5946 + random.uniform(-0.02, 0.02),
                },
                headers={"Authorization": f"Bearer {r['token']}"},
            )
            for r in riders
        ]
    )

    print(f"Creating, paying, and marking READY {num_orders} orders...")
    created_orders = []

    async def create_and_ready(idx: int):
        cust = customers[idx % len(customers)]
        rest = restaurants[idx % len(restaurants)]
        cust_hdr = {"Authorization": f"Bearer {cust['token']}"}
        rest_hdr = {"Authorization": f"Bearer {rest['token']}"}
        res = await client.post(
            "/api/orders",
            json={
                "restaurant_id": rest["id"],
                "total": 250.0,
                "delivery_lat": 12.9716 + random.uniform(-0.015, 0.015),
                "delivery_lng": 77.5946 + random.uniform(-0.015, 0.015),
            },
            headers={**cust_hdr, "Idempotency-Key": f"sim-{idx}-{int(t0)}"},
        )
        order = res.json()
        raw, sig = sign_webhook(
            {
                "id": f"sim_evt_{idx}_{int(t0)}",
                "type": "payment.succeeded",
                "data": {"order_id": order["id"], "amount": 250.0},
            }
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
        return order["id"]

    # Run in batches of 10 to avoid overwhelming free-tier single-CPU instances
    for start in range(0, num_orders, 10):
        batch = await asyncio.gather(
            *[create_and_ready(i) for i in range(start, min(start + 10, num_orders))]
        )
        created_orders.extend(batch)

    print("Simulating moving riders polling and accepting offers...")
    accepted_orders = set()
    for _tick in range(10):
        # Move riders slightly
        await asyncio.gather(
            *[
                client.post(
                    f"/api/riders/{r['id']}/location",
                    json={
                        "lat": 12.9716 + random.uniform(-0.01, 0.01),
                        "lng": 77.5946 + random.uniform(-0.01, 0.01),
                    },
                    headers={"Authorization": f"Bearer {r['token']}"},
                )
                for r in riders
            ]
        )
        # Poll offers & accept
        for r in riders:
            offers_res = await client.get(
                f"/api/riders/{r['id']}/offers",
                headers={"Authorization": f"Bearer {r['token']}"},
            )
            for off in offers_res.json().get("offers", []):
                acc = await client.post(
                    f"/api/riders/{r['id']}/offers/{off['offer_id']}/accept",
                    headers={"Authorization": f"Bearer {r['token']}"},
                )
                if acc.status_code == 200:
                    oid = acc.json()["order_id"]
                    assert oid not in accepted_orders, f"Double assignment detected for order {oid}!"
                    accepted_orders.add(oid)
        if len(accepted_orders) >= num_orders:
            break
        await asyncio.sleep(0.3)

    elapsed = time.perf_counter() - t0
    print(
        f"Simulation finished in {elapsed:.2f}s | Orders created: {len(created_orders)} | "
        f"Orders assigned cleanly (zero double assignments): {len(accepted_orders)}"
    )


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--in-process", action="store_true")
    parser.add_argument("--orders", type=int, default=200)
    parser.add_argument("--riders", type=int, default=100)
    args = parser.parse_args()

    if args.in_process:
        import os

        os.environ["RATE_LIMIT_ENABLED"] = "false"
        from app.database import Base, engine
        from app.main import app

        Base.metadata.create_all(bind=engine)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                await run_simulation(client, args.orders, args.riders)
    else:
        async with httpx.AsyncClient(base_url=args.base_url, timeout=90.0) as client:
            print(f"Warming up {args.base_url}/health...")
            await client.get("/health")
            await run_simulation(client, args.orders, args.riders)


if __name__ == "__main__":
    asyncio.run(main())
