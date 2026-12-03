from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from .config import get_settings
from .database import get_db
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
)
from .security import get_security_service
from .services import (
    AuthService,
    EmailVerificationService,
    PasswordResetService,
    RefreshTokenService,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def get_auth_service(db: Session = Depends(get_db)) -> AuthService:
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
    return EmailVerificationService(
        db,
        get_security_service(),
        SMTPEmailService(get_settings()),
    )


def get_password_reset_service(
    db: Session = Depends(get_db),
) -> PasswordResetService:
    return PasswordResetService(
        db,
        get_security_service(),
        SMTPEmailService(get_settings()),
    )


def get_refresh_token_service(
    db: Session = Depends(get_db),
) -> RefreshTokenService:
    return RefreshTokenService(db, get_security_service())


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
def register(
    payload: RegisterRequest,
    service: AuthService = Depends(get_auth_service),
) -> UserResponse:
    return service.register(payload)


@router.post("/login", response_model=TokenResponse)
def login(
    payload: LoginRequest,
    service: AuthService = Depends(get_auth_service),
) -> TokenResponse:
    return service.login(payload)


@router.post(
    "/email-verification/request",
    response_model=EmailVerificationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def request_email_verification(
    payload: EmailVerificationRequest,
    service: EmailVerificationService = Depends(get_email_verification_service),
) -> EmailVerificationResponse:
    service.request_code(str(payload.email))
    return EmailVerificationResponse(
        message="If an unverified account exists for this email, a code will be sent."
    )


@router.post(
    "/email-verification/confirm",
    response_model=EmailVerificationResponse,
)
def confirm_email_verification(
    payload: EmailVerificationConfirm,
    service: EmailVerificationService = Depends(get_email_verification_service),
) -> EmailVerificationResponse:
    service.confirm(payload)
    return EmailVerificationResponse(message="Email address verified.")


@router.post("/refresh", response_model=TokenResponse)
def refresh_access_token(
    payload: RefreshTokenRequest,
    service: RefreshTokenService = Depends(get_refresh_token_service),
) -> TokenResponse:
    return service.rotate(payload)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
)
def logout(
    payload: RefreshTokenRequest,
    service: RefreshTokenService = Depends(get_refresh_token_service),
) -> None:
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
    service.request_code(str(payload.email))
    return PasswordResetResponse(
        message="If an account exists for this email, a reset code will be sent."
    )


@router.post(
    "/password-reset/confirm",
    response_model=PasswordResetResponse,
)
def confirm_password_reset(
    payload: PasswordResetConfirm,
    service: PasswordResetService = Depends(get_password_reset_service),
) -> PasswordResetResponse:
    service.reset_password(payload)
    return PasswordResetResponse(message="Password has been reset.")
