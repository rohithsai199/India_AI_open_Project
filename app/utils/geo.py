import math


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two lat/lng coordinates in kilometers."""
    r = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)

    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return r * c


def estimate_eta_seconds(
    distance_km: float,
    speed_kmh: float = 25.0,
    prep_buffer_seconds: int = 0,
) -> int:
    """Estimate travel time in seconds given distance and average city speed."""
    if distance_km <= 0:
        return max(30, prep_buffer_seconds)
    travel_hours = distance_km / max(speed_kmh, 5.0)
    return max(30, round(travel_hours * 3600) + prep_buffer_seconds)
