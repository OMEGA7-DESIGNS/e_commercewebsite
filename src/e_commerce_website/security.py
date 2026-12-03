import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from functools import lru_cache

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt.exceptions import InvalidTokenError
from pwdlib import PasswordHash
from sqlalchemy.orm import Session

from .config import get_settings
from .database import get_db
from .models import User

bearer_scheme = HTTPBearer(auto_error=False)


class SecurityService:
    def __init__(self) -> None:
        self._password_hash = PasswordHash.recommended()

    def hash_password(self, password: str) -> str:
        return self._password_hash.hash(password)

    def verify_password(self, password: str, hashed_password: str) -> bool:
        return self._password_hash.verify(password, hashed_password)

    def create_access_token(self, user_id: int) -> str:
        expires_at = datetime.now(UTC) + timedelta(minutes=30)
        return jwt.encode(
            {"sub": str(user_id), "exp": expires_at},
            self._get_jwt_secret(),
            algorithm="HS256",
        )

    def hash_password_reset_code(self, email: str, code: str) -> str:
        message = f"{email.strip().lower()}:{code}".encode()
        return hmac.new(
            self._get_jwt_secret().encode(),
            message,
            hashlib.sha256,
        ).hexdigest()

    def hash_email_verification_code(self, email: str, code: str) -> str:
        message = f"email-verification:{email.strip().lower()}:{code}".encode()
        return hmac.new(
            self._get_jwt_secret().encode(),
            message,
            hashlib.sha256,
        ).hexdigest()

    def hash_refresh_token(self, token: str) -> str:
        return hmac.new(
            self._get_jwt_secret().encode(),
            token.encode(),
            hashlib.sha256,
        ).hexdigest()

    def authenticate(
        self,
        credentials: HTTPAuthorizationCredentials | None,
        db: Session,
    ) -> User:
        unauthorized = HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing access token",
            headers={"WWW-Authenticate": "Bearer"},
        )
        if credentials is None:
            raise unauthorized
        try:
            payload = jwt.decode(
                credentials.credentials,
                self._get_jwt_secret(),
                algorithms=["HS256"],
            )
            user_id = int(payload["sub"])
        except InvalidTokenError, KeyError, TypeError, ValueError:
            raise unauthorized from None

        user = db.get(User, user_id)
        if user is None:
            raise unauthorized
        return user

    def is_admin_registration(self, email: str, admin_key: str | None) -> bool:
        settings = get_settings()
        configured_emails = {
            item.strip().lower()
            for item in settings.admin_emails.split(",")
            if item.strip()
        }
        if email.lower() not in configured_emails:
            return False

        expected_key = (
            settings.admin_bootstrap_key.get_secret_value()
            if settings.admin_bootstrap_key
            else ""
        )
        if not expected_key:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Admin registration is not configured",
            )
        if not admin_key or not secrets.compare_digest(admin_key, expected_key):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="A valid admin bootstrap key is required",
            )
        return True

    @staticmethod
    def _get_jwt_secret() -> str:
        return get_settings().jwt_secret_key.get_secret_value()


@lru_cache
def get_security_service() -> SecurityService:
    return SecurityService()


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    return get_security_service().authenticate(credentials, db)


def require_admin(user: User = Depends(get_current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access is required",
        )
    return user
