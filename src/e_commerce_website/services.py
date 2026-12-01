from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import Product, User
from .schemas import LoginRequest, ProductCreate, ProductUpdate, RegisterRequest
from .security import SecurityService


class AuthService:
    def __init__(self, db: Session, security: SecurityService) -> None:
        self._db = db
        self._security = security

    def register(self, payload: RegisterRequest) -> User:
        email = str(payload.email).strip().lower()
        existing_user = self._db.scalar(select(User).where(User.email == email))
        if existing_user is not None:
            raise self._duplicate_email_error()

        admin_key = payload.admin_key.get_secret_value() if payload.admin_key else None
        user = User(
            email=email,
            password_hash=self._security.hash_password(
                payload.password.get_secret_value()
            ),
            is_admin=self._security.is_admin_registration(email, admin_key),
        )
        self._db.add(user)
        try:
            self._db.commit()
        except IntegrityError:
            self._db.rollback()
            raise self._duplicate_email_error() from None
        self._db.refresh(user)
        return user

    def login(self, payload: LoginRequest) -> str:
        email = str(payload.email).strip().lower()
        user = self._db.scalar(select(User).where(User.email == email))
        password = payload.password.get_secret_value()
        if user is None or not self._security.verify_password(
            password, user.password_hash
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return self._security.create_access_token(user.id)

    @staticmethod
    def _duplicate_email_error() -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        )


class ProductService:
    def __init__(self, db: Session) -> None:
        self._db = db

    def list_products(self, offset: int, limit: int) -> list[Product]:
        return list(
            self._db.scalars(
                select(Product).order_by(Product.id).offset(offset).limit(limit)
            ).all()
        )

    def get_product(self, product_id: int) -> Product:
        product = self._db.get(Product, product_id)
        if product is None:
            raise self._product_not_found_error()
        return product

    def create_product(self, payload: ProductCreate) -> Product:
        product = Product(**payload.model_dump())
        self._db.add(product)
        self._db.commit()
        self._db.refresh(product)
        return product

    def update_product(self, product_id: int, payload: ProductUpdate) -> Product:
        product = self.get_product(product_id)
        for field, value in payload.model_dump(exclude_unset=True).items():
            setattr(product, field, value)
        self._db.commit()
        self._db.refresh(product)
        return product

    def delete_product(self, product_id: int) -> None:
        product = self.get_product(product_id)
        self._db.delete(product)
        self._db.commit()

    @staticmethod
    def _product_not_found_error() -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )
