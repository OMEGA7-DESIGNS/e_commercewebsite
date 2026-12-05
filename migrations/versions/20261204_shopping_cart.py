"""Create persistent user carts and their product items.

Revision ID: 20261204_shopping_cart
Revises: 20261203_email_verification
Create Date: 2026-12-04
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "20261204_shopping_cart"
down_revision = "20261203_email_verification"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create cart tables, constraints, and lookup indexes if missing."""
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "carts" not in tables:
        op.create_table(
            "carts",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("user_id", name="uq_carts_user_id"),
        )

    tables = set(inspect(bind).get_table_names())
    if "cart_items" not in tables:
        op.create_table(
            "cart_items",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "cart_id",
                sa.Integer(),
                sa.ForeignKey("carts.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "product_id",
                sa.Integer(),
                sa.ForeignKey("products.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("quantity", sa.Integer(), nullable=False),
            sa.CheckConstraint(
                "quantity > 0",
                name="ck_cart_items_quantity_positive",
            ),
            sa.UniqueConstraint(
                "cart_id",
                "product_id",
                name="uq_cart_items_cart_id_product_id",
            ),
        )

    indexes = {index["name"] for index in inspect(bind).get_indexes("cart_items")}
    if "ix_cart_items_cart_id" not in indexes:
        op.create_index("ix_cart_items_cart_id", "cart_items", ["cart_id"])
    if "ix_cart_items_product_id" not in indexes:
        op.create_index("ix_cart_items_product_id", "cart_items", ["product_id"])


def downgrade() -> None:
    """Drop cart item storage and then the owning cart table."""
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "cart_items" in tables:
        indexes = {
            index["name"] for index in inspect(bind).get_indexes("cart_items")
        }
        if "ix_cart_items_cart_id" in indexes:
            op.drop_index("ix_cart_items_cart_id", table_name="cart_items")
        if "ix_cart_items_product_id" in indexes:
            op.drop_index("ix_cart_items_product_id", table_name="cart_items")
        op.drop_table("cart_items")
    if "carts" in tables:
        op.drop_table("carts")
