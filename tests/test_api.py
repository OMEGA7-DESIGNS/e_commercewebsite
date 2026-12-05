"""Integration tests for authentication and product/category API behavior."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from e_commerce_website import services
from e_commerce_website.config import get_settings
from e_commerce_website.database import (
    get_engine,
    get_session_factory,
    normalize_database_url,
)
from e_commerce_website.email_service import SMTPEmailService
from e_commerce_website.main import app
from e_commerce_website.services import EmailVerificationService


@pytest.mark.parametrize(
    ("database_url", "expected_url"),
    [
        (
            "postgresql://user:password@localhost/ecommerce",
            "postgresql+psycopg://user:password@localhost/ecommerce",
        ),
        (
            "postgresql+asyncpg://user:password@localhost/ecommerce",
            "postgresql+psycopg://user:password@localhost/ecommerce",
        ),
        ("sqlite:///./ecommerce.db", "sqlite:///./ecommerce.db"),
    ],
)
def test_normalize_database_url(database_url: str, expected_url: str) -> None:
    """Check that PostgreSQL URLs use psycopg and other URLs remain unchanged."""
    assert normalize_database_url(database_url) == expected_url


from e_commerce_website.database import get_engine, get_session_factory
from e_commerce_website.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Provide an isolated API client, database, and captured verification mail."""
    database_path = (tmp_path / "test.db").as_posix()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database_path}")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-key-at-least-32-characters")
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    monkeypatch.setenv("ADMIN_BOOTSTRAP_KEY", "test-admin-key")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("MAIL_FROM_EMAIL", "no-reply@example.com")
    verification_codes: list[tuple[str, str]] = []

    def capture_verification_code(
        _service: SMTPEmailService,
        recipient: str,
        code: str,
    ) -> None:
        """Record verification codes instead of sending SMTP during tests."""
        verification_codes.append((recipient, code))

    monkeypatch.setattr(
        SMTPEmailService,
        "send_email_verification_code",
        capture_verification_code,
    )
    get_settings.cache_clear()
    get_session_factory.cache_clear()
    get_engine.cache_clear()

    with TestClient(app) as test_client:
        test_client.verification_codes = verification_codes
        yield test_client

    get_session_factory.cache_clear()
    get_engine.cache_clear()
    get_settings.cache_clear()


def register_admin(client: TestClient) -> str:
    """Register, verify, and log in the configured administrator test account."""
    response = client.post(
        "/auth/register",
        json={
            "email": "admin@example.com",
            "password": "a-secure-test-password",
            "admin_key": "test-admin-key",
        },
    )
    assert response.status_code == 201
    verify_registered_email(client, "admin@example.com")

    response = client.post(
        "/auth/login",
        json={
            "email": "admin@example.com",
            "password": "a-secure-test-password",
        },
    )
    assert response.status_code == 200
    return response.json()["access_token"]


def verify_registered_email(client: TestClient, email: str) -> None:
    """Confirm the latest captured verification code for the specified address."""
    matching_codes = [
        code
        for recipient, code in client.verification_codes
        if recipient == email
    ]
    assert matching_codes
    response = client.post(
        "/auth/email-verification/confirm",
        json={"email": email, "code": matching_codes[-1]},
    )
    assert response.status_code == 200


def test_registration_requires_email_verification(client: TestClient) -> None:
    """Ensure new accounts cannot log in until their email address is verified."""
    registration = client.post(
        "/auth/register",
        json={"email": "new-user@example.com", "password": "a-secure-password"},
    )
    assert registration.status_code == 201
    assert registration.json()["is_verified"] is False
    assert client.verification_codes[-1][0] == "new-user@example.com"

    login_before_verification = client.post(
        "/auth/login",
        json={"email": "new-user@example.com", "password": "a-secure-password"},
    )
    assert login_before_verification.status_code == 403

    verify_registered_email(client, "new-user@example.com")
    login_after_verification = client.post(
        "/auth/login",
        json={"email": "new-user@example.com", "password": "a-secure-password"},
    )
    assert login_after_verification.status_code == 200


def test_email_verification_code_is_single_use_and_requests_are_generic(
    client: TestClient,
) -> None:
    """Check generic request responses and single-use email-verification codes."""
    registration = client.post(
        "/auth/register",
        json={"email": "new-user@example.com", "password": "a-secure-password"},
    )
    assert registration.status_code == 201
    code = client.verification_codes[-1][1]

    existing_email_response = client.post(
        "/auth/email-verification/request",
        json={"email": "new-user@example.com"},
    )
    unknown_email_response = client.post(
        "/auth/email-verification/request",
        json={"email": "unknown@example.com"},
    )
    assert existing_email_response.status_code == 202
    assert existing_email_response.json() == unknown_email_response.json()

    verified = client.post(
        "/auth/email-verification/confirm",
        json={"email": "new-user@example.com", "code": code},
    )
    replay = client.post(
        "/auth/email-verification/confirm",
        json={"email": "new-user@example.com", "code": code},
    )
    assert verified.status_code == 200
    assert replay.status_code == 400


def test_email_verification_resend_cooldown_replaces_previous_code(
    client: TestClient,
    monkeypatch,
) -> None:
    """Check verification resend cooldown and replacement of older codes."""
    generated_codes = iter((123456, 654321))
    monkeypatch.setattr(
        services.secrets,
        "randbelow",
        lambda _limit: next(generated_codes),
    )
    client.post(
        "/auth/register",
        json={"email": "new-user@example.com", "password": "a-secure-password"},
    )
    first_code = client.verification_codes[-1][1]

    client.post(
        "/auth/email-verification/request",
        json={"email": "new-user@example.com"},
    )
    assert len(client.verification_codes) == 1

    monkeypatch.setattr(
        EmailVerificationService,
        "REQUEST_COOLDOWN",
        timedelta(seconds=-1),
    )
    resend = client.post(
        "/auth/email-verification/request",
        json={"email": "new-user@example.com"},
    )
    assert resend.status_code == 202
    assert len(client.verification_codes) == 2
    second_code = client.verification_codes[-1][1]
    assert second_code != first_code

    old_code_response = client.post(
        "/auth/email-verification/confirm",
        json={"email": "new-user@example.com", "code": first_code},
    )
    new_code_response = client.post(
        "/auth/email-verification/confirm",
        json={"email": "new-user@example.com", "code": second_code},
    )
    assert old_code_response.status_code == 400
    assert new_code_response.status_code == 200


def test_email_verification_code_is_invalidated_after_five_wrong_attempts(
    client: TestClient,
) -> None:
    """Ensure five incorrect verification-code attempts invalidate the code."""
    client.post(
        "/auth/register",
        json={"email": "new-user@example.com", "password": "a-secure-password"},
    )
    code = client.verification_codes[-1][1]
    wrong_code = f"{(int(code) + 1) % 1_000_000:06d}"

    for _ in range(5):
        response = client.post(
            "/auth/email-verification/confirm",
            json={"email": "new-user@example.com", "code": wrong_code},
        )
        assert response.status_code == 400

    correct_code_response = client.post(
        "/auth/email-verification/confirm",
        json={"email": "new-user@example.com", "code": code},
    )
    assert correct_code_response.status_code == 400


def test_email_verification_code_expires(client: TestClient, monkeypatch) -> None:
    """Reject an email-verification code after its configured expiry."""
    monkeypatch.setattr(
        EmailVerificationService,
        "CODE_TTL",
        timedelta(seconds=-1),
    )
    registration = client.post(
        "/auth/register",
        json={"email": "expired@example.com", "password": "a-secure-password"},
    )
    assert registration.status_code == 201
    code = client.verification_codes[-1][1]

    response = client.post(
        "/auth/email-verification/confirm",
        json={"email": "expired@example.com", "code": code},
    )
    assert response.status_code == 400


def test_admin_bootstrap_key_required(client: TestClient) -> None:
    """Require the configured bootstrap key when registering an admin account."""
    response = client.post(
        "/auth/register",
        json={"email": "admin@example.com", "password": "a-secure-test-password"},
    )

    assert response.status_code == 403


def test_product_crud_requires_admin_and_supports_public_reads(
    client: TestClient,
) -> None:
    """Check public product reads and administrator-only product mutations."""
    unauthorized = client.post(
        "/products",
        json={"name": "Tea", "price": "4.50", "stock": 10},
    )
    assert unauthorized.status_code == 401

    token = register_admin(client)
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/products",
        headers=headers,
        json={"name": "Tea", "price": "4.50", "stock": 10},
    )
    assert created.status_code == 201
    product = created.json()

    assert client.patch(
        f"/products/{product['id']}",
        json={"stock": 9},
    ).status_code == 401
    assert client.delete(f"/products/{product['id']}").status_code == 401

    listed = client.get("/products")
    assert listed.status_code == 200
    assert listed.json()[0]["id"] == product["id"]

    updated = client.patch(
        f"/products/{product['id']}",
        headers=headers,
        json={"stock": 7},
    )
    assert updated.status_code == 200
    assert updated.json()["stock"] == 7

    deleted = client.delete(f"/products/{product['id']}", headers=headers)
    assert deleted.status_code == 204
    assert client.get(f"/products/{product['id']}").status_code == 404


def test_product_price_and_stock_cannot_be_negative(client: TestClient) -> None:
    """Reject product creation with negative price or stock values."""
    headers = {"Authorization": f"Bearer {register_admin(client)}"}
    negative_price = client.post(
        "/products",
        headers=headers,
        json={"name": "Invalid price", "price": "-0.01", "stock": 1},
    )
    negative_stock = client.post(
        "/products",
        headers=headers,
        json={"name": "Invalid stock", "price": "1.00", "stock": -1},
    )

    assert negative_price.status_code == 422
    assert negative_stock.status_code == 422


def test_categories_and_product_search_filters(client: TestClient) -> None:
    """Exercise category CRUD, category links, and product search filters."""
    unauthorized_category = client.post("/categories", json={"name": "Headwear"})
    assert unauthorized_category.status_code == 401

    headers = {"Authorization": f"Bearer {register_admin(client)}"}
    category_response = client.post(
        "/categories",
        headers=headers,
        json={"name": "  Headwear  "},
    )
    assert category_response.status_code == 201
    headwear_id = category_response.json()["id"]

    duplicate_category = client.post(
        "/categories",
        headers=headers,
        json={"name": "Headwear"},
    )
    assert duplicate_category.status_code == 409

    missing_category_product = client.post(
        "/products",
        headers=headers,
        json={
            "name": "Unknown category",
            "category_id": 9999,
            "price": "1.00",
        },
    )
    assert missing_category_product.status_code == 404

    apparel_response = client.post(
        "/categories",
        headers=headers,
        json={"name": "Apparel"},
    )
    assert apparel_response.status_code == 201
    apparel_id = apparel_response.json()["id"]
    renamed_category = client.patch(
        f"/categories/{apparel_id}",
        headers=headers,
        json={"name": "Clothing"},
    )
    assert renamed_category.status_code == 200
    assert client.get(f"/categories/{apparel_id}").json()["name"] == "Clothing"

    hat = client.post(
        "/products",
        headers=headers,
        json={
            "name": "Green Hat",
            "description": "Recycled cotton",
            "category_id": headwear_id,
            "price": "20.00",
            "stock": 3,
        },
    )
    assert hat.status_code == 201
    socks = client.post(
        "/products",
        headers=headers,
        json={
            "name": "Blue Socks",
            "description": "Wool knit",
            "category_id": apparel_id,
            "price": "8.00",
            "stock": 0,
        },
    )
    assert socks.status_code == 201
    mug = client.post(
        "/products",
        headers=headers,
        json={
            "name": "Green Mug",
            "description": "Ceramic cup",
            "category_id": apparel_id,
            "price": "12.00",
            "stock": 8,
        },
    )
    assert mug.status_code == 201

    searched = client.get("/products", params={"search": "RECYCLED"})
    assert [product["id"] for product in searched.json()] == [hat.json()["id"]]
    name_search = client.get("/products", params={"search": "green"})
    assert {product["id"] for product in name_search.json()} == {
        hat.json()["id"],
        mug.json()["id"],
    }

    filtered = client.get(
        "/products",
        params={
            "min_price": "10",
            "max_price": "20",
            "in_stock_only": "true",
            "category_id": headwear_id,
        },
    )
    assert [product["id"] for product in filtered.json()] == [hat.json()["id"]]

    invalid_range = client.get(
        "/products",
        params={"min_price": "20", "max_price": "10"},
    )
    assert invalid_range.status_code == 422
    assert len(client.get("/categories").json()) == 2

    deleted_category = client.delete(f"/categories/{headwear_id}", headers=headers)
    assert deleted_category.status_code == 204
    uncategorized_product = client.get(f"/products/{hat.json()['id']}")
    assert uncategorized_product.json()["category_id"] is None


def test_regular_user_cannot_manage_products(client: TestClient) -> None:
    """Prevent a verified non-admin user from creating or changing products."""
    response = client.post(
        "/auth/register",
        json={"email": "shopper@example.com", "password": "a-secure-test-password"},
    )
    assert response.status_code == 201
    verify_registered_email(client, "shopper@example.com")

    response = client.post(
        "/auth/login",
        json={
            "email": "shopper@example.com",
            "password": "a-secure-test-password",
        },
    )
    token = response.json()["access_token"]
    response = client.post(
        "/products",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": "Tea", "price": "4.50", "stock": 10},
    )

    assert response.status_code == 403
    admin_headers = {"Authorization": f"Bearer {register_admin(client)}"}
    product = client.post(
        "/products",
        headers=admin_headers,
        json={"name": "Admin-only changes", "price": "5.00", "stock": 2},
    ).json()
    shopper_headers = {"Authorization": f"Bearer {token}"}
    assert client.patch(
        f"/products/{product['id']}",
        headers=shopper_headers,
        json={"stock": 1},
    ).status_code == 403
    assert client.delete(
        f"/products/{product['id']}",
        headers=shopper_headers,
    ).status_code == 403


def test_refresh_rotates_tokens_and_reuse_revokes_the_token_family(
    client: TestClient,
) -> None:
    """Rotate refresh tokens and revoke a family when a token is replayed."""
    register_shopper(client)
    login = client.post(
        "/auth/login",
        json={"email": "shopper@example.com", "password": "old-secure-password"},
    )
    assert login.status_code == 200
    initial_tokens = login.json()
    assert len(initial_tokens["refresh_token"]) > 40

    refreshed = client.post(
        "/auth/refresh",
        json={"refresh_token": initial_tokens["refresh_token"]},
    )
    assert refreshed.status_code == 200
    rotated_tokens = refreshed.json()
    assert rotated_tokens["access_token"]
    assert rotated_tokens["refresh_token"] != initial_tokens["refresh_token"]
    assert rotated_tokens["expires_in"] == 1800

    replay = client.post(
        "/auth/refresh",
        json={"refresh_token": initial_tokens["refresh_token"]},
    )
    assert replay.status_code == 401

    family_revoked = client.post(
        "/auth/refresh",
        json={"refresh_token": rotated_tokens["refresh_token"]},
    )
    assert family_revoked.status_code == 401


def test_logout_revokes_refresh_token(client: TestClient) -> None:
    """Ensure logging out makes the submitted refresh token unusable."""
    register_shopper(client)
    login = client.post(
        "/auth/login",
        json={"email": "shopper@example.com", "password": "old-secure-password"},
    )
    refresh_token = login.json()["refresh_token"]

    logout = client.post("/auth/logout", json={"refresh_token": refresh_token})
    assert logout.status_code == 204
    refreshed = client.post(
        "/auth/refresh",
        json={"refresh_token": refresh_token},
    )
    assert refreshed.status_code == 401


def register_shopper(client: TestClient) -> None:
    """Register and verify the standard shopper account used by auth tests."""
    response = client.post(
        "/auth/register",
        json={"email": "shopper@example.com", "password": "old-secure-password"},
    )
    assert response.status_code == 201
    verify_registered_email(client, "shopper@example.com")


def capture_reset_codes(monkeypatch, sent: list[tuple[str, str]]) -> None:
    """Capture outgoing reset codes so tests can confirm a reset request."""
    def capture(
        _service: SMTPEmailService,
        recipient: str,
        code: str,
    ) -> None:
        """Record the recipient and code instead of sending SMTP."""
        sent.append((recipient, code))

    monkeypatch.setattr(SMTPEmailService, "send_password_reset_code", capture)


def test_password_reset_request_does_not_disclose_unknown_email(
    client: TestClient,
    monkeypatch,
) -> None:
    """Check password-reset requests do not reveal whether an account exists."""
    register_shopper(client)
    sent: list[tuple[str, str]] = []
    capture_reset_codes(monkeypatch, sent)

    known_email_response = client.post(
        "/auth/password-reset/request",
        json={"email": "shopper@example.com"},
    )
    unknown_email_response = client.post(
        "/auth/password-reset/request",
        json={"email": "unknown@example.com"},
    )

    assert known_email_response.status_code == 202
    assert known_email_response.json() == unknown_email_response.json()
    assert len(sent) == 1
    assert sent[0][0] == "shopper@example.com"
    assert len(sent[0][1]) == 6


def test_password_reset_updates_hash_and_code_is_single_use(
    client: TestClient,
    monkeypatch,
) -> None:
    """Verify password replacement, reset-code single use, and session revocation."""
    register_shopper(client)
    login = client.post(
        "/auth/login",
        json={"email": "shopper@example.com", "password": "old-secure-password"},
    )
    refresh_token = login.json()["refresh_token"]
    sent: list[tuple[str, str]] = []
    capture_reset_codes(monkeypatch, sent)

    requested = client.post(
        "/auth/password-reset/request",
        json={"email": "shopper@example.com"},
    )
    assert requested.status_code == 202
    code = sent[0][1]
    reset_payload = {
        "email": "shopper@example.com",
        "code": code,
        "new_password": "new-secure-password",
    }

    reset = client.post("/auth/password-reset/confirm", json=reset_payload)
    assert reset.status_code == 200
    replay = client.post("/auth/password-reset/confirm", json=reset_payload)
    assert replay.status_code == 400

    old_password_login = client.post(
        "/auth/login",
        json={"email": "shopper@example.com", "password": "old-secure-password"},
    )
    new_password_login = client.post(
        "/auth/login",
        json={"email": "shopper@example.com", "password": "new-secure-password"},
    )
    assert old_password_login.status_code == 401
    assert new_password_login.status_code == 200
    old_refresh_token = client.post(
        "/auth/refresh",
        json={"refresh_token": refresh_token},
    )
    assert old_refresh_token.status_code == 401


def test_password_reset_code_is_invalidated_after_five_failed_attempts(
    client: TestClient,
    monkeypatch,
) -> None:
    """Ensure five incorrect password-reset attempts invalidate the code."""
    register_shopper(client)
    sent: list[tuple[str, str]] = []
    capture_reset_codes(monkeypatch, sent)
    client.post(
        "/auth/password-reset/request",
        json={"email": "shopper@example.com"},
    )
    code = sent[0][1]
    wrong_code = f"{(int(code) + 1) % 1_000_000:06d}"

    for _ in range(5):
        response = client.post(
            "/auth/password-reset/confirm",
            json={
                "email": "shopper@example.com",
                "code": wrong_code,
                "new_password": "new-secure-password",
            },
        )
        assert response.status_code == 400

    response = client.post(
        "/auth/password-reset/confirm",
        json={
            "email": "shopper@example.com",
            "code": code,
            "new_password": "new-secure-password",
        },
    )
    assert response.status_code == 400


def register_cart_user(client: TestClient, email: str) -> str:
    """Register, verify, and log in a user for cart API tests."""
    password = "a-secure-cart-password"
    registration = client.post(
        "/auth/register",
        json={"email": email, "password": password},
    )
    assert registration.status_code == 201
    verify_registered_email(client, email)
    login = client.post(
        "/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    return login.json()["access_token"]


def test_cart_requires_authentication_and_is_user_scoped(
    client: TestClient,
) -> None:
    """Require authentication and keep each user's cart isolated."""
    assert client.get("/cart").status_code == 401

    admin_headers = {"Authorization": f"Bearer {register_admin(client)}"}
    product = client.post(
        "/products",
        headers=admin_headers,
        json={"name": "Private cart item", "price": "1.00", "stock": 2},
    ).json()
    first_token = register_cart_user(client, "first-cart-user@example.com")
    first_headers = {"Authorization": f"Bearer {first_token}"}
    first_cart = client.get(
        "/cart",
        headers=first_headers,
    )
    assert first_cart.status_code == 200
    assert first_cart.json()["items"] == []
    added = client.post(
        "/cart/items",
        headers=first_headers,
        json={"product_id": product["id"], "quantity": 1},
    )
    assert added.status_code == 200

    second_token = register_cart_user(client, "second-cart-user@example.com")
    second_cart = client.get(
        "/cart",
        headers={"Authorization": f"Bearer {second_token}"},
    )
    assert second_cart.status_code == 200
    assert second_cart.json()["items"] == []


def test_cart_adds_and_updates_quantities_with_stock_validation(
    client: TestClient,
) -> None:
    """Check quantity increments, exact updates, and stock limits."""
    admin_headers = {"Authorization": f"Bearer {register_admin(client)}"}
    product = client.post(
        "/products",
        headers=admin_headers,
        json={"name": "Cart product", "price": "2.50", "stock": 5},
    ).json()
    user_headers = {
        "Authorization": (
            f"Bearer {register_cart_user(client, 'cart-quantity-user@example.com')}"
        )
    }

    first_add = client.post(
        "/cart/items",
        headers=user_headers,
        json={"product_id": product["id"], "quantity": 2},
    )
    assert first_add.status_code == 200
    assert first_add.json()["items"][0]["quantity"] == 2
    assert first_add.json()["subtotal"] == "5.00"

    second_add = client.post(
        "/cart/items",
        headers=user_headers,
        json={"product_id": product["id"], "quantity": 2},
    )
    assert second_add.json()["items"][0]["quantity"] == 4
    assert second_add.json()["subtotal"] == "10.00"

    updated = client.patch(
        f"/cart/items/{product['id']}",
        headers=user_headers,
        json={"quantity": 5},
    )
    assert updated.status_code == 200
    assert updated.json()["items"][0]["quantity"] == 5
    assert updated.json()["subtotal"] == "12.50"

    over_stock = client.patch(
        f"/cart/items/{product['id']}",
        headers=user_headers,
        json={"quantity": 6},
    )
    unknown_product = client.post(
        "/cart/items",
        headers=user_headers,
        json={"product_id": 9999, "quantity": 1},
    )
    invalid_quantity = client.post(
        "/cart/items",
        headers=user_headers,
        json={"product_id": product["id"], "quantity": 0},
    )
    assert over_stock.status_code == 409
    assert unknown_product.status_code == 404
    assert invalid_quantity.status_code == 422


def test_cart_uses_current_prices_and_product_deletion_removes_item(
    client: TestClient,
) -> None:
    """Reflect catalog price and stock changes and remove deleted products."""
    admin_headers = {"Authorization": f"Bearer {register_admin(client)}"}
    product = client.post(
        "/products",
        headers=admin_headers,
        json={"name": "Price-changing product", "price": "3.00", "stock": 5},
    ).json()
    user_headers = {
        "Authorization": (
            f"Bearer {register_cart_user(client, 'cart-price-user@example.com')}"
        )
    }
    added = client.post(
        "/cart/items",
        headers=user_headers,
        json={"product_id": product["id"], "quantity": 2},
    )
    assert added.status_code == 200

    updated_product = client.patch(
        f"/products/{product['id']}",
        headers=admin_headers,
        json={"price": "4.25", "stock": 1},
    )
    assert updated_product.status_code == 200
    current_cart = client.get("/cart", headers=user_headers)
    item = current_cart.json()["items"][0]
    assert item["unit_price"] == "4.25"
    assert item["line_total"] == "8.50"
    assert item["available_stock"] == 1
    assert item["is_available"] is False
    assert current_cart.json()["subtotal"] == "8.50"

    deleted_product = client.delete(
        f"/products/{product['id']}",
        headers=admin_headers,
    )
    assert deleted_product.status_code == 204
    cart_after_deletion = client.get("/cart", headers=user_headers)
    assert cart_after_deletion.json()["items"] == []
    assert cart_after_deletion.json()["subtotal"] == "0.00"


def test_cart_item_can_be_removed_and_cart_cleared(client: TestClient) -> None:
    """Remove a single item or clear all items from the authenticated cart."""
    admin_headers = {"Authorization": f"Bearer {register_admin(client)}"}
    product = client.post(
        "/products",
        headers=admin_headers,
        json={"name": "Removable product", "price": "1.00", "stock": 3},
    ).json()
    user_headers = {
        "Authorization": (
            f"Bearer {register_cart_user(client, 'cart-remove-user@example.com')}"
        )
    }
    add_payload = {"product_id": product["id"], "quantity": 1}
    assert client.post(
        "/cart/items",
        headers=user_headers,
        json=add_payload,
    ).status_code == 200

    removed = client.delete(
        f"/cart/items/{product['id']}",
        headers=user_headers,
    )
    assert removed.status_code == 204
    assert client.get("/cart", headers=user_headers).json()["items"] == []

    client.post("/cart/items", headers=user_headers, json=add_payload)
    cleared = client.delete("/cart", headers=user_headers)
    assert cleared.status_code == 204
    assert client.get("/cart", headers=user_headers).json()["items"] == []
