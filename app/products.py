from fastapi import APIRouter
from sqlalchemy import select

from app.db import transaction
from app.errors import ApiError
from app.models import Product
from app.schemas import ProductId, ProductUpdate

router = APIRouter()


def product_response(product: Product) -> dict:
    return {"id": product.id, "name": product.name,
            "price_cents": product.price_cents, "stock": product.stock}


@router.get("/products", tags=["shop"])
def list_products():
    with transaction() as s:
        result = [product_response(p) for p in s.scalars(select(Product).order_by(Product.id))]
    return result


@router.patch("/admin/products/{product_id}", tags=["admin"])
def update_product(product_id: ProductId, body: ProductUpdate):
    with transaction() as s:
        product = s.get(Product, product_id, with_for_update=True)
        if product is None:
            raise ApiError(404, "PRODUCT_NOT_FOUND", f"Product {product_id} does not exist.")
        if body.price_cents is not None:
            product.price_cents = body.price_cents
        if body.stock is not None:
            product.stock = body.stock
        result = product_response(product)
    return result
