from datetime import datetime
from decimal import Decimal
from typing import Any, List, Optional
from pydantic import BaseModel, EmailStr, Field


# --- Auth ---
class UserSignupRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=6, max_length=128)
    role: str = Field(default="customer", pattern="^(customer|restaurant|rider|admin)$")
    name: Optional[str] = None
    lat: Optional[float] = Field(default=12.9716, ge=-90, le=90)
    lng: Optional[float] = Field(default=77.5946, ge=-180, le=180)
    capacity: int = Field(default=2, ge=1, le=10)


class UserLoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: int
    role: str


class UserResponse(BaseModel):
    id: int
    email: str
    role: str

    model_config = {"from_attributes": True}


# --- Eval Actors Hook ---
class LatLng(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)


class EvalActorsRequest(BaseModel):
    riders: int = Field(default=1, ge=0, le=500)
    restaurants: int = Field(default=1, ge=0, le=200)
    customers: int = Field(default=1, ge=0, le=500)
    near: LatLng
    rider_capacity: int = Field(default=2, ge=1, le=10)


class EvalRiderActor(BaseModel):
    id: int
    token: str
    capacity: int


class EvalActorToken(BaseModel):
    id: int
    token: str


class EvalActorsResponse(BaseModel):
    riders: List[EvalRiderActor]
    restaurants: List[EvalActorToken]
    customers: List[EvalActorToken]


# --- Orders ---
class OrderItemInput(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    quantity: int = Field(default=1, ge=1, le=100)
    price: Decimal = Field(..., gt=0)


class CreateOrderRequest(BaseModel):
    restaurant_id: int = Field(..., gt=0)
    items: List[OrderItemInput] = Field(default_factory=list)
    total: Optional[Decimal] = Field(default=None, gt=0)
    delivery_lat: float = Field(default=12.9750, ge=-90, le=90)
    delivery_lng: float = Field(default=77.5990, ge=-180, le=180)
    delivery_address: Optional[str] = Field(default=None, max_length=500)


class OrderStatusRequest(BaseModel):
    status: str = Field(
        ...,
        pattern="^(PLACED|ACCEPTED|READY|PICKED_UP|DELIVERED|CANCELLED)$",
    )


class OrderResponse(BaseModel):
    id: int
    customer_id: int
    restaurant_id: int
    rider_id: Optional[int] = None
    status: str
    payment_status: str
    total: float
    items: List[dict[str, Any]] = Field(default_factory=list)
    delivery_lat: float
    delivery_lng: float
    delivery_address: Optional[str] = None
    surge_multiplier: float = 1.0
    batch_group_id: Optional[str] = None
    eta_seconds: Optional[int] = None
    created_at: datetime
    updated_at: datetime


# --- Rider Location & Offers ---
class RiderLocationRequest(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)


class RiderLocationResponse(BaseModel):
    rider_id: int
    lat: float
    lng: float
    online: bool
    active_orders: int
    capacity: int


class OfferItem(BaseModel):
    offer_id: int
    order_id: int
    status: Optional[str] = None
    distance_km: Optional[float] = None
    expires_at: Optional[datetime] = None


class RiderOffersResponse(BaseModel):
    offers: List[OfferItem]


class AcceptOfferResponse(BaseModel):
    offer_id: int
    order_id: int
    rider_id: int
    status: str
    active_orders: int
    capacity: int


# --- Payments ---
class PaymentWebhookData(BaseModel):
    order_id: int
    amount: Optional[float] = None


class PaymentWebhookRequest(BaseModel):
    id: str = Field(..., min_length=1)
    type: str = Field(..., min_length=1)
    data: PaymentWebhookData


# --- AI Support ---
class SupportAskRequest(BaseModel):
    order_id: Optional[int] = None
    question: str = Field(..., min_length=1, max_length=1000)


class SupportAskResponse(BaseModel):
    order_id: Optional[int] = None
    answer: str
    delay_classification: str
    tools_called: List[str]
    grounded_data: dict[str, Any]
