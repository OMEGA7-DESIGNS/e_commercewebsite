"""Authentication, email verification, and account-recovery API routes."""

from fastapi import APIRouter, Depends, status, HTTPException, Request
from sqlalchemy.orm import Session
from .config import get_settings
from .database import get_db
from datetime import datetime,timedelta
from .models import User
from .email_service import SMTPEmailService
from .schemas import (
    EmailVerificationConfirm,
    EmailVerificationRequest,
    EmailVerificationResponse,
    LoginRequest,
    PasswordResetConfirm,
    PasswordResetRequest,
    PasswordResetResponse,
    RefreshTokenRequest,
    RegisterRequest,
    TokenResponse,
    UserResponse,
    ChangePasswordRequest
)
from .security import get_security_service, get_current_user
from .services import (
    AuthService,
    EmailVerificationService,
    PasswordResetService,
    RefreshTokenService,
)
from .rate_limiter import limiter

router = APIRouter(prefix="/auth", tags=["auth"])


def get_auth_service(db: Session = Depends(get_db)) -> AuthService:
    """Build the authentication service and its email-verification dependency."""
    return AuthService(
        db,
        get_security_service(),
        EmailVerificationService(
            db,
            get_security_service(),
            SMTPEmailService(get_settings()),
        ),
    )


def get_email_verification_service(
    db: Session = Depends(get_db),
) -> EmailVerificationService:
    """Build the service that issues and confirms email-verification codes."""
    return EmailVerificationService(
        db,
        get_security_service(),
        SMTPEmailService(get_settings()),
    )


def get_password_reset_service(
    db: Session = Depends(get_db),
) -> PasswordResetService:
    """Build the service that handles password-reset codes."""
    return PasswordResetService(
        db,
        get_security_service(),
        SMTPEmailService(get_settings()),
    )


def get_refresh_token_service(
    db: Session = Depends(get_db),
) -> RefreshTokenService:
    """Build the service that issues, rotates, and revokes refresh tokens."""
    return RefreshTokenService(db, get_security_service())


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit("5/hour")
def register(
    request: Request,
    payload: RegisterRequest,
    service: AuthService = Depends(get_auth_service),
) -> UserResponse:
    """Register a user and return the new account details."""
    return service.register(payload)


@router.post("/login", response_model=TokenResponse)
@limiter.limit("10/minute")
def login(
    request: Request,
    payload: LoginRequest,
    service: AuthService = Depends(get_auth_service),
) -> TokenResponse:
    """Authenticate a user and return access and refresh tokens."""
    return service.login(payload)

@router.get("/me", response_model=UserResponse)
def read_current_user(current_user: User = Depends(get_current_user)) -> User:
    """Return the account of the logged-in user."""
    return current_user

@router.post(
    "/email-verification/request",
    response_model=EmailVerificationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@limiter.limit("5/hour")
def request_email_verification(
    request: Request,
    payload: EmailVerificationRequest,
    service: EmailVerificationService = Depends(get_email_verification_service),
) -> EmailVerificationResponse:
    """Request an email-verification code without revealing account existence."""
    service.request_code(str(payload.email))
    return EmailVerificationResponse(
        message="If an unverified account exists for this email, a code will be sent."
    )


@router.post(
    "/email-verification/confirm",
    response_model=EmailVerificationResponse,
)
@limiter.limit("10/minute")
def confirm_email_verification(
    request: Request,
    payload: EmailVerificationConfirm,
    service: EmailVerificationService = Depends(get_email_verification_service),
) -> EmailVerificationResponse:
    """Confirm an email-verification code and activate the account."""
    service.confirm(payload)
    return EmailVerificationResponse(message="Email address verified.")


@router.post("/refresh", response_model=TokenResponse)
def refresh_access_token(
    payload: RefreshTokenRequest,
    service: RefreshTokenService = Depends(get_refresh_token_service),
) -> TokenResponse:
    """Rotate a refresh token and return a new token pair."""
    return service.rotate(payload)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
)
def logout(
    payload: RefreshTokenRequest,
    service: RefreshTokenService = Depends(get_refresh_token_service),
) -> None:
    """Revoke the refresh-token family associated with the submitted token."""
    service.revoke(payload)


@router.post(
    "/password-reset/request",
    response_model=PasswordResetResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def request_password_reset(
    payload: PasswordResetRequest,
    service: PasswordResetService = Depends(get_password_reset_service),
) -> PasswordResetResponse:
    """Request a password-reset code without revealing account existence."""
    service.request_code(str(payload.email))
    return PasswordResetResponse(
        message="If an account exists for this email, a reset code will be sent."
    )

@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("5/minute")
def change_password(
    request: Request,
    payload: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    service: AuthService = Depends(get_auth_service),
) -> None:
    """Change the logged-in user's password and end all refresh sessions."""
    service.change_password(
        current_user.id,
        payload.current_password.get_secret_value(),
        payload.new_password.get_secret_value(),
    )

@router.post(
    "/password-reset/confirm",
    response_model=PasswordResetResponse,
)
@limiter.limit("10/minute")
def confirm_password_reset(
    request: Request,
    payload: PasswordResetConfirm,
    service: PasswordResetService = Depends(get_password_reset_service),
) -> PasswordResetResponse:
    """Validate a reset code, change the account password, and invalidate sessions."""
    service.reset_password(payload)
    return PasswordResetResponse(message="Password has been reset.")

