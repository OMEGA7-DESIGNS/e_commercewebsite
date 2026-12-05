"""Add categories and link products to them.

Revision ID: 20261202_categories
Revises: 20261201_initial
Create Date: 2026-12-02
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "20261202_categories"
down_revision = "20261201_initial"
branch_labels = None
depends_on = None

FOREIGN_KEY_NAME = "fk_products_category_id_categories"
INDEX_NAME = "ix_products_category_id"


def upgrade() -> None:
    """Create categories and add the nullable product-to-category relationship."""
    bind = op.get_bind()
    inspector = inspect(bind)
    tables = set(inspector.get_table_names())

    if "categories" not in tables:
        op.create_table(
            "categories",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(length=100), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
            ),
        )

    category_indexes = {
        index["name"] for index in inspect(bind).get_indexes("categories")
    }
    if "ix_categories_name" not in category_indexes:
        op.create_index(
            "ix_categories_name",
            "categories",
            ["name"],
            unique=True,
        )

    if "products" not in tables:
        return

    inspector = inspect(bind)
    product_columns = {column["name"] for column in inspector.get_columns("products")}
    foreign_keys = inspector.get_foreign_keys("products")
    if "category_id" not in product_columns:
        category_column = sa.Column("category_id", sa.Integer(), nullable=True)
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("products") as batch_op:
                batch_op.add_column(category_column)
                batch_op.create_foreign_key(
                    FOREIGN_KEY_NAME,
                    "categories",
                    ["category_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
        else:
            op.add_column("products", category_column)
            op.create_foreign_key(
                FOREIGN_KEY_NAME,
                "products",
                "categories",
                ["category_id"],
                ["id"],
                ondelete="SET NULL",
            )
    elif not any(
        foreign_key["constrained_columns"] == ["category_id"]
        and foreign_key["referred_table"] == "categories"
        for foreign_key in foreign_keys
    ):
        op.create_foreign_key(
            FOREIGN_KEY_NAME,
            "products",
            "categories",
            ["category_id"],
            ["id"],
            ondelete="SET NULL",
        )

    indexes = {index["name"] for index in inspect(bind).get_indexes("products")}
    if INDEX_NAME not in indexes:
        op.create_index(INDEX_NAME, "products", ["category_id"])


def downgrade() -> None:
    """Remove the product category relationship and category table if present."""
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "products" in tables:
        product_columns = {
            column["name"] for column in inspect(bind).get_columns("products")
        }
        if "category_id" in product_columns:
            indexes = {
                index["name"] for index in inspect(bind).get_indexes("products")
            }
            if INDEX_NAME in indexes:
                op.drop_index(INDEX_NAME, table_name="products")

            foreign_keys = {
                foreign_key["name"]
                for foreign_key in inspect(bind).get_foreign_keys("products")
            }
            if FOREIGN_KEY_NAME in foreign_keys:
                if bind.dialect.name == "sqlite":
                    with op.batch_alter_table("products") as batch_op:
                        batch_op.drop_constraint(FOREIGN_KEY_NAME, type_="foreignkey")
                        batch_op.drop_column("category_id")
                else:
                    op.drop_constraint(
                        FOREIGN_KEY_NAME,
                        "products",
                        type_="foreignkey",
                    )
                    op.drop_column("products", "category_id")
            elif bind.dialect.name == "sqlite":
                with op.batch_alter_table("products") as batch_op:
                    batch_op.drop_column("category_id")
            else:
                op.drop_column("products", "category_id")

    if "categories" in tables:
        op.drop_index("ix_categories_name", table_name="categories")
        op.drop_table("categories")
