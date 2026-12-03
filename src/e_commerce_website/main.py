from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from .auth import router as auth_router
from .database import create_tables
from .routes import categories_router, router as products_router


@asynccontextmanager
async def lifespan(_: FastAPI):
    create_tables()
    yield


app = FastAPI(title="E-commerce API", version="0.1.0", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(products_router)
app.include_router(categories_router)


@app.get("/health", tags=["health"])
def health_check() -> dict[str, str]:
    return {"status": "ok"}


def main() -> None:
    uvicorn.run("e_commerce_website.main:app", host="127.0.0.1", port=8000)
