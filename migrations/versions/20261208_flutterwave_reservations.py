"""Add Flutterwave payments and expiring inventory reservations.

Revision ID: 20261208_flutterwave_reservations
Revises: 20261207_orders_checkout
Create Date: 2026-12-08
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "20261208_flutterwave_reservations"
down_revision = "20261207_orders_checkout"
branch_labels = None
depends_on = None

ORDER_STATUSES = (
    "pending",
    "processing",
    "shipped",
    "delivered",
    "cancelled",
    "expired",
    "payment_review",
)
PAYMENT_STATUSES = ("unpaid", "paid", "review", "refunded")


def _status_check(column: str, values: tuple[str, ...]) -> str:
    """Build a database check expression for a constrained status field."""
    allowed_values = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({allowed_values})"


def upgrade() -> None:
    """Add stock holds, payment attempts, and the expanded order states."""
    bind = op.get_bind()
    dialect = bind.dialect.name

    product_columns = {
        column["name"] for column in inspect(bind).get_columns("products")
    }
    if "reserved_stock" not in product_columns:
        if dialect == "sqlite":
            with op.batch_alter_table("products") as batch_op:
                batch_op.add_column(
                    sa.Column(
                        "reserved_stock",
                        sa.Integer(),
                        nullable=False,
                        server_default="0",
                    )
                )
                batch_op.create_check_constraint(
                    "ck_products_reserved_stock_nonnegative",
                    "reserved_stock >= 0",
                )
                batch_op.create_check_constraint(
                    "ck_products_reserved_stock_lte_stock",
                    "stock >= reserved_stock",
                )
        else:
            op.add_column(
                "products",
                sa.Column(
                    "reserved_stock",
                    sa.Integer(),
                    nullable=False,
                    server_default="0",
                ),
            )
            op.create_check_constraint(
                "ck_products_reserved_stock_nonnegative",
                "products",
                "reserved_stock >= 0",
            )
            op.create_check_constraint(
                "ck_products_reserved_stock_lte_stock",
                "products",
                "stock >= reserved_stock",
            )

    order_columns = {column["name"] for column in inspect(bind).get_columns("orders")}
    if "reservation_expires_at" not in order_columns:
        if dialect == "sqlite":
            with op.batch_alter_table("orders") as batch_op:
                batch_op.drop_constraint("ck_orders_status", type_="check")
                batch_op.drop_constraint("ck_orders_payment_status", type_="check")
                batch_op.add_column(
                    sa.Column(
                        "reservation_expires_at",
                        sa.DateTime(timezone=True),
                        nullable=True,
                    )
                )
                batch_op.add_column(
                    sa.Column(
                        "payment_review_reason",
                        sa.String(length=255),
                        nullable=True,
                    )
                )
                batch_op.add_column(
                    sa.Column(
                        "currency",
                        sa.String(length=3),
                        nullable=False,
                        server_default="NGN",
                    )
                )
                batch_op.create_check_constraint(
                    "ck_orders_status",
                    _status_check("status", ORDER_STATUSES),
                )
                batch_op.create_check_constraint(
                    "ck_orders_payment_status",
                    _status_check(
                        "payment_status",
                        PAYMENT_STATUSES,
                    ),
                )
        else:
            op.drop_constraint("ck_orders_status", "orders", type_="check")
            op.drop_constraint("ck_orders_payment_status", "orders", type_="check")
            op.add_column(
                "orders",
                sa.Column("reservation_expires_at", sa.DateTime(timezone=True)),
            )
            op.add_column(
                "orders",
                sa.Column("payment_review_reason", sa.String(length=255)),
            )
            op.add_column(
                "orders",
                sa.Column(
                    "currency",
                    sa.String(length=3),
                    nullable=False,
                    server_default="NGN",
                ),
            )
            op.create_check_constraint(
                "ck_orders_status",
                "orders",
                _status_check("status", ORDER_STATUSES),
            )
            op.create_check_constraint(
                "ck_orders_payment_status",
                "orders",
                _status_check(
                    "payment_status",
                    PAYMENT_STATUSES,
                ),
            )

    op.execute(
        sa.text(
            """
            UPDATE products
            SET stock = stock + (
                SELECT COALESCE(SUM(order_items.quantity), 0)
                FROM order_items
                JOIN orders ON orders.id = order_items.order_id
                WHERE order_items.product_id = products.id
                  AND orders.status = 'pending'
                  AND orders.payment_status = 'unpaid'
            )
            WHERE id IN (
                SELECT order_items.product_id
                FROM order_items
                JOIN orders ON orders.id = order_items.order_id
                WHERE orders.status = 'pending'
                  AND orders.payment_status = 'unpaid'
                  AND order_items.product_id IS NOT NULL
            )
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE orders
            SET status = 'expired',
                reservation_expires_at = NULL,
                payment_review_reason = 'Legacy unpaid order expired during payment setup'
            WHERE status = 'pending' AND payment_status = 'unpaid'
            """
        )
    )

    tables = set(inspect(bind).get_table_names())
    if "payment_attempts" not in tables:
        op.create_table(
            "payment_attempts",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "order_id",
                sa.Integer(),
                sa.ForeignKey("orders.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("tx_ref", sa.String(length=100), nullable=False),
            sa.Column(
                "provider_transaction_id",
                sa.String(length=100),
                nullable=True,
            ),
            sa.Column("amount", sa.Numeric(20, 2), nullable=False),
            sa.Column("currency", sa.String(length=3), nullable=False),
            sa.Column("checkout_url", sa.Text(), nullable=True),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(
                "status IN ('initiated', 'successful', 'failed', 'review')",
                name="ck_payment_attempts_status",
            ),
            sa.CheckConstraint(
                "amount > 0",
                name="ck_payment_attempts_amount_positive",
            ),
            sa.UniqueConstraint(
                "provider_transaction_id",
                name="uq_payment_attempts_provider_transaction_id",
            ),
        )
        op.create_index(
            "ix_payment_attempts_order_id",
            "payment_attempts",
            ["order_id"],
        )
        op.create_index(
            "ix_payment_attempts_tx_ref",
            "payment_attempts",
            ["tx_ref"],
            unique=True,
        )


def downgrade() -> None:
    """Remove payment attempts and reservation fields from the schema."""
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "payment_attempts" in tables:
        op.drop_index("ix_payment_attempts_order_id", table_name="payment_attempts")
        op.drop_index("ix_payment_attempts_tx_ref", table_name="payment_attempts")
        op.drop_table("payment_attempts")

    if "orders" in tables:
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("orders") as batch_op:
                batch_op.drop_constraint("ck_orders_status", type_="check")
                batch_op.drop_constraint("ck_orders_payment_status", type_="check")
                batch_op.drop_column("reservation_expires_at")
                batch_op.drop_column("payment_review_reason")
                batch_op.drop_column("currency")
                batch_op.create_check_constraint(
                    "ck_orders_status",
                    "status IN ('pending', 'processing', 'shipped', "
                    "'delivered', 'cancelled')",
                )
                batch_op.create_check_constraint(
                    "ck_orders_payment_status",
                    "payment_status IN ('unpaid', 'paid')",
                )
        else:
            op.drop_constraint("ck_orders_status", "orders", type_="check")
            op.drop_constraint("ck_orders_payment_status", "orders", type_="check")
            op.drop_column("orders", "reservation_expires_at")
            op.drop_column("orders", "payment_review_reason")
            op.drop_column("orders", "currency")
            op.create_check_constraint(
                "ck_orders_status",
                "orders",
                "status IN ('pending', 'processing', 'shipped', "
                "'delivered', 'cancelled')",
            )
            op.create_check_constraint(
                "ck_orders_payment_status",
                "orders",
                "payment_status IN ('unpaid', 'paid')",
            )

    if "products" in tables:
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("products") as batch_op:
                batch_op.drop_constraint(
                    "ck_products_reserved_stock_nonnegative",
                    type_="check",
                )
                batch_op.drop_constraint(
                    "ck_products_reserved_stock_lte_stock",
                    type_="check",
                )
                batch_op.drop_column("reserved_stock")
        else:
            op.drop_constraint(
                "ck_products_reserved_stock_nonnegative",
                "products",
                type_="check",
            )
            op.drop_constraint(
                "ck_products_reserved_stock_lte_stock",
                "products",
                type_="check",
            )
            op.drop_column("products", "reserved_stock")
