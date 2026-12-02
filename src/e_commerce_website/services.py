import logging
import secrets
import smtplib
from datetime import UTC, datetime, timedelta
from hmac import compare_digest

from fastapi import HTTPException, status
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .email_service import SMTPEmailService
from .models import PasswordResetCode, Product, RefreshToken, User
from .schemas import (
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
