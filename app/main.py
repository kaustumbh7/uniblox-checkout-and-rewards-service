from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text

from app import admin, carts, checkout, products
from app.db import transaction
from app.errors import install_handlers
from app.seed import seed_products


# Starlette requires the lifespan hook to be async; the work inside it is plain sync code.
@asynccontextmanager
async def lifespan(app: FastAPI):
    with transaction() as s:
        seed_products(s)
    yield


app = FastAPI(title="Checkout and Rewards Service", lifespan=lifespan)
install_handlers(app)
app.include_router(products.router)
app.include_router(carts.router)
app.include_router(checkout.router)
app.include_router(admin.router)


@app.get("/health")
def health():
    with transaction() as s:
        s.execute(text("SELECT 1"))
    return {"status": "ok"}
