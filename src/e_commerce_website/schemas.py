"""Pydantic request and response models for the API."""

import re
from datetime import datetime
from decimal import Decimal

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)


class RegisterRequest(BaseModel):
    """Validate account registration details and optional admin bootstrap key."""

    email: EmailStr
    password: SecretStr = Field(min_length=8, max_length=128, repr=False)
    admin_key: SecretStr | None = Field(default=None, repr=False)


class LoginRequest(BaseModel):
    """Validate credentials submitted for login."""

    email: EmailStr
    password: SecretStr = Field(repr=False)


class EmailVerificationRequest(BaseModel):
    """Validate an email address requesting a verification code."""

    email: EmailStr


class EmailVerificationConfirm(BaseModel):
    """Validate an email-verification code submission."""

    email: EmailStr
    code: SecretStr = Field(repr=False)

    @field_validator("code", mode="before")
    @classmethod
    def validate_code(cls, value: str | SecretStr) -> str:
        """Require the submitted verification code to contain six digits."""
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if not isinstance(value, str) or re.fullmatch(r"\d{6}", value) is None:
            raise ValueError("Verification code must contain exactly six digits")
        return value


class EmailVerificationResponse(BaseModel):
    """Return a status message from an email-verification operation."""

    message: str


class PasswordResetRequest(BaseModel):
    """Validate an email address requesting a password-reset code."""

    email: EmailStr


class PasswordResetConfirm(BaseModel):
    """Validate a password-reset code and the replacement password."""

    email: EmailStr
    code: SecretStr = Field(repr=False)
    new_password: SecretStr = Field(min_length=8, max_length=128, repr=False)

    @field_validator("code", mode="before")
    @classmethod
    def validate_code(cls, value: str | SecretStr) -> str:
        """Require the submitted password-reset code to contain six digits."""
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if not isinstance(value, str) or re.fullmatch(r"\d{6}", value) is None:
            raise ValueError("Reset code must contain exactly six digits")
        return value


class PasswordResetResponse(BaseModel):
    """Return a status message from a password-reset operation."""

    message: str


class UserResponse(BaseModel):
    """Expose public account fields without returning credential material."""

    id: int
    email: EmailStr
    is_admin: bool
    is_verified: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TokenResponse(BaseModel):
    """Represent access and refresh tokens returned to a client."""

    access_token: str
    refresh_token: str = Field(repr=False)
    expires_in: int
    token_type: str = "bearer"


class RefreshTokenRequest(BaseModel):
    """Validate a refresh token submitted for rotation or logout."""

    refresh_token: SecretStr = Field(repr=False)


class ProductCreate(BaseModel):
    """Validate fields required to create a catalog product."""

    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    category_id: int | None = Field(default=None, ge=1)
    price: Decimal = Field(gt=0, max_digits=10, decimal_places=2)
    stock: int = Field(default=0, ge=0)


class ProductUpdate(BaseModel):
    """Validate a partial update to a catalog product."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    category_id: int | None = Field(default=None, ge=1)
    price: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    stock: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_changes(self):
        """Reject empty updates and nulls for required product fields."""
        if not self.model_fields_set:
            raise ValueError("At least one product field must be provided")
        for field in ("name", "price", "stock"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class ProductResponse(BaseModel):
    """Expose product catalog fields in API responses."""

    id: int
    name: str
    description: str | None
    category_id: int | None
    price: Decimal
    stock: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CategoryCreate(BaseModel):
    """Validate and normalize a new category name."""

    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        """Trim surrounding whitespace and reject blank category names."""
        normalized = value.strip()
        if not normalized:
            raise ValueError("Category name cannot be blank")
        return normalized


class CategoryUpdate(CategoryCreate):
    """Validate a category rename using the category-creation rules."""

    pass


class CategoryResponse(BaseModel):
    """Expose category fields in API responses."""

    id: int
    name: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CartItemAdd(BaseModel):
    """Validate a product and positive quantity to add to a cart."""

    product_id: int = Field(ge=1)
    quantity: int = Field(gt=0)


class CartItemUpdate(BaseModel):
    """Validate a positive replacement quantity for a cart item."""

    quantity: int = Field(gt=0)


class CartItemResponse(BaseModel):
    """Expose current product details and calculated totals for a cart item."""

    product_id: int
    product_name: str
    quantity: int
    unit_price: Decimal
    line_total: Decimal
    available_stock: int
    is_available: bool


class CartResponse(BaseModel):
    """Return all cart items and their current-price subtotal."""

    items: list[CartItemResponse]
    subtotal: Decimal
