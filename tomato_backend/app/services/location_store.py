import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from app.config import settings
from app.utils.geo import haversine_km

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class RiderLocationStore:
    """High-frequency rider location store.

    Uses Redis GEO (GEOADD / GEOSEARCH) + TTL presence keys when REDIS_URL is
    configured and reachable, with a thread-safe in-memory spatial fallback.
    Riders silent for RIDER_OFFLINE_SECONDS (default 60s) are treated as offline.
    """

    GEO_KEY = "tomato:riders:geo"
    ONLINE_PREFIX = "tomato:rider:online:"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._locations: Dict[int, Tuple[float, float, datetime]] = {}
        self._redis = None
        self._redis_checked = False

    def _get_redis(self):
        if self._redis_checked:
            return self._redis
        self._redis_checked = True
        if not settings.REDIS_URL:
            return None
        try:
            import redis

            client = redis.from_url(
                settings.REDIS_URL,
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
            )
            client.ping()
            self._redis = client
            logger.info("RiderLocationStore connected to Redis GEO")
        except Exception as exc:
            logger.warning(f"Redis unavailable, using in-memory GEO fallback: {exc}")
            self._redis = None
        return self._redis

    def update_location(self, rider_id: int, lat: float, lng: float) -> datetime:
        now = _utcnow()
        with self._lock:
            self._locations[rider_id] = (lat, lng, now)

        r = self._get_redis()
        if r is not None:
            try:
                pipe = r.pipeline()
                pipe.geoadd(self.GEO_KEY, (lng, lat, str(rider_id)))
                pipe.setex(
                    f"{self.ONLINE_PREFIX}{rider_id}",
                    settings.RIDER_OFFLINE_SECONDS,
                    "1",
                )
                pipe.execute()
            except Exception as exc:
                logger.warning(f"Redis GEOADD failed, memory store updated: {exc}")
        return now

    def get_location(self, rider_id: int) -> Optional[Tuple[float, float, datetime, bool]]:
        now = _utcnow()
        cutoff = now - timedelta(seconds=settings.RIDER_OFFLINE_SECONDS)
        with self._lock:
            entry = self._locations.get(rider_id)
            if entry:
                lat, lng, ts = entry
                return (lat, lng, ts, ts >= cutoff)

        r = self._get_redis()
        if r is not None:
            try:
                pos = r.geopos(self.GEO_KEY, str(rider_id))
                if pos and pos[0]:
                    lng, lat = float(pos[0][0]), float(pos[0][1])
                    online = bool(r.exists(f"{self.ONLINE_PREFIX}{rider_id}"))
                    return (lat, lng, now, online)
            except Exception:
                pass
        return None

    def is_online(self, rider_id: int) -> bool:
        loc = self.get_location(rider_id)
        return bool(loc and loc[3])

    def find_nearest_riders(
        self,
        lat: float,
        lng: float,
        radius_km: float = 10.0,
        limit: int = 20,
    ) -> List[Tuple[int, float]]:
        """Return [(rider_id, distance_km)] for online riders within radius_km, sorted nearest-first."""
        r = self._get_redis()
        if r is not None:
            try:
                results = r.geosearch(
                    self.GEO_KEY,
                    longitude=lng,
                    latitude=lat,
                    radius=radius_km,
                    unit="km",
                    withdist=True,
                    sort="ASC",
                    count=limit * 2,
                )
                online_riders: List[Tuple[int, float]] = []
                for member, dist in results:
                    rid = int(member)
                    if r.exists(f"{self.ONLINE_PREFIX}{rid}"):
                        online_riders.append((rid, float(dist)))
                        if len(online_riders) >= limit:
                            break
                if online_riders:
                    return online_riders
            except Exception as exc:
                logger.warning(f"Redis GEOSEARCH failed, using memory fallback: {exc}")

        now = _utcnow()
        cutoff = now - timedelta(seconds=settings.RIDER_OFFLINE_SECONDS)
        candidates: List[Tuple[int, float]] = []
        with self._lock:
            for rid, (rlat, rlng, ts) in self._locations.items():
                if ts < cutoff:
                    continue
                dist = haversine_km(lat, lng, rlat, rlng)
                if dist <= radius_km:
                    candidates.append((rid, dist))
        candidates.sort(key=lambda item: item[1])
        return candidates[:limit]

    def reset(self) -> None:
        with self._lock:
            self._locations.clear()


location_store = RiderLocationStore()
