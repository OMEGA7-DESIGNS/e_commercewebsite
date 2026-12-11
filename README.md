# E-commerce API

A FastAPI backend starter with a PostgreSQL product catalog and JWT-based user
authentication. Product browsing is public; creating, updating, and deleting
products requires an admin account.

## Code structure

- `models.py` defines the SQLAlchemy user, token, category, product, cart, and
  order models.
- `Category` groups products; products refer to a category with a nullable
  foreign key.
- Each user has one persistent `Cart`; `CartItem` stores a product and quantity.
- `PasswordResetCode` stores only a keyed hash of each short-lived reset code.
- New accounts must verify their email before logging in; existing accounts are
  preserved as verified by the email-verification migration.
- `config.py` loads and validates application settings from `.env` and the
  process environment.
- `services.py` contains the authentication, category, product, and cart
  business logic; `order_service.py` handles transactional checkout and orders.
- `email_service.py` sends password reset codes through SMTP with STARTTLS.
- `migrations/` contains Alembic schema migrations.
- `security.py` encapsulates password hashing, JWT handling, and admin bootstrap
  rules in `SecurityService`.
- `auth.py`, `routes.py`, `cart_routes.py`, and `order_routes.py` keep the
  FastAPI endpoints thin and delegate work to those services.

## Run locally

1. Create a PostgreSQL database named `ecommerce`.
2. Create a `.env` file in the project root with these variables:

   ```dotenv
   DATABASE_URL=postgresql+psycopg://user:password@localhost:5432/ecommerce
   JWT_SECRET_KEY=replace-with-a-random-secret-at-least-32-characters-long
   ADMIN_EMAILS=admin@example.com
   ADMIN_BOOTSTRAP_KEY=replace-with-a-private-admin-bootstrap-key
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USERNAME=your-email@example.com
   SMTP_PASSWORD=your-provider-app-password
   MAIL_FROM_EMAIL=your-email@example.com
   ```

3. Generate a strong JWT secret, for example:
   `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
4. Configure SMTP credentials from your email provider. If using Gmail, use an
   app password rather than your regular account password.
5. An email in `ADMIN_EMAILS` can register as an admin only when the matching
   `admin_key` is provided during registration.
6. Install dependencies, apply database migrations, and start the API. Settings
   are loaded from `.env` automatically:

   ```powershell
   uv sync
   uv run alembic upgrade head
   uv run uvicorn e_commerce_website.main:app --reload
5. Install dependencies and start the API:

   ```powershell
   uv sync
   uv run --env-file .env uvicorn e_commerce_website.main:app --reload
   ```

The API docs are available at `http://127.0.0.1:8000/docs`. Register and log in
there to obtain a bearer token; use the **Authorize** button for admin product
operations.

## Endpoints

- `POST /auth/register` and `POST /auth/login`
- Registration sends a verification code; new users must verify their address
  before they can log in.
- `POST /auth/email-verification/request` sends or resends a verification code.
- `POST /auth/email-verification/confirm` verifies the code and activates the
  account. Codes expire after 30 minutes, allow five attempts, and are limited
  to one request per minute.
- `POST /auth/refresh` rotates a single-use refresh token to issue a new access
  and refresh token; refresh tokens expire after 30 days.
- `POST /auth/logout` revokes the refresh-token session.
- `POST /auth/password-reset/request` sends a six-digit code to a registered
  account's email (the response does not reveal whether the account exists).
- `POST /auth/password-reset/confirm` verifies the code and replaces the password.
- `GET /products` and `GET /products/{product_id}` (public)
- `POST /products`, `PATCH /products/{product_id}`, and
  `DELETE /products/{product_id}` (admin only)
- `GET /products` is public and supports `search` (name/description),
  `min_price`, `max_price`, `in_stock_only`, `category_id`, `offset`, and `limit`.
- `GET /categories` and `GET /categories/{category_id}` are public;
  `POST /categories`, `PATCH /categories/{category_id}`, and
  `DELETE /categories/{category_id}` require an admin token.
- `GET /cart`, `POST /cart/items`, `PATCH /cart/items/{product_id}`,
  `DELETE /cart/items/{product_id}`, and `DELETE /cart` require a user token.
- Cart additions increment existing quantities. Cart updates check current
  stock; cart totals use current product prices, and stock is not reserved.
- `POST /orders/checkout` places an order from the signed-in user's cart,
  snapshots its delivery address and item prices, decrements stock, and clears
  the cart in one transaction. Orders start pending and unpaid.
- `GET /orders` and `GET /orders/{order_id}` let users view their own orders;
  `POST /orders/{order_id}/cancel` cancels a pending unpaid order and restores
  stock.
- Admins can view all orders with `GET /admin/orders`, record offline payment
  with `POST /admin/orders/{order_id}/mark-paid`, and advance paid orders through
  processing, shipped, and delivered with `PATCH /admin/orders/{order_id}/status`.
- `GET /health`

Payment-provider integration, refunds, taxes, and shipping charges are not
implemented yet.