from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user
from app.models import Restaurant, Rider, User
from app.schemas import TokenResponse, UserLoginRequest, UserResponse, UserSignupRequest
from app.utils.errors import APIError
from app.utils.rate_limiter import limiter
from app.utils.security import create_access_token, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.post("/signup", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit("60/minute")
def signup(request: Request, payload: UserSignupRequest, db: Session = Depends(get_db)):
    email = payload.email.lower()
    if db.query(User).filter(User.email == email).first():
        raise APIError(
            status_code=status.HTTP_409_CONFLICT,
            code="EMAIL_EXISTS",
            message="Email is already registered",
        )

    user = User(
        email=email,
        hashed_password=hash_password(payload.password),
        role=payload.role,
    )
    db.add(user)
    db.flush()

    if payload.role == "restaurant":
        db.add(
            Restaurant(
                user_id=user.id,
                name=payload.name or f"Restaurant {user.id}",
                lat=payload.lat or 12.9716,
                lng=payload.lng or 77.5946,
            )
        )
    elif payload.role == "rider":
        db.add(
            Rider(
                user_id=user.id,
                capacity=payload.capacity,
            )
        )

    db.commit()
    db.refresh(user)

    token = create_access_token({"sub": user.email, "role": user.role, "uid": user.id})
    return TokenResponse(access_token=token, user_id=user.id, role=user.role)


@router.post("/login", response_model=TokenResponse)
@limiter.limit("60/minute")
def login(request: Request, payload: UserLoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == payload.email.lower()).first()
    if not user or not verify_password(payload.password, user.hashed_password):
        raise APIError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="INVALID_CREDENTIALS",
            message="Incorrect email or password",
        )
    token = create_access_token({"sub": user.email, "role": user.role, "uid": user.id})
    return TokenResponse(access_token=token, user_id=user.id, role=user.role)


@router.get("/me", response_model=UserResponse)
def me(current_user: User = Depends(get_current_user)):
    return current_user
