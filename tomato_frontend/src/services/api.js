import axios from "axios";

export const API_BASE_URL =
  import.meta.env.VITE_API_URL || "http://127.0.0.1:8000";

export const WEBHOOK_SECRET =
  import.meta.env.VITE_WEBHOOK_SECRET || "whsec_aiopen_r2_test";

const api = axios.create({
  baseURL: API_BASE_URL,
  headers: { "Content-Type": "application/json" },
});

export function authHeader(token) {
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export async function signWebhookPayload(bodyObj, secret = WEBHOOK_SECRET) {
  const raw = JSON.stringify(bodyObj);
  const t = Math.floor(Date.now() / 1000);
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    enc.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sigBuf = await crypto.subtle.sign(
    "HMAC",
    key,
    enc.encode(`${t}.${raw}`)
  );
  const v1 = Array.from(new Uint8Array(sigBuf))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  return { raw, signature: `t=${t},v1=${v1}` };
}

export default api;
