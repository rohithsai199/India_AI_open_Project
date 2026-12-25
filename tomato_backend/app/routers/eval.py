import uuid
from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import Restaurant, Rider, User, utcnow
from app.schemas import EvalActorToken, EvalActorsRequest, EvalActorsResponse, EvalRiderActor
from app.services.location_store import location_store
from app.utils.errors import APIError
from app.utils.security import create_access_token, hash_password

router = APIRouter(prefix="/api/eval", tags=["Evaluation Hooks"])

_DEFAULT_EVAL_HASH: str | None = None


def _get_eval_hash() -> str:
    global _DEFAULT_EVAL_HASH
    if _DEFAULT_EVAL_HASH is None:
        _DEFAULT_EVAL_HASH = hash_password("eval-actor-pass")
    return _DEFAULT_EVAL_HASH


@router.post("/actors", response_model=EvalActorsResponse, status_code=status.HTTP_201_CREATED)
def create_eval_actors(payload: EvalActorsRequest, db: Session = Depends(get_db)):
    if not settings.ENABLE_EVAL_HOOKS:
        raise APIError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="EVAL_DISABLED",
            message="Evaluation hooks are disabled in this environment",
        )

    batch_tag = uuid.uuid4().hex[:8]
    pw_hash = _get_eval_hash()
    now = utcnow()

    riders_out: list[EvalRiderActor] = []
    restaurants_out: list[EvalActorToken] = []
    customers_out: list[EvalActorToken] = []

    for i in range(payload.riders):
        email = f"eval_rider_{batch_tag}_{i}@tomato.test"
        user = User(email=email, hashed_password=pw_hash, role="rider")
        db.add(user)
        db.flush()

        rlat = payload.near.lat + (i % 5) * 0.0005
        rlng = payload.near.lng + (i // 5) * 0.0005
        rider = Rider(
            user_id=user.id,
            capacity=payload.rider_capacity,
            active_orders=0,
            lat=rlat,
            lng=rlng,
            last_seen_at=now,
        )
        db.add(rider)
        db.flush()

        location_store.update_location(rider.id, rlat, rlng)
        token = create_access_token({"sub": user.email, "role": "rider", "uid": user.id})
        riders_out.append(EvalRiderActor(id=rider.id, token=token, capacity=rider.capacity))

    for i in range(payload.restaurants):
        email = f"eval_rest_{batch_tag}_{i}@tomato.test"
        user = User(email=email, hashed_password=pw_hash, role="restaurant")
        db.add(user)
        db.flush()

        rest = Restaurant(
            user_id=user.id,
            name=f"Eval Kitchen {batch_tag}-{i}",
            lat=payload.near.lat + (i % 3) * 0.0004,
            lng=payload.near.lng + (i // 3) * 0.0004,
        )
        db.add(rest)
        db.flush()

        token = create_access_token({"sub": user.email, "role": "restaurant", "uid": user.id})
        restaurants_out.append(EvalActorToken(id=rest.id, token=token))

    for i in range(payload.customers):
        email = f"eval_cust_{batch_tag}_{i}@tomato.test"
        user = User(email=email, hashed_password=pw_hash, role="customer")
        db.add(user)
        db.flush()

        token = create_access_token({"sub": user.email, "role": "customer", "uid": user.id})
        customers_out.append(EvalActorToken(id=user.id, token=token))

    db.commit()
    return EvalActorsResponse(
        riders=riders_out,
        restaurants=restaurants_out,
        customers=customers_out,
    )
