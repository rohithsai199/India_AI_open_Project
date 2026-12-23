from fastapi import Request
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from app.config import settings
from app.utils.errors import error_payload

limiter = Limiter(
    key_func=get_remote_address,
    enabled=settings.RATE_LIMIT_ENABLED,
)


async def rate_limit_exceeded_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    detail = getattr(exc, "detail", "Rate limit exceeded")
    return JSONResponse(
        status_code=429,
        content=error_payload(
            "RATE_LIMIT_EXCEEDED",
            f"Rate limit exceeded: {detail}",
        ),
    )
