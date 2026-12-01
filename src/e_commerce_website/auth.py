from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from .config import get_settings
from .database import get_db
from .email_service import SMTPEmailService
from .schemas import (
    LoginRequest,
    PasswordResetConfirm,
    PasswordResetRequest,
    PasswordResetResponse,
    RegisterRequest,
    TokenResponse,
    UserResponse,
)
from .security import get_security_service
from .services import AuthService, PasswordResetService

router = APIRouter(prefix="/auth", tags=["auth"])


def get_auth_service(db: Session = Depends(get_db)) -> AuthService:
    return AuthService(db, get_security_service())


def get_password_reset_service(
    db: Session = Depends(get_db),
) -> PasswordResetService:
    return PasswordResetService(
        db,
        get_security_service(),
        SMTPEmailService(get_settings()),
    )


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
    return TokenResponse(access_token=service.login(payload))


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
