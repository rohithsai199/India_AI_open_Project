# Tomato Live — Order Dispatch & Live Tracking Platform

Full-stack monorepo with two modules:

- **`tomato_backend/`** — FastAPI order API, Redis GEO / Haversine rider location store, async queue dispatch worker, SSE/WebSocket live tracking, signed payment webhooks, and tool-grounded AI support.
- **`tomato_frontend/`** — React + Vite dashboard for Customers (order placement, mock payment webhook trigger, live SSE rider tracking & ETA, AI support), Restaurants (accept/ready kitchen queue), and Riders (5s location pings, offer inbox, accept/pickup/deliver).

See [tomato_backend/README.md](tomato_backend/README.md) and [tomato_frontend/README.md](tomato_frontend/README.md) for setup and API details.
