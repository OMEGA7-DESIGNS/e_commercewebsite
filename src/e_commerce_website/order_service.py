"""Transactional checkout and order management business logic."""
from collections import defaultdict
import logging
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .config import Settings, get_settings
from .flutterwave import FlutterwaveClient, FlutterwaveError
from .models import Cart, CartItem, Order, OrderItem, PaymentAttempt, Product, User
from .schemas import (
    CheckoutRequest,
    OrderItemResponse,
    OrderResponse,
    PaymentInitiationResponse,
    PaymentReviewResolution,
    OrderStatusUpdate,
    ShippingAddress,
    FlutterwaveWebhookPayload,
)

logger = logging.getLogger(__name__)


def expire_reservations(db: Session, now: datetime | None = None) -> None:
    """Expire unpaid orders and release their reserved quantities exactly once."""
    current_time = now or datetime.now(UTC)
    expired_orders = db.scalars(
        select(Order)
        .where(
            Order.status == "pending",
            Order.payment_status == "unpaid",
            Order.reservation_expires_at.is_not(None),
            Order.reservation_expires_at <= current_time,
        )
        .order_by(Order.id)
        .with_for_update()
    ).all()
    if not expired_orders:
        return

    order_ids = [order.id for order in expired_orders]
    items = db.scalars(
        select(OrderItem)
        .where(OrderItem.order_id.in_(order_ids))
        .order_by(OrderItem.product_id, OrderItem.id)
        .with_for_update()
    ).all()
    product_ids = sorted(
        {item.product_id for item in items if item.product_id is not None}
    )
    products = (
        db.scalars(
            select(Product)
            .where(Product.id.in_(product_ids))
            .order_by(Product.id)
            .with_for_update()
        ).all()
        if product_ids
        else []
    )
    products_by_id = {product.id: product for product in products}

    for item in items:
        product = products_by_id.get(item.product_id)
        if product is None:
            continue
        if product.reserved_stock < item.quantity:
            raise RuntimeError("Product reservation count is inconsistent")
        product.reserved_stock -= item.quantity

    for order in expired_orders:
        order.status = "expired"
        order.payment_review_reason = "Payment reservation expired"
        order.reservation_expires_at = None
    db.execute(
        update(PaymentAttempt)
        .where(
            PaymentAttempt.order_id.in_(order_ids),
            PaymentAttempt.status == "initiated",
        )
        .values(status="failed", updated_at=current_time)
    )
    db.commit()
    logger.info("Expired %s unpaid orders", len(expired_orders))


class OrderService:
    """Place orders, manage fulfillment, and enforce payment and stock rules."""



    def __init__(
        self,
        db: Session,
        settings: Settings | None = None,
    ) -> None:
        """Store the database session and construct the Flutterwave client."""
        self._db = db
        resolved_settings = settings or get_settings()
        self._flutterwave = FlutterwaveClient(resolved_settings)
        self._reservation_ttl = timedelta(minutes=resolved_settings.reservation_ttl_minutes)

    def checkout(self, user_id: int, payload: CheckoutRequest) -> OrderResponse:
        """Snapshot a cart and reserve inventory without reducing on-hand stock."""
        expire_reservations(self._db)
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
            if product.available_stock < item.quantity:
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
            currency="NGN",
            total=total,
            reservation_expires_at=datetime.now(UTC) + self._reservation_ttl,
        )
        self._db.add(order)
        self._db.flush()

        for cart_item in cart_items:
            product = products_by_id[cart_item.product_id]
            product.reserved_stock += cart_item.quantity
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

    def initialize_payment(
        self,
        user_id: int,
        order_id: int,
    ) -> PaymentInitiationResponse:
        """Create or reuse a Flutterwave checkout attempt for an active order."""
        expire_reservations(self._db)
        order = self._get_order(order_id, user_id, lock=True)
        now = datetime.now(UTC)
        if (
            order.status != "pending"
            or order.payment_status != "unpaid"
            or order.reservation_expires_at is None
            or self._as_utc(order.reservation_expires_at) <= now
        ):
            raise self._invalid_order_transition_error()

        latest_attempt = self._db.scalar(
            select(PaymentAttempt)
            .where(PaymentAttempt.order_id == order.id)
            .order_by(PaymentAttempt.id.desc())
            .limit(1)
            .with_for_update()
        )
        if (
            latest_attempt is not None
            and latest_attempt.status == "initiated"
            and latest_attempt.checkout_url
        ):
            return self._payment_response(latest_attempt)

        user = self._db.get(User, order.user_id)
        if user is None:
            raise self._order_not_found_error()

        attempt = PaymentAttempt(
            order_id=order.id,
            tx_ref=f"order-{order.id}-{secrets.token_urlsafe(24)}",
            amount=order.total,
            currency=order.currency,
            checkout_url=None,
            status="initiated",
            created_at=now,
            updated_at=now,
        )
        self._db.add(attempt)
        self._db.commit()

        try:
            checkout_url = self._flutterwave.initialize_payment(
                tx_ref=attempt.tx_ref,
                amount=attempt.amount,
                currency=attempt.currency,
                customer_email=user.email,
            )
        except FlutterwaveError as error:
            attempt.status = "failed"
            attempt.updated_at = datetime.now(UTC)
            self._db.commit()
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Could not start payment with Flutterwave",
            ) from error

        attempt.checkout_url = checkout_url
        attempt.updated_at = datetime.now(UTC)
        self._db.commit()
        return self._payment_response(attempt)

    def handle_flutterwave_webhook(
        self,
        payload: FlutterwaveWebhookPayload,
        signature: str | None,
    ) -> dict[str, str]:
        """Verify and process a signed Flutterwave charge notification."""
        if not self._flutterwave.verify_webhook_signature(signature):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Flutterwave webhook signature",
            )
        if payload.event != "charge.completed":
            return {"status": "ignored"}

        attempt = self._db.scalar(
            select(PaymentAttempt)
            .where(PaymentAttempt.tx_ref == payload.data.tx_ref)
            .with_for_update()
        )
        if attempt is None:
            logger.warning(
                "Ignoring Flutterwave notification for unknown reference %s",
                payload.data.tx_ref,
            )
            return {"status": "ignored"}

        transaction_id = str(payload.data.id)
        if not transaction_id.isdecimal():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid Flutterwave transaction ID",
            )
        if attempt.provider_transaction_id == transaction_id and attempt.status in {
            "successful",
            "review",
        }:
            return {"status": "already_processed"}

        try:
            transaction = self._flutterwave.verify_transaction(transaction_id)
        except FlutterwaveError as error:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Could not verify Flutterwave transaction",
            ) from error

        if transaction.status != "successful":
            if attempt.status in {"successful", "review"}:
                return {"status": "already_processed"}
            attempt.status = "failed"
            attempt.provider_transaction_id = transaction.transaction_id
            attempt.updated_at = datetime.now(UTC)
            self._db.commit()
            return {"status": "payment_not_successful"}

        expire_reservations(self._db)
        attempt = self._db.scalar(
            select(PaymentAttempt)
            .where(PaymentAttempt.id == attempt.id)
            .with_for_update()
        )
        order = self._get_order(attempt.order_id, lock=True)
        now = datetime.now(UTC)
        amount_matches = transaction.amount == attempt.amount == order.total
        transaction_matches = (
            transaction.tx_ref == attempt.tx_ref
            and transaction.currency == "NGN"
            and attempt.currency == "NGN"
        )
        attempt.provider_transaction_id = transaction.transaction_id
        attempt.updated_at = now

        if not amount_matches or not transaction_matches:
            self._release_order_reservation(order)
            attempt.status = "review"
            order.status = "payment_review"
            order.payment_status = "review"
            order.payment_review_reason = (
                "Verified payment amount, currency, or reference did not match"
            )
            self._db.commit()
            return {"status": "payment_review"}

        if order.payment_status == "paid":
            attempt.status = "review"
            order.payment_review_reason = "A second successful payment needs review"
            self._db.commit()
            return {"status": "payment_review"}

        if (
            order.status != "pending"
            or order.payment_status != "unpaid"
            or order.reservation_expires_at is None
            or self._as_utc(order.reservation_expires_at) <= now
        ):
            self._release_order_reservation(order)
            attempt.status = "review"
            order.status = "payment_review"
            order.payment_status = "paid"
            order.payment_review_reason = (
                "Payment succeeded after the inventory reservation expired"
            )
            self._db.commit()
            return {"status": "payment_review"}

        if not self._commit_reserved_inventory(order):
            self._release_order_reservation(order)
            attempt.status = "review"
            order.status = "payment_review"
            order.payment_status = "paid"
            order.payment_review_reason = (
                "Reserved inventory is unavailable after successful payment"
            )
            self._db.commit()
            return {"status": "payment_review"}

        attempt.status = "successful"
        order.payment_status = "paid"
        order.reservation_expires_at = None
        order.payment_review_reason = None
        self._db.commit()
        return {"status": "paid"}

    def resolve_payment_review(
        self,
        order_id: int,
        payload: PaymentReviewResolution,
    ) -> OrderResponse:
        """Fulfill a reviewed paid order or record an external refund."""
        order = self._get_order(order_id, lock=True)
        if order.status != "payment_review":
            raise self._invalid_order_transition_error()

        if payload.action == "refunded":
            if order.payment_status not in {"paid", "review"}:
                raise self._invalid_order_transition_error()
            order.status = "cancelled"
            order.payment_status = "refunded"
            order.payment_review_reason = None
            self._db.commit()
            return self._build_response(order)

        if order.payment_status != "paid":
            raise self._invalid_order_transition_error()
        if not self._commit_available_inventory(order):
            raise self._insufficient_stock_error("one or more ordered products")

        order.status = "pending"
        order.payment_review_reason = None
        order.reservation_expires_at = None
        self._db.commit()
        return self._build_response(order)

    def _commit_reserved_inventory(self, order: Order) -> bool:
        """Convert an active order reservation into a stock decrement."""
        items = self._db.scalars(
            select(OrderItem)
            .where(OrderItem.order_id == order.id)
            .order_by(OrderItem.product_id, OrderItem.id)
            .with_for_update()
        ).all()
        product_ids = sorted(
            {item.product_id for item in items if item.product_id is not None}
        )
        products = (
            self._db.scalars(
                select(Product)
                .where(Product.id.in_(product_ids))
                .order_by(Product.id)
                .with_for_update()
            ).all()
            if product_ids
            else []
        )
        products_by_id = {product.id: product for product in products}
        if any(item.product_id not in products_by_id for item in items):
            return False
        if any(
            products_by_id[item.product_id].stock < item.quantity
            or products_by_id[item.product_id].reserved_stock < item.quantity
            for item in items
        ):
            return False

        for item in items:
            product = products_by_id[item.product_id]
            product.stock -= item.quantity
            product.reserved_stock -= item.quantity
        return True

    def _commit_available_inventory(self, order: Order) -> bool:
        """Decrement stock for an order without a live reservation."""
        items = self._db.scalars(
            select(OrderItem)
            .where(OrderItem.order_id == order.id)
            .order_by(OrderItem.product_id, OrderItem.id)
            .with_for_update()
        ).all()
        product_ids = sorted(
            {item.product_id for item in items if item.product_id is not None}
        )
        products = (
            self._db.scalars(
                select(Product)
                .where(Product.id.in_(product_ids))
                .order_by(Product.id)
                .with_for_update()
            ).all()
            if product_ids
            else []
        )
        products_by_id = {product.id: product for product in products}
        if any(item.product_id not in products_by_id for item in items):
            return False
        if any(
            products_by_id[item.product_id].available_stock < item.quantity
            for item in items
        ):
            return False

        for item in items:
            products_by_id[item.product_id].stock -= item.quantity
        return True

    def _release_order_reservation(self, order: Order) -> None:
        """Release reserved quantities and clear the order's active expiry."""
        if order.reservation_expires_at is None:
            return
        items = self._db.scalars(
            select(OrderItem)
            .where(OrderItem.order_id == order.id)
            .order_by(OrderItem.product_id, OrderItem.id)
            .with_for_update()
        ).all()
        product_ids = sorted(
            {item.product_id for item in items if item.product_id is not None}
        )
        products = (
            self._db.scalars(
                select(Product)
                .where(Product.id.in_(product_ids))
                .order_by(Product.id)
                .with_for_update()
            ).all()
            if product_ids
            else []
        )
        products_by_id = {product.id: product for product in products}
        for item in items:
            product = products_by_id.get(item.product_id)
            if product is None:
                continue
            if product.reserved_stock < item.quantity:
                raise RuntimeError("Product reservation count is inconsistent")
            product.reserved_stock -= item.quantity
        order.reservation_expires_at = None

    @staticmethod
    def _payment_response(attempt: PaymentAttempt) -> PaymentInitiationResponse:
        """Build the client response for a hosted Flutterwave payment."""
        if attempt.checkout_url is None:
            raise RuntimeError("Flutterwave checkout URL has not been created")
        return PaymentInitiationResponse(
            tx_ref=attempt.tx_ref,
            checkout_url=attempt.checkout_url,
            amount=attempt.amount,
            currency="NGN",
        )

    def list_orders(
        self,
        user_id: int | None,
        offset: int,
        limit: int,
    ) -> list[OrderResponse]:
        """Return paginated orders, scoped to a user when one is provided."""
        expire_reservations(self._db)
        statement = select(Order)
        if user_id is not None:
            statement = statement.where(Order.user_id == user_id)
        orders = self._db.scalars(
            statement.order_by(Order.created_at.desc(), Order.id.desc())
            .offset(offset)
            .limit(limit)
        ).all()
        if not orders:
            return []
        items_by_order = self._load_items([order.id for order in orders])
        return [
            self._build_response(order, items_by_order.get(order.id, []))
            for order in orders
        ]

    def get_order(self, order_id: int, user_id: int | None = None) -> OrderResponse:
        """Return an order, optionally restricting access to its owning user."""
        expire_reservations(self._db)
        order = self._get_order(order_id, user_id)
        return self._build_response(order)

    def cancel_order(self, user_id: int, order_id: int) -> OrderResponse:
        """Cancel a pending unpaid order and release its inventory reservation."""
        expire_reservations(self._db)
        order = self._get_order(order_id, user_id, lock=True)
        if order.status != "pending" or order.payment_status != "unpaid":
            raise self._invalid_order_transition_error()

        self._release_order_reservation(order)
        order.status = "cancelled"
        self._db.execute(
            update(PaymentAttempt)
            .where(
                PaymentAttempt.order_id == order.id,
                PaymentAttempt.status == "initiated",
            )
            .values(status="failed", updated_at=datetime.now(UTC))
        )
        self._db.commit()
        return self._build_response(order)

    def mark_paid(self, order_id: int) -> OrderResponse:
        """Record manual payment and convert the reservation into a stock decrement."""
        expire_reservations(self._db)
        order = self._get_order(order_id, lock=True)
        now = datetime.now(UTC)
        if (
            order.status != "pending"
            or order.payment_status != "unpaid"
            or order.reservation_expires_at is None
            or self._as_utc(order.reservation_expires_at) <= now
        ):
            raise self._invalid_order_transition_error()
        if not self._commit_reserved_inventory(order):
            raise self._insufficient_stock_error("one or more ordered products")
        order.payment_status = "paid"
        order.reservation_expires_at = None
        order.payment_review_reason = None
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
        if allowed_next_status.get(order.status) != payload.status or (
            payload.status == "processing" and order.payment_status != "paid"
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
    
    def _load_items(self, order_ids: list[int]) -> dict[int, list[OrderItem]]:
        """Load items for many orders in one query, grouped by order ID."""
        rows = self._db.scalars(
            select(OrderItem)
            .where(OrderItem.order_id.in_(order_ids))
            .order_by(OrderItem.order_id, OrderItem.id)
        ).all()
        grouped: dict[int, list[OrderItem]] = defaultdict(list)
        for row in rows:
            grouped[row.order_id].append(row)
        return grouped

    def _build_response(
        self,
        order: Order,
        order_items: list[OrderItem] | None = None,
    ) -> OrderResponse:
        """Build an order response using persisted address and item snapshots."""
        if order_items is None:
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
            currency=order.currency,
            total=order.total,
            reservation_expires_at=order.reservation_expires_at,
            payment_review_reason=order.payment_review_reason,
            created_at=order.created_at,
        )

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        """Normalize a database datetime to timezone-aware UTC."""
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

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
