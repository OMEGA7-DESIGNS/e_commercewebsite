"""Public product and category API routes."""

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status, UploadFile, File
from sqlalchemy.orm import Session
from typing import Literal
from .database import get_db
from .models import Category, Product, User
from .schemas import (
    CategoryCreate,
    CategoryResponse,
    CategoryUpdate,
    ProductCreate,
    ProductResponse,
    ProductUpdate,
)
from .security import require_admin
from .services import CategoryService, ProductService

router = APIRouter(prefix="/products", tags=["products"])
categories_router = APIRouter(prefix="/categories", tags=["categories"])


def get_product_service(db: Session = Depends(get_db)) -> ProductService:
    """Create the product service for the current request session."""
    return ProductService(db)


def get_category_service(db: Session = Depends(get_db)) -> CategoryService:
    """Create the category service for the current request session."""
    return CategoryService(db)

@router.get("", response_model=list[ProductResponse])
def list_products(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    search: str | None = Query(default=None, max_length=100),
    min_price: Decimal | None = Query(default=None, ge=0),
    max_price: Decimal | None = Query(default=None, ge=0),
    in_stock_only: bool = Query(default=False),
    category_id: int | None = Query(default=None, ge=1),
    sort_by: Literal["newest", "price", "name"] = Query(default="newest"),
    order: Literal["asc", "desc"] = Query(default="desc"),
    service: ProductService = Depends(get_product_service),
) -> list[Product]:
    """List products matching search, price, stock and category filters."""
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="min_price cannot be greater than max_price",
        )
    return service.list_products(
        offset=offset,
        limit=limit,
        search=search,
        min_price=min_price,
        max_price=max_price,
        in_stock_only=in_stock_only,
        category_id=category_id,
        sort_by=sort_by,
        order=order,
    )

@router.get("/{product_id}", response_model=ProductResponse)
def get_product(
    product_id: int,
    service: ProductService = Depends(get_product_service),
) -> Product:
    """Return one product by its identifier."""
    return service.get_product(product_id)


@router.post(
    "",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_product(
    payload: ProductCreate,
    service: ProductService = Depends(get_product_service),
    _: User = Depends(require_admin),
) -> Product:
    """Create a product; administrator access is required."""
    return service.create_product(payload)

@router.put("/{product_id}/image", response_model=ProductResponse)
def upload_product_image(
    product_id: int,
    file: UploadFile = File(...),
    service: ProductService = Depends(get_product_service),
    _: User = Depends(require_admin),
) -> Product:
    """Upload or replace a product's image (admin only)."""
    return service.set_product_image(product_id, file)


@router.patch("/{product_id}", response_model=ProductResponse)
def update_product(
    product_id: int,
    payload: ProductUpdate,
    service: ProductService = Depends(get_product_service),
    _: User = Depends(require_admin),
) -> Product:
    """Update selected product fields; administrator access is required."""
    return service.update_product(product_id, payload)


@router.delete("/{product_id}/image", response_model=ProductResponse)
def delete_product_image(
    product_id: int,
    service: ProductService = Depends(get_product_service),
    _: User = Depends(require_admin),
) -> Product:
    """Remove a product's image (admin only)."""
    return service.remove_product_image(product_id)

@router.delete(
    "/{product_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_product(
    product_id: int,
    service: ProductService = Depends(get_product_service),
    _: User = Depends(require_admin),
) -> Response:
    """Delete a product; administrator access is required."""
    service.delete_product(product_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@categories_router.get("", response_model=list[CategoryResponse])
def list_categories(
    service: CategoryService = Depends(get_category_service),
) -> list[Category]:
    """Return all categories."""
    return service.list_categories()


@categories_router.get("/{category_id}", response_model=CategoryResponse)
def get_category(
    category_id: int,
    service: CategoryService = Depends(get_category_service),
) -> Category:
    """Return one category by its identifier."""
    return service.get_category(category_id)


@categories_router.post(
    "",
    response_model=CategoryResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_category(
    payload: CategoryCreate,
    service: CategoryService = Depends(get_category_service),
    _: User = Depends(require_admin),
) -> Category:
    """Create a category; administrator access is required."""
    return service.create_category(payload)


@categories_router.patch("/{category_id}", response_model=CategoryResponse)
def update_category(
    category_id: int,
    payload: CategoryUpdate,
    service: CategoryService = Depends(get_category_service),
    _: User = Depends(require_admin),
) -> Category:
    """Rename a category; administrator access is required."""
    return service.update_category(category_id, payload)


@categories_router.delete(
    "/{category_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_category(
    category_id: int,
    service: CategoryService = Depends(get_category_service),
    _: User = Depends(require_admin),
) -> Response:
    """Delete a category; administrator access is required."""
    service.delete_category(category_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
