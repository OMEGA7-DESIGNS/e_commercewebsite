from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from .database import get_db
from .schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse
from .security import get_security_service
from .services import AuthService

router = APIRouter(prefix="/auth", tags=["auth"])


def get_auth_service(db: Session = Depends(get_db)) -> AuthService:
    return AuthService(db, get_security_service())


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
