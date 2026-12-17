"""Authenticated customer and administrator order API routes."""

from fastapi import APIRouter, Depends, Query, status, Header
from sqlalchemy.orm import Session

from .database import get_db
from .models import User
from .order_service import OrderService
from .schemas import CheckoutRequest, OrderResponse, OrderStatusUpdate, PaymentReviewResolution, PaymentInitiationResponse, FlutterwaveWebhookPayload
from .security import get_current_user, require_admin

orders_router = APIRouter(prefix="/orders", tags=["orders"])
admin_orders_router = APIRouter(prefix="/admin/orders", tags=["admin orders"])
payment_router = APIRouter(prefix="/payments", tags=["payments"])


def get_order_service(db: Session = Depends(get_db)) -> OrderService:
    """Create the order service for the current request session."""
    return OrderService(db)


@orders_router.post(
    "/checkout",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
def checkout(
    payload: CheckoutRequest,
    service: OrderService = Depends(get_order_service),
    user: User = Depends(get_current_user),
) -> OrderResponse:
    """Place an order from the authenticated user's cart."""
    return service.checkout(user.id, payload)


@orders_router.get("", response_model=list[OrderResponse])
def list_my_orders(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    service: OrderService = Depends(get_order_service),
    user: User = Depends(get_current_user),
) -> list[OrderResponse]:
    """List the authenticated user's orders."""
    return service.list_orders(user.id, offset, limit)


@orders_router.get("/{order_id}", response_model=OrderResponse)
def get_my_order(
    order_id: int,
    service: OrderService = Depends(get_order_service),
    user: User = Depends(get_current_user),
) -> OrderResponse:
    """Return one of the authenticated user's orders."""
    return service.get_order(order_id, user.id)


@orders_router.post("/{order_id}/cancel", response_model=OrderResponse)
def cancel_my_order(
    order_id: int,
    service: OrderService = Depends(get_order_service),
    user: User = Depends(get_current_user),
) -> OrderResponse:
    """Cancel the user's pending unpaid order and restore available stock."""
    return service.cancel_order(user.id, order_id)


@admin_orders_router.get("", response_model=list[OrderResponse])
def list_all_orders(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    service: OrderService = Depends(get_order_service),
    _: User = Depends(require_admin),
) -> list[OrderResponse]:
    """List all orders for administrator review."""
    return service.list_orders(None, offset, limit)


@admin_orders_router.post(
    "/{order_id}/mark-paid",
    response_model=OrderResponse,
)
def mark_order_paid(
    order_id: int,
    service: OrderService = Depends(get_order_service),
    _: User = Depends(require_admin),
) -> OrderResponse:
    """Record that manual payment has been received for a pending order."""
    return service.mark_paid(order_id)


@admin_orders_router.patch("/{order_id}/status", response_model=OrderResponse)
def update_order_status(
    order_id: int,
    payload: OrderStatusUpdate,
    service: OrderService = Depends(get_order_service),
    _: User = Depends(require_admin),
) -> OrderResponse:
    """Advance a paid order to its next fulfillment status."""
    return service.update_status(order_id, payload)

@orders_router.post("/{order_id}/pay", response_model=PaymentInitiationResponse)
def pay_for_order(
    order_id: int,
    service: OrderService = Depends(get_order_service),
    user: User = Depends(get_current_user),
) -> PaymentInitiationResponse:
    """Start a payment for the authenticated user's pending order."""
    return service.initialize_payment(user.id, order_id)

@payment_router.post("/flutterwave/webhook")
def flutterwave_webhook(
    payload: FlutterwaveWebhookPayload,
    verif_hash: str | None = Header(default=None, alias="verif-hash"),
    service: OrderService = Depends(get_order_service),
) -> dict[str, str]:
    """Public endpoint: protected by the signature check, not by login."""
    return service.handle_flutterwave_webhook(payload, verif_hash)

@admin_orders_router.post("/{order_id}/resolve-payment", response_model=OrderResponse)
def resolve_payment(
    order_id: int,
    payload: PaymentReviewResolution,
    service: OrderService = Depends(get_order_service),
    _: User = Depends(require_admin),
) -> OrderResponse:
    """Resolve an order held for payment review."""
    return service.resolve_payment_review(order_id, payload)