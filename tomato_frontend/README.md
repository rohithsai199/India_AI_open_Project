# Tomato Live Frontend

React + Vite portal for **Tomato Live** (`tomato_backend`).

## Features
- **One-Click Demo Actors**: Seeds Customer, Restaurant, and Rider accounts via `POST /api/eval/actors`.
- **Customer Portal**: Idempotent order creation (`Idempotency-Key`), signed mock payment webhook (`X-Signature`), real-time SSE tracking (`GET /api/orders/:id/track`) with live ETA, and grounded AI support (`POST /api/support/ask`).
- **Restaurant Console**: Mark orders `READY` (`POST /api/orders/:id/status`) to trigger async dispatch.
- **Rider Console**: 5-second location ping loop (`POST /api/riders/:id/location`), offer inbox (`GET /api/riders/:id/offers`), offer acceptance, and `PICKED_UP` / `DELIVERED` transitions.

## Run Locally

```bash
npm install
npm run dev
```
