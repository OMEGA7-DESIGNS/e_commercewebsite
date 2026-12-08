"""Transactional checkout and order management business logic."""

from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Cart, CartItem, Order, OrderItem, Product
from .schemas import (
    CheckoutRequest,
    OrderItemResponse,
    OrderResponse,
    OrderStatusUpdate,
    ShippingAddress,
)


class OrderService:
    """Place orders, manage fulfillment, and enforce payment and stock rules."""

    def __init__(self, db: Session) -> None:
        """Store the database session used for transactional order operations."""
        self._db = db

    def checkout(self, user_id: int, payload: CheckoutRequest) -> OrderResponse:
        """Atomically snapshot a cart, decrement inventory, and create an order."""
        cart = self._db.scalar(
            select(Cart).where(Cart.user_id == user_id).with_for_update()
        )
        if cart is None:
            raise self._empty_cart_error()

        cart_items = self._db.scalars(
            select(CartItem)
            .where(CartItem.cart_id == cart.id)
            .order_by(CartItem.product_id)
            .with_for_update()
        ).all()
        if not cart_items:
            raise self._empty_cart_error()

        product_ids = sorted({item.product_id for item in cart_items})
        products = self._db.scalars(
            select(Product)
            .where(Product.id.in_(product_ids))
            .order_by(Product.id)
            .with_for_update()
        ).all()
        products_by_id = {product.id: product for product in products}
        if len(products_by_id) != len(product_ids):
            raise self._inventory_changed_error()

        for item in cart_items:
            product = products_by_id[item.product_id]
            if product.stock < item.quantity:
                raise self._insufficient_stock_error(product.name)

        total = sum(
            (
                products_by_id[item.product_id].price * item.quantity
                for item in cart_items
            ),
            Decimal("0.00"),
        )
        address = payload.shipping_address
        order = Order(
            user_id=user_id,
            status="pending",
            payment_status="unpaid",
            recipient_name=address.recipient_name,
            phone=address.phone,
            address_line_1=address.address_line_1,
            address_line_2=address.address_line_2,
            city=address.city,
            region=address.region,
            postal_code=address.postal_code,
            country=address.country,
            total=total,
        )
        self._db.add(order)
        self._db.flush()

        for cart_item in cart_items:
            product = products_by_id[cart_item.product_id]
            product.stock -= cart_item.quantity
            self._db.add(
                OrderItem(
                    order_id=order.id,
                    product_id=product.id,
                    product_name=product.name,
                    quantity=cart_item.quantity,
                    unit_price=product.price,
                )
            )
            self._db.delete(cart_item)

        self._db.commit()
        return self._build_response(order)

    def list_orders(
        self,
        user_id: int | None,
        offset: int,
        limit: int,
    ) -> list[OrderResponse]:
        """Return paginated orders, scoped to a user when one is provided."""
        statement = select(Order)
        if user_id is not None:
            statement = statement.where(Order.user_id == user_id)
        orders = self._db.scalars(
            statement.order_by(Order.created_at.desc(), Order.id.desc())
            .offset(offset)
            .limit(limit)
        ).all()
        return [self._build_response(order) for order in orders]

    def get_order(self, order_id: int, user_id: int | None = None) -> OrderResponse:
        """Return an order, optionally restricting access to its owning user."""
        order = self._get_order(order_id, user_id)
        return self._build_response(order)

    def cancel_order(self, user_id: int, order_id: int) -> OrderResponse:
        """Cancel a pending unpaid order and restore its remaining products' stock."""
        order = self._get_order(order_id, user_id, lock=True)
        if order.status != "pending" or order.payment_status != "unpaid":
            raise self._invalid_order_transition_error()

        order_items = self._db.scalars(
            select(OrderItem)
            .where(OrderItem.order_id == order.id)
            .order_by(OrderItem.product_id)
            .with_for_update()
        ).all()
        product_ids = sorted(
            {item.product_id for item in order_items if item.product_id is not None}
        )
        if product_ids:
            products = self._db.scalars(
                select(Product)
                .where(Product.id.in_(product_ids))
                .order_by(Product.id)
                .with_for_update()
            ).all()
            products_by_id = {product.id: product for product in products}
            for item in order_items:
                product = products_by_id.get(item.product_id)
                if product is not None:
                    product.stock += item.quantity

        order.status = "cancelled"
        self._db.commit()
        return self._build_response(order)

    def mark_paid(self, order_id: int) -> OrderResponse:
        """Record manual payment for an order that is still pending."""
        order = self._get_order(order_id, lock=True)
        if order.status != "pending" or order.payment_status != "unpaid":
            raise self._invalid_order_transition_error()
        order.payment_status = "paid"
        self._db.commit()
        return self._build_response(order)

    def update_status(
        self,
        order_id: int,
        payload: OrderStatusUpdate,
    ) -> OrderResponse:
        """Advance a paid order through the next valid fulfillment status."""
        order = self._get_order(order_id, lock=True)
        allowed_next_status = {
            "pending": "processing",
            "processing": "shipped",
            "shipped": "delivered",
        }
        if (
            allowed_next_status.get(order.status) != payload.status
            or (payload.status == "processing" and order.payment_status != "paid")
        ):
            raise self._invalid_order_transition_error()

        order.status = payload.status
        self._db.commit()
        return self._build_response(order)

    def _get_order(
        self,
        order_id: int,
        user_id: int | None = None,
        lock: bool = False,
    ) -> Order:
        """Load an order by ID, optionally scoping and locking the row."""
        statement = select(Order).where(Order.id == order_id)
        if user_id is not None:
            statement = statement.where(Order.user_id == user_id)
        if lock:
            statement = statement.with_for_update()
        order = self._db.scalar(statement)
        if order is None:
            raise self._order_not_found_error()
        return order

    def _build_response(self, order: Order) -> OrderResponse:
        """Build an order response using persisted address and item snapshots."""
        order_items = self._db.scalars(
            select(OrderItem)
            .where(OrderItem.order_id == order.id)
            .order_by(OrderItem.id)
        ).all()
        items = [
            OrderItemResponse(
                product_id=item.product_id,
                product_name=item.product_name,
                quantity=item.quantity,
                unit_price=item.unit_price,
                line_total=item.unit_price * item.quantity,
            )
            for item in order_items
        ]
        return OrderResponse(
            id=order.id,
            status=order.status,
            payment_status=order.payment_status,
            shipping_address=ShippingAddress(
                recipient_name=order.recipient_name,
                phone=order.phone,
                address_line_1=order.address_line_1,
                address_line_2=order.address_line_2,
                city=order.city,
                region=order.region,
                postal_code=order.postal_code,
                country=order.country,
            ),
            items=items,
            total=order.total,
            created_at=order.created_at,
        )

    @staticmethod
    def _empty_cart_error() -> HTTPException:
        """Build the conflict error returned when checkout has no cart items."""
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot checkout with an empty cart",
        )

    @staticmethod
    def _inventory_changed_error() -> HTTPException:
        """Build the conflict error returned when a cart product disappeared."""
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A cart product is no longer available",
        )

    @staticmethod
    def _insufficient_stock_error(product_name: str) -> HTTPException:
        """Build the conflict error returned when current stock is insufficient."""
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Insufficient stock for product: {product_name}",
        )

    @staticmethod
    def _order_not_found_error() -> HTTPException:
        """Build the not-found error used for missing or inaccessible orders."""
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found",
        )

    @staticmethod
    def _invalid_order_transition_error() -> HTTPException:
        """Build the conflict error returned for a disallowed order transition."""
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This order cannot make the requested status transition",
        )
