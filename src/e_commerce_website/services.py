"""Business logic for authentication, account recovery, and catalog operations."""

import logging
import secrets
import smtplib
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hmac import compare_digest

from fastapi import HTTPException, status, UploadFile
from .config import Settings, get_settings
from .image_storage import ImageStorage
from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .email_service import SMTPEmailService
from .models import (
    Cart,
    CartItem,
    Category,
    EmailVerificationCode,
    OrderItem,
    PasswordResetCode,
    Product,
    RefreshToken,
    User,
)
from .schemas import (
    CartItemAdd,
    CartItemResponse,
    CartItemUpdate,
    CartResponse,
    CategoryCreate,
    CategoryUpdate,
    EmailVerificationConfirm,
    LoginRequest,
    PasswordResetConfirm,
    ProductCreate,
    ProductUpdate,
    RegisterRequest,
    RefreshTokenRequest,
    TokenResponse,
    ProductCreate,
)
from .security import SecurityService

logger = logging.getLogger(__name__)


class EmailVerificationService:
    """Issue, validate, and consume account email-verification codes."""

    CODE_TTL = timedelta(minutes=30)
    REQUEST_COOLDOWN = timedelta(minutes=1)
    MAX_ATTEMPTS = 5

    def __init__(
        self,
        db: Session,
        security: SecurityService,
        email_service: SMTPEmailService,
    ) -> None:
        """Store dependencies used for code persistence, hashing, and delivery."""
        self._db = db
        self._security = security
        self._email_service = email_service

    def request_code(self, email: str) -> None:
        """Send a code to an existing unverified account when eligible."""
        self._validate_email_configuration()
        normalized_email = email.strip().lower()
        user = self._db.scalar(
            select(User).where(User.email == normalized_email).with_for_update()
        )
        if user is None or user.is_verified:
            return
        self.send_code(user)

    def send_code(self, user: User) -> None:
        """Create and deliver a time-limited code while enforcing resend cooldown."""
        self._validate_email_configuration()
        now = datetime.now(UTC)
        latest_code = self._db.scalar(
            select(EmailVerificationCode)
            .where(EmailVerificationCode.user_id == user.id)
            .order_by(EmailVerificationCode.created_at.desc())
            .limit(1)
        )
        if (
            latest_code is not None
            and now - self._as_utc(latest_code.created_at) < self.REQUEST_COOLDOWN
        ):
            return

        self._db.execute(
            delete(EmailVerificationCode).where(
                EmailVerificationCode.user_id == user.id
            )
        )
        code = f"{secrets.randbelow(1_000_000):06d}"
        verification_code = EmailVerificationCode(
            user_id=user.id,
            code_hash=self._security.hash_email_verification_code(user.email, code),
            expires_at=now + self.CODE_TTL,
        )
        self._db.add(verification_code)
        self._db.commit()

        try:
            self._email_service.send_email_verification_code(user.email, code)
        except OSError, smtplib.SMTPException:
            logger.exception("Could not deliver email verification code")
            verification_code.consumed_at = datetime.now(UTC)
            self._db.commit()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "Verification email could not be sent. "
                    "Request another code after email delivery is available."
                ),
            ) from None

    def confirm(self, payload: EmailVerificationConfirm) -> None:
        """Verify a submitted code and mark its account as verified."""
        email = str(payload.email).strip().lower()
        user = self._db.scalar(
            select(User).where(User.email == email).with_for_update()
        )
        verification_code = None
        if user is not None and not user.is_verified:
            verification_code = self._db.scalar(
                select(EmailVerificationCode)
                .where(
                    EmailVerificationCode.user_id == user.id,
                    EmailVerificationCode.consumed_at.is_(None),
                )
                .order_by(EmailVerificationCode.created_at.desc())
                .limit(1)
                .with_for_update()
            )

        now = datetime.now(UTC)
        if (
            user is None
            or user.is_verified
            or verification_code is None
            or self._as_utc(verification_code.expires_at) <= now
            or verification_code.attempts >= self.MAX_ATTEMPTS
        ):
            raise self._invalid_code_error()

        code = payload.code.get_secret_value()
        expected_hash = self._security.hash_email_verification_code(email, code)
        if not compare_digest(verification_code.code_hash, expected_hash):
            verification_code.attempts += 1
            if verification_code.attempts >= self.MAX_ATTEMPTS:
                verification_code.consumed_at = now
            self._db.commit()
            raise self._invalid_code_error()

        user.is_verified = True
        verification_code.consumed_at = now
        self._db.execute(
            update(EmailVerificationCode)
            .where(
                EmailVerificationCode.user_id == user.id,
                EmailVerificationCode.id != verification_code.id,
                EmailVerificationCode.consumed_at.is_(None),
            )
            .values(consumed_at=now)
        )
        self._db.commit()

    def _validate_email_configuration(self) -> None:
        """Translate missing delivery configuration into an API service error."""
        try:
            self._email_service.validate_configuration()
        except RuntimeError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Email delivery is not configured",
            ) from None

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        """Normalize a database datetime to timezone-aware UTC."""
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @staticmethod
    def _invalid_code_error() -> HTTPException:
        """Build the generic error returned for invalid or expired codes."""
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired email verification code",
        )


class AuthService:
    """Register accounts and authenticate verified users."""

    MAX_FAILED_ATTEMPTS = 5
    LOCK_MINUTES = [30, 120, 1440]

    def __init__(
        self,
        db: Session,
        security: SecurityService,
        email_verification: EmailVerificationService,
    ) -> None:
        """Store database, security, and verification dependencies."""
        self._db = db
        self._security = security
        self._email_verification = email_verification

    def register(self, payload: RegisterRequest) -> User:
        """Create an account and send its initial email-verification code."""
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

        # The account already exists, so a failed email must not fail the signup.
        try:
            self._email_verification.send_code(user)
        except HTTPException:
            logger.warning(
                "Account %s was created but the verification email was not sent",
                user.id,
            )
        return user

    def login(self, payload: LoginRequest) -> TokenResponse:
        """Validate credentials with progressive lockout and issue tokens."""
        email = str(payload.email).strip().lower()
        password = payload.password.get_secret_value()
        user = self._db.scalar(
            select(User).where(User.email == email).with_for_update()
        )

        now = datetime.now(UTC)

        if user is not None and user.locked_until is not None:
            locked_until = self._as_utc(user.locked_until)
            if locked_until > now:
                retry_after = int((locked_until - now).total_seconds())
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many failed login attempts. Try again later.",
                    headers={"Retry-After": str(retry_after)},
                )
        if user is None:
            self._security.verify_dummy_password(password)
            raise self._invalid_credentials_error()

        if not self._security.verify_password(password, user.password_hash):
            user.failed_login_attempts += 1
            if user.failed_login_attempts >= self.MAX_FAILED_ATTEMPTS:
                level = min(user.lockout_level, len(self.LOCK_MINUTES) - 1)
                user.locked_until = now + timedelta(minutes=self.LOCK_MINUTES[level])
                user.lockout_level += 1
                user.failed_login_attempts = 0
            self._db.commit()  # commit BEFORE raising, or the count is lost
            raise self._invalid_credentials_error()

        user.failed_login_attempts = 0
        user.lockout_level = 0
        user.locked_until = None
        self._db.commit()

        if not user.is_verified:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Verify your email address before logging in",
            )
        return RefreshTokenService(self._db, self._security).issue(user.id)


    def change_password(
        self,
        user_id: int,
        current_password: str,
        new_password: str,
    ) -> None:
        """Change a user's password and revoke all of their refresh tokens."""
        user = self._db.scalar(
            select(User).where(User.id == user_id).with_for_update()
        )
        if user is None:
            raise self._invalid_credentials_error()
        if not self._security.verify_password(current_password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current password is incorrect",
            )
        if self._security.verify_password(new_password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="New password must be different from the current password",
            )

        user.password_hash = self._security.hash_password(new_password)
        self._db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user.id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(UTC))
        )
        self._db.commit()
    @staticmethod
    def _invalid_credentials_error() -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    @staticmethod
    def _duplicate_email_error() -> HTTPException:
        """Build the conflict error used when an email is already registered."""
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        )

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        """Normalize a database datetime to timezone-aware UTC."""
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class RefreshTokenService:
    """Issue, rotate, and revoke persistent refresh-token families."""

    TOKEN_TTL = timedelta(days=30)
    ACCESS_TOKEN_TTL_SECONDS = 30 * 60

    def __init__(self, db: Session, security: SecurityService) -> None:
        """Store the database session and token-security dependency."""
        self._db = db
        self._security = security

    def issue(self, user_id: int) -> TokenResponse:
        """Create the initial refresh token and associated access token."""
        refresh_token = secrets.token_urlsafe(48)
        now = datetime.now(UTC)
        token_record = RefreshToken(
            user_id=user_id,
            token_hash=self._security.hash_refresh_token(refresh_token),
            family_id=secrets.token_urlsafe(24),
            expires_at=now + self.TOKEN_TTL,
        )
        self._db.add(token_record)
        self._db.commit()
        return self._token_response(user_id, refresh_token)

    def rotate(self, payload: RefreshTokenRequest) -> TokenResponse:
        """Consume a refresh token and issue its replacement in the same family."""
        token = payload.refresh_token.get_secret_value()
        token_record = self._db.scalar(
            select(RefreshToken)
            .where(RefreshToken.token_hash == self._security.hash_refresh_token(token))
            .with_for_update()
        )
        if token_record is None:
            raise self._invalid_token_error()

        now = datetime.now(UTC)
        if token_record.revoked_at is not None:
            self._revoke_family(token_record.family_id, now)
            self._db.commit()
            raise self._invalid_token_error()
        if self._as_utc(token_record.expires_at) <= now:
            token_record.revoked_at = now
            self._db.commit()
            raise self._invalid_token_error()

        user = self._db.get(User, token_record.user_id)
        if user is None:
            token_record.revoked_at = now
            self._db.commit()
            raise self._invalid_token_error()

        token_record.revoked_at = now
        new_token = secrets.token_urlsafe(48)
        self._db.add(
            RefreshToken(
                user_id=user.id,
                token_hash=self._security.hash_refresh_token(new_token),
                family_id=token_record.family_id,
                expires_at=now + self.TOKEN_TTL,
            )
        )
        self._db.commit()
        return self._token_response(user.id, new_token)

    def revoke(self, payload: RefreshTokenRequest) -> None:
        """Revoke all active tokens belonging to the submitted token family."""
        token_hash = self._security.hash_refresh_token(
            payload.refresh_token.get_secret_value()
        )
        token_record = self._db.scalar(
            select(RefreshToken)
            .where(RefreshToken.token_hash == token_hash)
            .with_for_update()
        )
        if token_record is not None:
            self._revoke_family(token_record.family_id, datetime.now(UTC))
            self._db.commit()

    def _revoke_family(self, family_id: str, revoked_at: datetime) -> None:
        """Mark every active token in a family as revoked."""
        family_tokens = self._db.scalars(
            select(RefreshToken)
            .where(
                RefreshToken.family_id == family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .with_for_update()
        ).all()
        for token in family_tokens:
            token.revoked_at = revoked_at

    def _token_response(self, user_id: int, refresh_token: str) -> TokenResponse:
        """Build a response containing a new access token and refresh token."""
        return TokenResponse(
            access_token=self._security.create_access_token(user_id),
            refresh_token=refresh_token,
            expires_in=self.ACCESS_TOKEN_TTL_SECONDS,
        )

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        """Normalize a database datetime to timezone-aware UTC."""
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @staticmethod
    def _invalid_token_error() -> HTTPException:
        """Build the generic error returned for invalid or expired tokens."""
        return HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token",
        )


class PasswordResetService:
    """Issue, validate, and consume password-reset codes."""

    CODE_TTL = timedelta(minutes=10)
    REQUEST_COOLDOWN = timedelta(minutes=1)
    MAX_ATTEMPTS = 5

    def __init__(
        self,
        db: Session,
        security: SecurityService,
        email_service: SMTPEmailService,
    ) -> None:
        """Store database, security, and email-delivery dependencies."""
        self._db = db
        self._security = security
        self._email_service = email_service

    def request_code(self, email: str) -> None:
        """Create and email a reset code without disclosing unknown accounts."""
        try:
            self._email_service.validate_configuration()
        except RuntimeError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Password reset email is not configured",
            ) from None

        normalized_email = email.strip().lower()
        user = self._db.scalar(
            select(User).where(User.email == normalized_email).with_for_update()
        )
        if user is None:
            return

        now = datetime.now(UTC)
        latest_code = self._db.scalar(
            select(PasswordResetCode)
            .where(PasswordResetCode.user_id == user.id)
            .order_by(PasswordResetCode.created_at.desc())
            .limit(1)
        )
        if (
            latest_code is not None
            and now - self._as_utc(latest_code.created_at) < self.REQUEST_COOLDOWN
        ):
            return

        self._db.execute(
            delete(PasswordResetCode).where(PasswordResetCode.user_id == user.id)
        )

        code = f"{secrets.randbelow(1_000_000):06d}"
        reset_code = PasswordResetCode(
            user_id=user.id,
            code_hash=self._security.hash_password_reset_code(normalized_email, code),
            expires_at=now + self.CODE_TTL,
        )
        self._db.add(reset_code)
        self._db.commit()

        try:
            self._email_service.send_password_reset_code(normalized_email, code)
        except OSError, smtplib.SMTPException:
            logger.exception("Could not deliver password reset email")
            reset_code.consumed_at = datetime.now(UTC)
            self._db.commit()

    def reset_password(self, payload: PasswordResetConfirm) -> None:
        """Validate a reset code, change the password, and revoke active sessions."""
        email = str(payload.email).strip().lower()
        user = self._db.scalar(select(User).where(User.email == email))
        reset_code = None
        if user is not None:
            reset_code = self._db.scalar(
                select(PasswordResetCode)
                .where(
                    PasswordResetCode.user_id == user.id,
                    PasswordResetCode.consumed_at.is_(None),
                )
                .order_by(PasswordResetCode.created_at.desc())
                .limit(1)
                .with_for_update()
            )

        now = datetime.now(UTC)
        if (
            user is None
            or reset_code is None
            or self._as_utc(reset_code.expires_at) <= now
            or reset_code.attempts >= self.MAX_ATTEMPTS
        ):
            raise self._invalid_code_error()

        submitted_code = payload.code.get_secret_value()
        expected_hash = self._security.hash_password_reset_code(email, submitted_code)
        if not compare_digest(reset_code.code_hash, expected_hash):
            reset_code.attempts += 1
            if reset_code.attempts >= self.MAX_ATTEMPTS:
                reset_code.consumed_at = now
            self._db.commit()
            raise self._invalid_code_error()

        user.password_hash = self._security.hash_password(
            payload.new_password.get_secret_value()
        )
        user.failed_login_attempts = 0
        user.lockout_level = 0
        user.locked_until = None
        reset_code.consumed_at = now
        self._db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user.id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        self._db.commit()

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        """Normalize a database datetime to timezone-aware UTC."""
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @staticmethod
    def _invalid_code_error() -> HTTPException:
        """Build the generic error returned for invalid or expired codes."""
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired password reset code",
        )


class ProductService:
    """Query and manage products using the current database session."""

    def __init__(
        self,
        db: Session,
        image_storage: ImageStorage | None = None,
    ) -> None:
        """Store the database session and image storage used by product operations."""
        self._db = db
        self._image_storage = image_storage or ImageStorage(get_settings())
    
    def list_products(
        self,
        offset: int,
        limit: int,
        search: str | None = None,
        min_price: Decimal | None = None,
        max_price: Decimal | None = None,
        in_stock_only: bool = False,
        category_id: int | None = None,
        sort_by: Literal["newest", "price", "name"] = "newest",
        order: Literal["asc", "desc"] = "desc",
    ) -> list[Product]:
        """Return products filtered, sorted and paginated."""
        statement = select(Product)

        if search:
            statement = statement.where(Product.name.ilike(f"%{search}%"))
        if min_price is not None:
            statement = statement.where(Product.price >= min_price)
        if max_price is not None:
            statement = statement.where(Product.price <= max_price)
        if in_stock_only:
            statement = statement.where(Product.stock - Product.reserved_stock > 0)
        if category_id is not None:
            statement = statement.where(Product.category_id == category_id)

        sort_columns = {
            "newest": Product.created_at,
            "price": Product.price,
            "name": Product.name,
        }
        column = sort_columns[sort_by]
        direction = column.asc() if order == "asc" else column.desc()

        return list(
            self._db.scalars(
                statement.order_by(direction, Product.id)
                .offset(offset)
                .limit(limit)
            ).all()
        )
    def get_product(self, product_id: int) -> Product:
        """Return a product by identifier or raise a not-found API error."""
        product = self._db.get(Product, product_id)
        if product is None:
            raise self._product_not_found_error()
        return product

    def create_product(self, payload: ProductCreate) -> Product:
        """Validate the optional category and persist a new product."""
        self._validate_category(payload.category_id)
        product = Product(**payload.model_dump())
        self._db.add(product)
        self._db.commit()
        self._db.refresh(product)
        return product

    def update_product(self, product_id: int, payload: ProductUpdate) -> Product:
        """Apply supplied product fields and persist the updated record."""
        product = self.get_product(product_id)
        changes = payload.model_dump(exclude_unset=True)
        if "category_id" in changes:
            self._validate_category(changes["category_id"])
        for field, value in changes.items():
            setattr(product, field, value)
        self._db.commit()
        self._db.refresh(product)
        return product

    def delete_product(self, product_id: int) -> None:
        """Delete a product, clear cart lines, and retain order snapshots."""
        product = self.get_product(product_id)
        image_path = product.image_path
        self._db.execute(delete(CartItem).where(CartItem.product_id == product_id))
        self._db.execute(
            update(OrderItem)
            .where(OrderItem.product_id == product_id)
            .values(product_id=None)
        )
        self._db.delete(product)
        self._db.commit()
        self._image_storage.delete(image_path)

    def _validate_category(self, category_id: int | None) -> None:
        """Ensure a supplied category identifier refers to an existing category."""
        if category_id is not None and self._db.get(Category, category_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Category not found",
            )
            
    def set_product_image(self, product_id: int, upload: UploadFile) -> Product:
        """Upload a new product image and replace any previous one."""
        product = self.get_product(product_id)
        stored = self._image_storage.save_product_image(product.id, upload)
        old_path = product.image_path
        product.image_path = stored.path
        product.image_url = stored.url
        try:
            self._db.commit()
        except Exception:
            self._db.rollback()
            self._image_storage.delete(stored.path)
            raise
        self._db.refresh(product)
        self._image_storage.delete(old_path)
        return product

    def remove_product_image(self, product_id: int) -> Product:
        """Remove a product's image from the product and from storage."""
        product = self.get_product(product_id)
        old_path = product.image_path
        product.image_path = None
        product.image_url = None
        self._db.commit()
        self._db.refresh(product)
        self._image_storage.delete(old_path)
        return product              
                

    @staticmethod
    def _product_not_found_error() -> HTTPException:
        """Build the not-found error used for missing products."""
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )


class CategoryService:
    """Query and manage product categories using the current database session."""

    def __init__(self, db: Session) -> None:
        """Store the database session used by category operations."""
        self._db = db

    def list_categories(self) -> list[Category]:
        """Return all categories ordered by name."""
        return list(self._db.scalars(select(Category).order_by(Category.name)).all())

    def get_category(self, category_id: int) -> Category:
        """Return a category by identifier or raise a not-found API error."""
        category = self._db.get(Category, category_id)
        if category is None:
            raise self._category_not_found_error()
        return category

    def create_category(self, payload: CategoryCreate) -> Category:
        """Persist a category and translate duplicate names to a conflict error."""
        category = Category(name=payload.name)
        self._db.add(category)
        try:
            self._db.commit()
        except IntegrityError:
            self._db.rollback()
            raise self._duplicate_category_error() from None
        self._db.refresh(category)
        return category

    def update_category(
        self,
        category_id: int,
        payload: CategoryUpdate,
    ) -> Category:
        """Rename a category and translate duplicate names to a conflict error."""
        category = self.get_category(category_id)
        category.name = payload.name
        try:
            self._db.commit()
        except IntegrityError:
            self._db.rollback()
            raise self._duplicate_category_error() from None
        self._db.refresh(category)
        return category

    def delete_category(self, category_id: int) -> None:
        """Delete a category and leave its products uncategorized."""
        category = self.get_category(category_id)
        self._db.execute(
            update(Product)
            .where(Product.category_id == category_id)
            .values(category_id=None)
        )
        self._db.delete(category)
        self._db.commit()

    @staticmethod
    def _category_not_found_error() -> HTTPException:
        """Build the not-found error used for missing categories."""
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Category not found",
        )

    @staticmethod
    def _duplicate_category_error() -> HTTPException:
        """Build the conflict error used for duplicate category names."""
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A category with this name already exists",
        )


class CartService:
    """Manage a user's cart and calculate totals from current product data."""

    def __init__(self, db: Session) -> None:
        """Store the database session used by cart operations."""
        self._db = db

    def get_cart(self, user_id: int) -> CartResponse:
        """Return the user's cart, creating an empty cart on first access."""
        cart = self._get_or_create_cart(user_id)
        self._db.commit()
        return self._build_response(cart.id)

    def add_item(self, user_id: int, payload: CartItemAdd) -> CartResponse:
        """Add a product quantity, incrementing an existing cart line."""
        cart = self._get_or_create_cart(user_id)
        product = self._get_product(payload.product_id)
        cart_item = self._db.scalar(
            select(CartItem).where(
                CartItem.cart_id == cart.id,
                CartItem.product_id == product.id,
            )
        )
        new_quantity = payload.quantity
        if cart_item is not None:
            new_quantity += cart_item.quantity
        self._validate_stock(product, new_quantity)

        if cart_item is None:
            self._db.add(
                CartItem(
                    cart_id=cart.id,
                    product_id=product.id,
                    quantity=new_quantity,
                )
            )
        else:
            cart_item.quantity = new_quantity

        self._db.commit()
        return self._build_response(cart.id)

    def update_item(
        self,
        user_id: int,
        product_id: int,
        payload: CartItemUpdate,
    ) -> CartResponse:
        """Set a cart item's quantity after checking current product stock."""
        cart = self._get_or_create_cart(user_id)
        cart_item = self._db.scalar(
            select(CartItem)
            .where(
                CartItem.cart_id == cart.id,
                CartItem.product_id == product_id,
            )
            .with_for_update()
        )
        if cart_item is None:
            raise self._cart_item_not_found_error()

        product = self._get_product(product_id)
        self._validate_stock(product, payload.quantity)
        cart_item.quantity = payload.quantity
        self._db.commit()
        return self._build_response(cart.id)

    def remove_item(self, user_id: int, product_id: int) -> None:
        """Remove one product from the user's cart."""
        cart = self._get_user_cart(user_id)
        if cart is None:
            raise self._cart_item_not_found_error()

        cart_item = self._db.scalar(
            select(CartItem).where(
                CartItem.cart_id == cart.id,
                CartItem.product_id == product_id,
            )
        )
        if cart_item is None:
            raise self._cart_item_not_found_error()

        self._db.delete(cart_item)
        self._db.commit()

    def clear_cart(self, user_id: int) -> None:
        """Remove all items from the user's cart, if one exists."""
        cart = self._get_user_cart(user_id)
        if cart is None:
            return
        self._db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        self._db.commit()

    def _get_or_create_cart(self, user_id: int) -> Cart:
        """Find the user's cart or create one when first needed."""
        cart = self._get_user_cart(user_id, lock=True)
        if cart is not None:
            return cart

        cart = Cart(user_id=user_id)
        self._db.add(cart)
        try:
            self._db.flush()
        except IntegrityError:
            self._db.rollback()
            cart = self._get_user_cart(user_id, lock=True)
            if cart is None:
                raise
        return cart

    def _get_user_cart(self, user_id: int, lock: bool = False) -> Cart | None:
        """Find a user's cart, optionally locking its row for an update."""
        statement = select(Cart).where(Cart.user_id == user_id)
        if lock:
            statement = statement.with_for_update()
        return self._db.scalar(statement)

    def _get_product(self, product_id: int) -> Product:
        """Find a product or raise a not-found API error."""
        product = self._db.scalar(
            select(Product).where(Product.id == product_id).with_for_update()
        )
        if product is None:
            raise self._product_not_found_error()
        return product

    @staticmethod
    def _validate_stock(product: Product, quantity: int) -> None:
        """Reject a cart quantity that exceeds the product's current stock."""
        if quantity > product.available_stock:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Requested quantity exceeds available stock",
            )

    def _build_response(self, cart_id: int) -> CartResponse:
        """Build cart lines and subtotal using current product names and prices."""
        rows = self._db.execute(
            select(CartItem, Product)
            .join(Product, Product.id == CartItem.product_id)
            .where(CartItem.cart_id == cart_id)
            .order_by(CartItem.id)
        ).all()
        items: list[CartItemResponse] = []
        subtotal = Decimal("0.00")
        for cart_item, product in rows:
            line_total = product.price * cart_item.quantity
            subtotal += line_total
            items.append(
                CartItemResponse(
                    product_id=product.id,
                    product_name=product.name,
                    quantity=cart_item.quantity,
                    unit_price=product.price,
                    line_total=line_total,
                    available_stock=product.available_stock,
                    is_available=product.available_stock >= cart_item.quantity,
                )
            )
        return CartResponse(items=items, subtotal=subtotal)

    @staticmethod
    def _product_not_found_error() -> HTTPException:
        """Build the not-found error used when a cart product does not exist."""
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )

    @staticmethod
    def _cart_item_not_found_error() -> HTTPException:
        """Build the not-found error used for missing cart items."""
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Cart item not found",
        )
