import pytest
from fastapi.testclient import TestClient

from e_commerce_website.config import get_settings
from e_commerce_website.database import (
    get_engine,
    get_session_factory,
    normalize_database_url,
)
from e_commerce_website.main import app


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
    assert normalize_database_url(database_url) == expected_url


from e_commerce_website.database import get_engine, get_session_factory
from e_commerce_website.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    database_path = (tmp_path / "test.db").as_posix()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database_path}")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-key-at-least-32-characters")
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    monkeypatch.setenv("ADMIN_BOOTSTRAP_KEY", "test-admin-key")
    get_settings.cache_clear()
    get_session_factory.cache_clear()
    get_engine.cache_clear()

    with TestClient(app) as test_client:
        yield test_client

    get_session_factory.cache_clear()
    get_engine.cache_clear()
    get_settings.cache_clear()


def register_admin(client: TestClient) -> str:
    response = client.post(
        "/auth/register",
        json={
            "email": "admin@example.com",
            "password": "a-secure-test-password",
            "admin_key": "test-admin-key",
        },
    )
    assert response.status_code == 201

    response = client.post(
        "/auth/login",
        json={
            "email": "admin@example.com",
            "password": "a-secure-test-password",
        },
    )
    assert response.status_code == 200
    return response.json()["access_token"]


def test_admin_bootstrap_key_required(client: TestClient) -> None:
    response = client.post(
        "/auth/register",
        json={"email": "admin@example.com", "password": "a-secure-test-password"},
    )

    assert response.status_code == 403


def test_product_crud_requires_admin_and_supports_public_reads(
    client: TestClient,
) -> None:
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


def test_regular_user_cannot_manage_products(client: TestClient) -> None:
    response = client.post(
        "/auth/register",
        json={"email": "shopper@example.com", "password": "a-secure-test-password"},
    )
    assert response.status_code == 201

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
