"""Initial schema.

Every constraint is named so DECISIONS.md can point at the one that backs each invariant.

Revision ID: 0001
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def created_at():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                     server_default=sa.func.now())


def upgrade() -> None:
    op.create_table(
        "products",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("price_cents", sa.BigInteger, nullable=False),
        sa.Column("stock", sa.Integer, nullable=False),
        sa.CheckConstraint("price_cents > 0", name="ck_products_price_positive"),
        sa.CheckConstraint("stock >= 0", name="ck_products_stock_non_negative"),
    )

    op.create_table(
        "carts",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("status", sa.Text, nullable=False, server_default="OPEN"),
        created_at(),
        sa.CheckConstraint("status IN ('OPEN', 'CHECKED_OUT')", name="ck_carts_status"),
    )

    op.create_table(
        "cart_items",
        sa.Column("cart_id", UUID(as_uuid=True), sa.ForeignKey("carts.id"), nullable=False),
        sa.Column("product_id", sa.Integer, sa.ForeignKey("products.id"), nullable=False),
        sa.Column("quantity", sa.Integer, nullable=False),
        sa.PrimaryKeyConstraint("cart_id", "product_id", name="pk_cart_items"),
        sa.CheckConstraint("quantity BETWEEN 1 AND 1000", name="ck_cart_items_quantity_range"),
    )

    op.create_table(
        "orders",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("cart_id", UUID(as_uuid=True), sa.ForeignKey("carts.id"), nullable=False),
        sa.Column("idempotency_key", sa.Text, nullable=False),
        sa.Column("coupon_code", sa.Text, nullable=True),
        sa.Column("discount_percent", sa.Integer, nullable=True),
        sa.Column("expected_total_cents", sa.BigInteger, nullable=False),
        sa.Column("subtotal_cents", sa.BigInteger, nullable=False),
        sa.Column("discount_cents", sa.BigInteger, nullable=False),
        sa.Column("total_cents", sa.BigInteger, nullable=False),
        created_at(),
        sa.UniqueConstraint("cart_id", name="uq_orders_cart_id"),
        sa.UniqueConstraint("coupon_code", name="uq_orders_coupon_code"),
        sa.CheckConstraint("discount_cents BETWEEN 0 AND subtotal_cents",
                           name="ck_orders_discount_range"),
        sa.CheckConstraint("total_cents = subtotal_cents - discount_cents",
                           name="ck_orders_total_is_subtotal_minus_discount"),
    )

    op.create_table(
        "order_items",
        sa.Column("order_id", UUID(as_uuid=True), sa.ForeignKey("orders.id"), nullable=False),
        sa.Column("product_id", sa.Integer, sa.ForeignKey("products.id"), nullable=False),
        sa.Column("product_name", sa.Text, nullable=False),
        sa.Column("unit_price_cents", sa.BigInteger, nullable=False),
        sa.Column("quantity", sa.Integer, nullable=False),
        sa.Column("line_total_cents", sa.BigInteger, nullable=False),
        sa.PrimaryKeyConstraint("order_id", "product_id", name="pk_order_items"),
    )

    op.create_table(
        "coupons",
        sa.Column("id", sa.Integer, sa.Identity(), primary_key=True),
        sa.Column("code", sa.Text, nullable=False),
        sa.Column("milestone", sa.Integer, nullable=False),
        sa.Column("discount_percent", sa.Integer, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default="AVAILABLE"),
        sa.Column("redeemed_order_id", UUID(as_uuid=True), sa.ForeignKey("orders.id"),
                  nullable=True),
        created_at(),
        sa.Column("redeemed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("code", name="uq_coupons_code"),
        sa.UniqueConstraint("milestone", name="uq_coupons_milestone"),
        sa.UniqueConstraint("redeemed_order_id", name="uq_coupons_redeemed_order_id"),
        sa.CheckConstraint("discount_percent BETWEEN 1 AND 100",
                           name="ck_coupons_discount_percent_range"),
        sa.CheckConstraint("status IN ('AVAILABLE', 'REDEEMED')", name="ck_coupons_status"),
        sa.CheckConstraint("(status = 'REDEEMED') = (redeemed_order_id IS NOT NULL)",
                           name="ck_coupons_redeemed_has_order"),
    )


def downgrade() -> None:
    for table in ["coupons", "order_items", "orders", "cart_items", "carts", "products"]:
        op.drop_table(table)
