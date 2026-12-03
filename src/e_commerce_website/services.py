import logging
import secrets
import smtplib
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hmac import compare_digest

from fastapi import HTTPException, status
from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .email_service import SMTPEmailService
from .models import (
    Category,
    EmailVerificationCode,
    PasswordResetCode,
    Product,
    RefreshToken,
    User,
)
from .schemas import (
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
)
from .security import SecurityService

logger = logging.getLogger(__name__)


class EmailVerificationService:
    CODE_TTL = timedelta(minutes=30)
    REQUEST_COOLDOWN = timedelta(minutes=1)
    MAX_ATTEMPTS = 5

    def __init__(
        self,
        db: Session,
        security: SecurityService,
        email_service: SMTPEmailService,
    ) -> None:
        self._db = db
        self._security = security
        self._email_service = email_service

    def request_code(self, email: str) -> None:
        self._validate_email_configuration()
        normalized_email = email.strip().lower()
        user = self._db.scalar(
            select(User).where(User.email == normalized_email).with_for_update()
        )
        if user is None or user.is_verified:
            return
        self.send_code(user)

    def send_code(self, user: User) -> None:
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
        except (OSError, smtplib.SMTPException):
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
        try:
            self._email_service.validate_configuration()
        except RuntimeError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Email delivery is not configured",
            ) from None

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @staticmethod
    def _invalid_code_error() -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired email verification code",
        )


class AuthService:
    def __init__(
        self,
        db: Session,
        security: SecurityService,
        email_verification: EmailVerificationService,
    ) -> None:
        self._db = db
        self._security = security
        self._email_verification = email_verification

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
        self._email_verification.send_code(user)
        return user

    def login(self, payload: LoginRequest) -> TokenResponse:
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
        if not user.is_verified:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Verify your email address before logging in",
            )
        return RefreshTokenService(self._db, self._security).issue(user.id)

    @staticmethod
    def _duplicate_email_error() -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        )


class RefreshTokenService:
    TOKEN_TTL = timedelta(days=30)
    ACCESS_TOKEN_TTL_SECONDS = 30 * 60

    def __init__(self, db: Session, security: SecurityService) -> None:
        self._db = db
        self._security = security

    def issue(self, user_id: int) -> TokenResponse:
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
        return TokenResponse(
            access_token=self._security.create_access_token(user_id),
            refresh_token=refresh_token,
            expires_in=self.ACCESS_TOKEN_TTL_SECONDS,
        )

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @staticmethod
    def _invalid_token_error() -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token",
        )


class PasswordResetService:
    CODE_TTL = timedelta(minutes=10)
    REQUEST_COOLDOWN = timedelta(minutes=1)
    MAX_ATTEMPTS = 5

    def __init__(
        self,
        db: Session,
        security: SecurityService,
        email_service: SMTPEmailService,
    ) -> None:
        self._db = db
        self._security = security
        self._email_service = email_service

    def request_code(self, email: str) -> None:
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
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @staticmethod
    def _invalid_code_error() -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired password reset code",
        )


class ProductService:
    def __init__(self, db: Session) -> None:
        self._db = db

    def list_products(
        self,
        offset: int,
        limit: int,
        search: str | None,
        min_price: Decimal | None,
        max_price: Decimal | None,
        in_stock_only: bool,
        category_id: int | None,
    ) -> list[Product]:
        statement = select(Product)
        if search and search.strip():
            escaped_search = (
                search.strip()
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            search_pattern = f"%{escaped_search}%"
            statement = statement.where(
                or_(
                    Product.name.ilike(search_pattern, escape="\\"),
                    Product.description.ilike(search_pattern, escape="\\"),
                )
            )
        if min_price is not None:
            statement = statement.where(Product.price >= min_price)
        if max_price is not None:
            statement = statement.where(Product.price <= max_price)
        if in_stock_only:
            statement = statement.where(Product.stock > 0)
        if category_id is not None:
            statement = statement.where(Product.category_id == category_id)

        return list(
            self._db.scalars(
                statement.order_by(Product.id).offset(offset).limit(limit)
            ).all()
        )

    def get_product(self, product_id: int) -> Product:
        product = self._db.get(Product, product_id)
        if product is None:
            raise self._product_not_found_error()
        return product

    def create_product(self, payload: ProductCreate) -> Product:
        self._validate_category(payload.category_id)
        product = Product(**payload.model_dump())
        self._db.add(product)
        self._db.commit()
        self._db.refresh(product)
        return product

    def update_product(self, product_id: int, payload: ProductUpdate) -> Product:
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
        product = self.get_product(product_id)
        self._db.delete(product)
        self._db.commit()

    def _validate_category(self, category_id: int | None) -> None:
        if category_id is not None and self._db.get(Category, category_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Category not found",
            )

    @staticmethod
    def _product_not_found_error() -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )


class CategoryService:
    def __init__(self, db: Session) -> None:
        self._db = db

    def list_categories(self) -> list[Category]:
        return list(self._db.scalars(select(Category).order_by(Category.name)).all())

    def get_category(self, category_id: int) -> Category:
        category = self._db.get(Category, category_id)
        if category is None:
            raise self._category_not_found_error()
        return category

    def create_category(self, payload: CategoryCreate) -> Category:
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
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Category not found",
        )

    @staticmethod
    def _duplicate_category_error() -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A category with this name already exists",
        )
