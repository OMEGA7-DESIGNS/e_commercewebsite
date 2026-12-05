"""Authenticated shopping-cart API routes."""

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from .database import get_db
from .models import User
from .schemas import CartItemAdd, CartItemUpdate, CartResponse
from .security import get_current_user
from .services import CartService

cart_router = APIRouter(prefix="/cart", tags=["cart"])


def get_cart_service(db: Session = Depends(get_db)) -> CartService:
    """Create the cart service for the current request session."""
    return CartService(db)


@cart_router.get("", response_model=CartResponse)
def get_cart(
    service: CartService = Depends(get_cart_service),
    user: User = Depends(get_current_user),
) -> CartResponse:
    """Return the authenticated user's cart and current subtotal."""
    return service.get_cart(user.id)


@cart_router.post("/items", response_model=CartResponse)
def add_cart_item(
    payload: CartItemAdd,
    service: CartService = Depends(get_cart_service),
    user: User = Depends(get_current_user),
) -> CartResponse:
    """Add a product quantity to the authenticated user's cart."""
    return service.add_item(user.id, payload)


@cart_router.patch("/items/{product_id}", response_model=CartResponse)
def update_cart_item(
    product_id: int,
    payload: CartItemUpdate,
    service: CartService = Depends(get_cart_service),
    user: User = Depends(get_current_user),
) -> CartResponse:
    """Set a product's exact quantity in the authenticated user's cart."""
    return service.update_item(user.id, product_id, payload)


@cart_router.delete(
    "/items/{product_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def remove_cart_item(
    product_id: int,
    service: CartService = Depends(get_cart_service),
    user: User = Depends(get_current_user),
) -> Response:
    """Remove one product from the authenticated user's cart."""
    service.remove_item(user.id, product_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@cart_router.delete(
    "",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def clear_cart(
    service: CartService = Depends(get_cart_service),
    user: User = Depends(get_current_user),
) -> Response:
    """Remove every item from the authenticated user's cart."""
    service.clear_cart(user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
