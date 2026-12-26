import { useEffect, useRef, useState } from "react";
import {
  Bike,
  Bot,
  CheckCircle2,
  CreditCard,
  MapPin,
  Navigation,
  RefreshCw,
  ShoppingBag,
  Store,
  Zap,
} from "lucide-react";
import api, {
  API_BASE_URL,
  authHeader,
  signWebhookPayload,
} from "./services/api";

const ORDER_STEPS = ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED"];

export default function App() {
  const [roleTab, setRoleTab] = useState("customer");
  const [actors, setActors] = useState(null);
  const [statusMsg, setStatusMsg] = useState("");

  // Customer state
  const [idemKey, setIdemKey] = useState(() => `ord-${Date.now()}`);
  const [itemName, setItemName] = useState("Margherita Pizza");
  const [itemPrice, setItemPrice] = useState(299);
  const [activeOrder, setActiveOrder] = useState(null);
  const [trackingData, setTrackingData] = useState(null);
  const [trackingEvents, setTrackingEvents] = useState([]);
  const sseRef = useRef(null);

  // AI Support state
  const [supportQuestion, setSupportQuestion] = useState("where is my order?");
  const [supportReply, setSupportReply] = useState(null);

  // Rider state
  const [selectedRiderIdx, setSelectedRiderIdx] = useState(0);
  const [riderLat, setRiderLat] = useState(12.9718);
  const [riderLng, setRiderLng] = useState(77.5948);
  const [autoPing, setAutoPing] = useState(false);
  const [riderOffers, setRiderOffers] = useState([]);

  async function spawnActors() {
    try {
      const res = await api.post("/api/eval/actors", {
        riders: 2,
        restaurants: 1,
        customers: 1,
        near: { lat: 12.9716, lng: 77.5946 },
        rider_capacity: 2,
      });
      setActors(res.data);
      setStatusMsg(
        `Spawned Customer #${res.data.customers[0].id}, Restaurant #${res.data.restaurants[0].id}, and ${res.data.riders.length} Riders.`
      );
    } catch (err) {
      setStatusMsg(err.response?.data?.error?.message || err.message);
    }
  }

  async function placeOrder() {
    if (!actors) return;
    try {
      const cust = actors.customers[0];
      const rest = actors.restaurants[0];
      const res = await api.post(
        "/api/orders",
        {
          restaurant_id: rest.id,
          items: [{ name: itemName, quantity: 1, price: Number(itemPrice) }],
          delivery_lat: 12.978,
          delivery_lng: 77.601,
          delivery_address: "100 MG Road, Bengaluru",
        },
        {
          headers: {
            ...authHeader(cust.token),
            "Idempotency-Key": idemKey,
          },
        }
      );
      setActiveOrder(res.data);
      setStatusMsg(`Order #${res.data.id} (${res.data.status}) — Key: ${idemKey}`);
    } catch (err) {
      setStatusMsg(err.response?.data?.error?.message || err.message);
    }
  }

  async function simulatePaymentWebhook() {
    if (!activeOrder) return;
    try {
      const body = {
        id: `evt_${activeOrder.id}_${Date.now()}`,
        type: "payment.succeeded",
        data: { order_id: activeOrder.id, amount: activeOrder.total },
      };
      const { raw, signature } = await signWebhookPayload(body);
      const res = await api.post("/api/payments/webhook", raw, {
        headers: {
          "Content-Type": "application/json",
          "X-Signature": signature,
        },
      });
      setActiveOrder((prev) =>
        prev ? { ...prev, status: res.data.status, payment_status: res.data.payment_status } : prev
      );
      setStatusMsg(`Payment webhook verified! Order #${activeOrder.id} -> ${res.data.status}`);
    } catch (err) {
      setStatusMsg(err.response?.data?.error?.message || err.message);
    }
  }

  function startSSETracking() {
    if (!activeOrder || !actors) return;
    if (sseRef.current) sseRef.current.close();
    const token = actors.customers[0].token;
    const url = `${API_BASE_URL}/api/orders/${activeOrder.id}/track?token=${encodeURIComponent(token)}`;
    const es = new EventSource(url);
    sseRef.current = es;

    const handleEvent = (e) => {
      try {
        const parsed = JSON.parse(e.data);
        setTrackingData(parsed);
        setActiveOrder((prev) =>
          prev ? { ...prev, status: parsed.status, rider_id: parsed.rider_id } : prev
        );
        setTrackingEvents((prev) => [parsed, ...prev].slice(0, 15));
      } catch {
        // ignore keepalive
      }
    };

    ["order.snapshot", "order.status", "dispatch.assigned", "rider.location", "payment.webhook"].forEach(
      (ev) => es.addEventListener(ev, handleEvent)
    );
    es.onmessage = handleEvent;
    setStatusMsg(`Subscribed to live SSE tracking for Order #${activeOrder.id}`);
  }

  useEffect(() => {
    return () => {
      if (sseRef.current) sseRef.current.close();
    };
  }, []);

  async function askSupport() {
    if (!actors) return;
    try {
      const cust = actors.customers[0];
      const res = await api.post(
        "/api/support/ask",
        { order_id: activeOrder?.id || null, question: supportQuestion },
        { headers: authHeader(cust.token) }
      );
      setSupportReply(res.data);
    } catch (err) {
      setStatusMsg(err.response?.data?.error?.message || err.message);
    }
  }

  async function transitionOrder(newStatus, asRole = "restaurant") {
    if (!activeOrder || !actors) return;
    try {
      const token =
        asRole === "restaurant"
          ? actors.restaurants[0].token
          : actors.riders[selectedRiderIdx].token;
      const res = await api.post(
        `/api/orders/${activeOrder.id}/status`,
        { status: newStatus },
        { headers: authHeader(token) }
      );
      setActiveOrder(res.data);
      setStatusMsg(`Order #${res.data.id} transitioned to ${res.data.status}`);
    } catch (err) {
      setStatusMsg(err.response?.data?.error?.message || err.message);
    }
  }

  async function pingRiderLocation(latVal = riderLat, lngVal = riderLng) {
    if (!actors) return;
    try {
      const rider = actors.riders[selectedRiderIdx];
      await api.post(
        `/api/riders/${rider.id}/location`,
        { lat: Number(latVal), lng: Number(lngVal) },
        { headers: authHeader(rider.token) }
      );
      setStatusMsg(`Rider #${rider.id} pinged (${Number(latVal).toFixed(4)}, ${Number(lngVal).toFixed(4)})`);
    } catch (err) {
      setStatusMsg(err.response?.data?.error?.message || err.message);
    }
  }

  useEffect(() => {
    if (!autoPing || !actors) return;
    const id = setInterval(() => {
      setRiderLat((prev) => {
        const nextLat = +(prev + 0.0006).toFixed(6);
        setRiderLng((prevLng) => {
          const nextLng = +(prevLng + 0.0006).toFixed(6);
          pingRiderLocation(nextLat, nextLng);
          return nextLng;
        });
        return nextLat;
      });
    }, 5000);
    return () => clearInterval(id);
  }, [autoPing, actors, selectedRiderIdx]);

  async function fetchRiderOffers() {
    if (!actors) return;
    try {
      const allOffers = [];
      for (let i = 0; i < actors.riders.length; i++) {
        const r = actors.riders[i];
        const res = await api.get(`/api/riders/${r.id}/offers`, {
          headers: authHeader(r.token),
        });
        for (const off of res.data.offers || []) {
          allOffers.push({ ...off, rider_id: r.id, rider_idx: i });
        }
      }
      setRiderOffers(allOffers);
      setStatusMsg(
        allOffers.length > 0
          ? `Found ${allOffers.length} pending offer(s)`
          : "No pending offers right now (mark an order READY first)"
      );
    } catch (err) {
      setStatusMsg(err.response?.data?.error?.message || err.message);
    }
  }

  async function acceptOffer(offer) {
    if (!actors) return;
    try {
      const idx = typeof offer.rider_idx === "number" ? offer.rider_idx : selectedRiderIdx;
      const rider = actors.riders[idx] || actors.riders[0];
      setSelectedRiderIdx(idx);
      const res = await api.post(
        `/api/riders/${rider.id}/offers/${offer.offer_id}/accept`,
        {},
        { headers: authHeader(rider.token) }
      );
      setStatusMsg(`Rider #${rider.id} accepted Offer #${offer.offer_id} for Order #${res.data.order_id}`);
      fetchRiderOffers();
    } catch (err) {
      setStatusMsg(err.response?.data?.error?.message || err.message);
    }
  }

  const currentStepIdx = activeOrder ? ORDER_STEPS.indexOf(activeOrder.status) : -1;

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-dot" />
          Tomato Live — Dispatch & Tracking
        </div>
        <div className="tabs">
          <button
            className={`tab-btn ${roleTab === "customer" ? "active" : ""}`}
            onClick={() => setRoleTab("customer")}
          >
            Customer
          </button>
          <button
            className={`tab-btn ${roleTab === "restaurant" ? "active" : ""}`}
            onClick={() => setRoleTab("restaurant")}
          >
            Restaurant
          </button>
          <button
            className={`tab-btn ${roleTab === "rider" ? "active" : ""}`}
            onClick={() => setRoleTab("rider")}
          >
            Rider
          </button>
          <button className="primary" onClick={spawnActors}>
            <Zap size={16} /> Spawn Demo Actors
          </button>
        </div>
      </header>

      {statusMsg && (
        <div className="card" style={{ marginBottom: 16, padding: "10px 14px" }}>
          <span className="badge ok">STATUS</span>{" "}
          <span style={{ marginLeft: 8, fontSize: "0.9rem" }}>{statusMsg}</span>
        </div>
      )}

      {!actors && (
        <div className="card" style={{ marginBottom: 16 }}>
          <p className="muted" style={{ margin: 0 }}>
            Click <strong>Spawn Demo Actors</strong> in the top bar to provision a Customer,
            Restaurant, and 2 Riders via <code>POST /api/eval/actors</code>.
          </p>
        </div>
      )}

      {roleTab === "customer" && (
        <div className="grid">
          <div className="card">
            <h2>
              <ShoppingBag size={18} /> Place Order (Idempotent)
            </h2>
            <div className="row">
              <input
                value={itemName}
                onChange={(e) => setItemName(e.target.value)}
                placeholder="Item name"
              />
              <input
                type="number"
                value={itemPrice}
                onChange={(e) => setItemPrice(e.target.value)}
                placeholder="Price"
              />
            </div>
            <div className="row">
              <input
                value={idemKey}
                onChange={(e) => setIdemKey(e.target.value)}
                placeholder="Idempotency-Key"
              />
              <button
                className="outline"
                onClick={() => setIdemKey(`ord-${Date.now()}`)}
              >
                New Key
              </button>
            </div>
            <div className="row">
              <button className="primary" disabled={!actors} onClick={placeOrder}>
                Place Order
              </button>
              <button
                className="secondary"
                disabled={!activeOrder}
                onClick={simulatePaymentWebhook}
              >
                <CreditCard size={16} /> Pay (Signed Webhook)
              </button>
            </div>
            {activeOrder && (
              <div style={{ marginTop: 10 }}>
                <div>
                  <strong>Order #{activeOrder.id}</strong> —{" "}
                  <span className="badge ok">{activeOrder.status}</span>{" "}
                  <span className="badge">{activeOrder.payment_status}</span>
                </div>
                <div className="timeline">
                  {ORDER_STEPS.map((st, idx) => (
                    <div
                      key={st}
                      className={`step ${
                        idx < currentStepIdx
                          ? "done"
                          : idx === currentStepIdx
                          ? "active"
                          : ""
                      }`}
                    >
                      {st}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>

          <div className="card">
            <h2>
              <Navigation size={18} /> Live SSE Tracking & ETA
            </h2>
            <div className="row">
              <button
                className="primary"
                disabled={!activeOrder}
                onClick={startSSETracking}
              >
                Subscribe Live Track (SSE)
              </button>
            </div>
            {trackingData ? (
              <div style={{ marginBottom: 10 }}>
                <div>
                  <strong>ETA:</strong>{" "}
                  {trackingData.eta_minutes !== null
                    ? `${trackingData.eta_minutes} min (${trackingData.eta_seconds}s)`
                    : "Calculating..."}
                </div>
                <div className="muted">
                  Distance: {trackingData.distance_km ?? "—"} km | Rider:{" "}
                  {trackingData.rider_id ? `#${trackingData.rider_id}` : "Unassigned"}
                </div>
                {trackingData.rider_location && (
                  <div className="muted">
                    Coords: {trackingData.rider_location.lat.toFixed(5)},{" "}
                    {trackingData.rider_location.lng.toFixed(5)}
                  </div>
                )}
              </div>
            ) : (
              <p className="muted">Subscribe to see real-time rider movement and ETA.</p>
            )}
            <div className="log-box">
              {trackingEvents.length === 0
                ? "Waiting for SSE events..."
                : trackingEvents.map((ev, i) => (
                    <div key={i}>
                      [{ev.event}] status={ev.status} eta={ev.eta_seconds}s rider=
                      {ev.rider_id ?? "none"}
                    </div>
                  ))}
            </div>
          </div>

          <div className="card">
            <h2>
              <Bot size={18} /> AI Order Support
            </h2>
            <div className="row">
              <input
                value={supportQuestion}
                onChange={(e) => setSupportQuestion(e.target.value)}
                placeholder="Ask: where is my order? or why is it late?"
              />
              <button className="secondary" disabled={!actors} onClick={askSupport}>
                Ask AI
              </button>
            </div>
            {supportReply && (
              <div>
                <p style={{ margin: "6px 0" }}>{supportReply.answer}</p>
                <span className="badge warn">{supportReply.delay_classification}</span>{" "}
                <span className="muted">
                  Tools: {supportReply.tools_called.join(", ")}
                </span>
              </div>
            )}
          </div>
        </div>
      )}

      {roleTab === "restaurant" && (
        <div className="card">
          <h2>
            <Store size={18} /> Restaurant Kitchen Queue
          </h2>
          {activeOrder ? (
            <div>
              <p>
                Active Order <strong>#{activeOrder.id}</strong> — Status:{" "}
                <span className="badge ok">{activeOrder.status}</span>
              </p>
              <div className="row">
                <button
                  className="primary"
                  onClick={() => transitionOrder("READY", "restaurant")}
                >
                  <CheckCircle2 size={16} /> Mark READY (Enqueue Dispatch)
                </button>
                <button
                  className="outline"
                  onClick={() => transitionOrder("CANCELLED", "restaurant")}
                >
                  Cancel Order
                </button>
              </div>
            </div>
          ) : (
            <p className="muted">Place and pay for an order in the Customer tab first.</p>
          )}
        </div>
      )}

      {roleTab === "rider" && (
        <div className="grid">
          <div className="card">
            <h2>
              <MapPin size={18} /> Rider Location Pings (5s)
            </h2>
            {actors && (
              <div className="row">
                <select
                  value={selectedRiderIdx}
                  onChange={(e) => setSelectedRiderIdx(Number(e.target.value))}
                >
                  {actors.riders.map((r, idx) => (
                    <option key={r.id} value={idx}>
                      Rider #{r.id} (capacity {r.capacity})
                    </option>
                  ))}
                </select>
              </div>
            )}
            <div className="row">
              <input
                type="number"
                step="0.0001"
                value={riderLat}
                onChange={(e) => setRiderLat(e.target.value)}
              />
              <input
                type="number"
                step="0.0001"
                value={riderLng}
                onChange={(e) => setRiderLng(e.target.value)}
              />
            </div>
            <div className="row">
              <button
                className="primary"
                disabled={!actors}
                onClick={() => pingRiderLocation()}
              >
                Send Ping Now
              </button>
              <button
                className="secondary"
                disabled={!actors}
                onClick={() => setAutoPing((v) => !v)}
              >
                {autoPing ? "Stop 5s Auto-Ping" : "Start 5s Auto-Ping"}
              </button>
            </div>
          </div>

          <div className="card">
            <h2>
              <Bike size={18} /> Dispatch Offers & Delivery
            </h2>
            <div className="row">
              <button className="outline" disabled={!actors} onClick={fetchRiderOffers}>
                <RefreshCw size={14} /> Refresh Offers
              </button>
              {activeOrder && (
                <>
                  <button
                    className="secondary"
                    onClick={() => transitionOrder("PICKED_UP", "rider")}
                  >
                    Mark PICKED_UP
                  </button>
                  <button
                    className="primary"
                    onClick={() => transitionOrder("DELIVERED", "rider")}
                  >
                    Mark DELIVERED
                  </button>
                </>
              )}
            </div>
            {riderOffers.length === 0 ? (
              <p className="muted">No pending offers. Mark an order READY to trigger dispatch.</p>
            ) : (
              riderOffers.map((off) => (
                <div key={`${off.rider_id}-${off.offer_id}`} className="row" style={{ alignItems: "center" }}>
                  <span>
                    Rider #{off.rider_id} — Offer #{off.offer_id} (Order #{off.order_id}, {off.distance_km} km)
                  </span>
                  <button
                    className="primary"
                    onClick={() => acceptOffer(off)}
                  >
                    Accept
                  </button>
                </div>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
}
