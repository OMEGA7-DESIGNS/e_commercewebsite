"""FastAPI application setup and the local Uvicorn entry point."""

from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from .auth import router as auth_router
from .cart_routes import cart_router
from .database import create_tables
from .order_routes import admin_orders_router, orders_router, payment_router
from .routes import categories_router, router as products_router
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from .rate_limiter import limiter


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Create database tables when the application starts."""
    create_tables()
    yield


app = FastAPI(title="E-commerce API", version="0.1.0", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(products_router)
app.include_router(categories_router)
app.include_router(cart_router)
app.include_router(orders_router)
app.include_router(admin_orders_router)
app.include_router(payment_router)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


@app.get("/health", tags=["health"])
def health_check() -> dict[str, str]:
    """Return a simple liveness response for health checks."""
    return {"status": "ok"}


def main() -> None:
    """Run the API locally with Uvicorn."""
    uvicorn.run("e_commerce_website.main:app", host="127.0.0.1", port=8000)
