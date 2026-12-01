from fastapi import FastAPI
from sqlalchemy import text

from app.db import transaction
from app.errors import install_handlers

app = FastAPI(title="Checkout and Rewards Service")
install_handlers(app)


@app.get("/health")
def health():
    with transaction() as s:
        s.execute(text("SELECT 1"))
    return {"status": "ok"}
