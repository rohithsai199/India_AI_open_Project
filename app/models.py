from datetime import datetime, timezone
from sqlalchemy import (
    Column,
    Integer,
    String,
    Float,
    Numeric,
    ForeignKey,
    DateTime,
    Text,
    UniqueConstraint,
    Index,
)
from sqlalchemy.orm import relationship
from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, index=True, nullable=False)
    hashed_password = Column(String(255), nullable=False)
    role = Column(String(32), nullable=False, default="customer")  # customer, restaurant, rider, admin
    created_at = Column(DateTime, default=utcnow, nullable=False)

    restaurant = relationship("Restaurant", back_populates="user", uselist=False)
    rider = relationship("Rider", back_populates="user", uselist=False)


class Restaurant(Base):
    __tablename__ = "restaurants"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    name = Column(String(255), nullable=False, default="Tomato Partner Kitchen")
    lat = Column(Float, nullable=False, default=12.9716)
    lng = Column(Float, nullable=False, default=77.5946)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    user = relationship("User", back_populates="restaurant")
    orders = relationship("Order", back_populates="restaurant")


class Rider(Base):
    __tablename__ = "riders"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    capacity = Column(Integer, nullable=False, default=2)
    active_orders = Column(Integer, nullable=False, default=0)
    lat = Column(Float, nullable=True)
    lng = Column(Float, nullable=True)
    last_seen_at = Column(DateTime, nullable=True, index=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    user = relationship("User", back_populates="rider")
    orders = relationship("Order", back_populates="rider")
    offers = relationship("DispatchOffer", back_populates="rider")


class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    customer_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    restaurant_id = Column(Integer, ForeignKey("restaurants.id"), nullable=False, index=True)
    rider_id = Column(Integer, ForeignKey("riders.id"), nullable=True, index=True)

    status = Column(String(32), nullable=False, default="PLACED", index=True)
    payment_status = Column(String(32), nullable=False, default="PENDING")
    total = Column(Numeric(12, 2), nullable=False, default=0)
    items_json = Column(Text, nullable=False, default="[]")

    delivery_lat = Column(Float, nullable=False, default=12.9750)
    delivery_lng = Column(Float, nullable=False, default=77.5990)
    delivery_address = Column(String(500), nullable=True)

    surge_multiplier = Column(Float, nullable=False, default=1.0)
    batch_group_id = Column(String(64), nullable=True)

    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
    ready_at = Column(DateTime, nullable=True)
    picked_up_at = Column(DateTime, nullable=True)
    delivered_at = Column(DateTime, nullable=True)

    customer = relationship("User", foreign_keys=[customer_id])
    restaurant = relationship("Restaurant", back_populates="orders")
    rider = relationship("Rider", back_populates="orders")
    offers = relationship("DispatchOffer", back_populates="order", cascade="all, delete-orphan")
    events = relationship("OrderEvent", back_populates="order", cascade="all, delete-orphan")


class OrderEvent(Base):
    __tablename__ = "order_events"

    id = Column(Integer, primary_key=True, index=True)
    order_id = Column(Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True)
    event_type = Column(String(64), nullable=False)
    from_status = Column(String(32), nullable=True)
    to_status = Column(String(32), nullable=True)
    actor_role = Column(String(32), nullable=True)
    actor_id = Column(Integer, nullable=True)
    details_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    order = relationship("Order", back_populates="events")


class DispatchOffer(Base):
    __tablename__ = "dispatch_offers"

    id = Column(Integer, primary_key=True, index=True)
    order_id = Column(Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True)
    rider_id = Column(Integer, ForeignKey("riders.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(32), nullable=False, default="PENDING", index=True)  # PENDING, ACCEPTED, REJECTED, EXPIRED, CANCELLED
    attempt_number = Column(Integer, nullable=False, default=1)
    distance_km = Column(Float, nullable=True)
    expires_at = Column(DateTime, nullable=False, index=True)
    responded_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    order = relationship("Order", back_populates="offers")
    rider = relationship("Rider", back_populates="offers")

    __table_args__ = (
        Index("ix_dispatch_offers_rider_status", "rider_id", "status"),
        Index("ix_dispatch_offers_order_status", "order_id", "status"),
    )


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"

    id = Column(Integer, primary_key=True, index=True)
    actor_id = Column(Integer, nullable=False, index=True)
    idempotency_key = Column(String(255), nullable=False)
    request_hash = Column(String(64), nullable=False)
    response_status = Column(Integer, nullable=False)
    response_body = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("actor_id", "idempotency_key", name="uq_actor_idempotency_key"),
    )


class WebhookEvent(Base):
    __tablename__ = "webhook_events"

    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(String(255), unique=True, nullable=False, index=True)
    event_type = Column(String(64), nullable=False)
    order_id = Column(Integer, nullable=True, index=True)
    payload_json = Column(Text, nullable=False)
    processed_at = Column(DateTime, default=utcnow, nullable=False)
