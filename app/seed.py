from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Product

PRODUCTS = [
    {"id": 1, "name": "Mechanical Keyboard", "price_cents": 8999, "stock": 50},
    {"id": 2, "name": "Wireless Mouse", "price_cents": 2499, "stock": 100},
    {"id": 3, "name": "USB-C Hub", "price_cents": 4599, "stock": 40},
    {"id": 4, "name": "27-inch Monitor", "price_cents": 32900, "stock": 15},
    {"id": 5, "name": "Limited Edition Desk Mat", "price_cents": 1999, "stock": 3},
]


def seed_products(session: Session) -> None:
    # ON CONFLICT DO NOTHING: several instances starting at once can all run this safely,
    # and a restart never resets stock or prices that have since changed.
    session.execute(insert(Product).values(PRODUCTS).on_conflict_do_nothing(index_elements=["id"]))
