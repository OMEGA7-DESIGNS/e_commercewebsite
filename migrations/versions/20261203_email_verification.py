"""Require email verification for new accounts.

Revision ID: 20261203_email_verification
Revises: 20261202_categories
Create Date: 2026-12-03
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "20261203_email_verification"
down_revision = "20261202_categories"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Preserve existing accounts as verified and create verification-code storage."""
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "users" not in tables:
        raise RuntimeError("The users table must exist before email verification")

    user_columns = {column["name"] for column in inspect(bind).get_columns("users")}
    if "is_verified" not in user_columns:
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("users") as batch_op:
                batch_op.add_column(sa.Column("is_verified", sa.Boolean(), nullable=True))
        else:
            op.add_column(
                "users",
                sa.Column("is_verified", sa.Boolean(), nullable=True),
            )

        op.execute(sa.text("UPDATE users SET is_verified = true"))

        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("users") as batch_op:
                batch_op.alter_column(
                    "is_verified",
                    existing_type=sa.Boolean(),
                    nullable=False,
                    server_default=sa.false(),
                )
        else:
            op.alter_column(
                "users",
                "is_verified",
                existing_type=sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )

    if "email_verification_codes" not in tables:
        op.create_table(
            "email_verification_codes",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("code_hash", sa.String(length=64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index(
            "ix_email_verification_codes_user_id",
            "email_verification_codes",
            ["user_id"],
        )


def downgrade() -> None:
    """Drop verification-code storage and the user verification-status column."""
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "email_verification_codes" in tables:
        op.drop_index(
            "ix_email_verification_codes_user_id",
            table_name="email_verification_codes",
        )
        op.drop_table("email_verification_codes")

    if "users" in tables:
        user_columns = {column["name"] for column in inspect(bind).get_columns("users")}
        if "is_verified" in user_columns:
            if bind.dialect.name == "sqlite":
                with op.batch_alter_table("users") as batch_op:
                    batch_op.drop_column("is_verified")
            else:
                op.drop_column("users", "is_verified")
