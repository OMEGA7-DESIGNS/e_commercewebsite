"""Add order, payment state, delivery snapshot, and item snapshot tables.

Revision ID: 20261207_orders_checkout
Revises: 20261204_shopping_cart
Create Date: 2026-12-07
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "20261207_orders_checkout"
down_revision = "20261204_shopping_cart"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create order tables and indexes if they do not already exist."""
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "orders" not in tables:
        op.create_table(
            "orders",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.id"),
                nullable=False,
            ),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("payment_status", sa.String(length=20), nullable=False),
            sa.Column("recipient_name", sa.String(length=200), nullable=False),
            sa.Column("phone", sa.String(length=40), nullable=True),
            sa.Column("address_line_1", sa.String(length=255), nullable=False),
            sa.Column("address_line_2", sa.String(length=255), nullable=True),
            sa.Column("city", sa.String(length=100), nullable=False),
            sa.Column("region", sa.String(length=100), nullable=False),
            sa.Column("postal_code", sa.String(length=20), nullable=False),
            sa.Column("country", sa.String(length=100), nullable=False),
            sa.Column("total", sa.Numeric(20, 2), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(
                "status IN ('pending', 'processing', 'shipped', 'delivered', 'cancelled')",
                name="ck_orders_status",
            ),
            sa.CheckConstraint(
                "payment_status IN ('unpaid', 'paid')",
                name="ck_orders_payment_status",
            ),
            sa.CheckConstraint("total > 0", name="ck_orders_total_positive"),
        )

    tables = set(inspect(bind).get_table_names())
    if "order_items" not in tables:
        op.create_table(
            "order_items",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "order_id",
                sa.Integer(),
                sa.ForeignKey("orders.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "product_id",
                sa.Integer(),
                sa.ForeignKey("products.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("product_name", sa.String(length=200), nullable=False),
            sa.Column("quantity", sa.Integer(), nullable=False),
            sa.Column("unit_price", sa.Numeric(10, 2), nullable=False),
            sa.CheckConstraint(
                "quantity > 0",
                name="ck_order_items_quantity_positive",
            ),
            sa.CheckConstraint(
                "unit_price > 0",
                name="ck_order_items_unit_price_positive",
            ),
        )

    order_indexes = {index["name"] for index in inspect(bind).get_indexes("orders")}
    if "ix_orders_user_id" not in order_indexes:
        op.create_index("ix_orders_user_id", "orders", ["user_id"])

    item_indexes = {
        index["name"] for index in inspect(bind).get_indexes("order_items")
    }
    if "ix_order_items_order_id" not in item_indexes:
        op.create_index("ix_order_items_order_id", "order_items", ["order_id"])
    if "ix_order_items_product_id" not in item_indexes:
        op.create_index("ix_order_items_product_id", "order_items", ["product_id"])


def downgrade() -> None:
    """Drop order item storage and then order records."""
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "order_items" in tables:
        item_indexes = {
            index["name"] for index in inspect(bind).get_indexes("order_items")
        }
        if "ix_order_items_order_id" in item_indexes:
            op.drop_index("ix_order_items_order_id", table_name="order_items")
        if "ix_order_items_product_id" in item_indexes:
            op.drop_index("ix_order_items_product_id", table_name="order_items")
        op.drop_table("order_items")

    if "orders" in tables:
        order_indexes = {
            index["name"] for index in inspect(bind).get_indexes("orders")
        }
        if "ix_orders_user_id" in order_indexes:
            op.drop_index("ix_orders_user_id", table_name="orders")
        op.drop_table("orders")
