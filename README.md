# E-commerce API

A backend-only e-commerce API built with FastAPI and PostgreSQL (hosted on Supabase). It covers user accounts, a product catalog with images, carts, orders with stock reservation, and Flutterwave payments. There is no frontend: the API is explored through the interactive docs at `/docs`.

Product browsing is public. Managing products, categories and orders requires an admin account.

## Features

- **Accounts and security**
  - Registration with email verification before login.
  - JWT access tokens (30 minutes) and single-use rotating refresh tokens (30 days); reuse of a revoked token revokes the whole session family.
  - Progressive login lockout: 5 failed attempts lock the account for 30 minutes, then 2 hours, then 24 hours.
  - Per-IP rate limits on authentication routes.
  - Password reset by emailed six-digit code, with expiry and attempt limits.
  - Change password, which also ends all other sessions.
  - Admin accounts need an allow-listed email and a private bootstrap key.
- **Catalog**: categories, products, search, price, stock and category filters, sorting, and admin-managed product images stored in Supabase Storage (validated and re-encoded to WebP).
- **Cart**: one persistent cart per user, checked against available stock.
- **Orders**
  - Checkout snapshots the delivery address and item prices.
  - Stock is reserved for a limited time (30 minutes by default) and only deducted once the order is paid.
  - Unpaid orders expire and release their stock automatically.
  - Customers can cancel pending unpaid orders; admins move paid orders through processing, shipped and delivered.
- **Payments (Flutterwave v3)**
  - Hosted checkout, signed webhook, and server-side verification of every transaction.
  - Amount, currency and reference are checked; mismatches, late payments and duplicates go to a `payment_review` state for an admin to resolve.
- **Admin tools**: order list filtered by status, payment status and date range, manual mark-as-paid, and payment review resolution.

## Code structure

All application code is in `src/e_commerce_website/`.

| File | Purpose |
| --- | --- |
| `main.py` | App creation, middleware and router registration |
| `config.py` | Typed settings loaded from `.env` and the environment |
| `database.py` | Engine and session setup |
| `models.py` | SQLAlchemy models: users, tokens, codes, categories, products, carts, orders, payment attempts |
| `schemas.py` | Pydantic request and response models |
| `security.py` | Password hashing, JWTs, admin bootstrap rules |
| `services.py` | Auth, email verification, refresh token, password reset, product, category and cart logic |
| `order_service.py` | Checkout, reservations, payments, webhook handling, order management |
| `flutterwave.py` | Flutterwave API client |
| `image_storage.py` | Product image validation and Supabase Storage upload |
| `email_service.py` | SMTP email delivery (STARTTLS) |
| `rate_limiter.py` | slowapi limiter |
| `auth.py`, `routes.py`, `cart_routes.py`, `order_routes.py` | Thin FastAPI route modules |
| `expiry_job.py` | Background worker for reservation expiry and cleanup |
| `maintenance.py` | Deletes old refresh tokens and verification/reset codes |

Database schema changes are managed with Alembic in `migrations/`.

## Run locally

Requirements: Python 3.14, [uv](https://docs.astral.sh/uv/), and a PostgreSQL database (a Supabase project works).

1. Create a `.env` file in the project root:

   ```
   DATABASE_URL=postgresql+psycopg://user:password@host:5432/dbname
   JWT_SECRET_KEY=replace-with-a-random-secret-at-least-32-characters-long
   ADMIN_EMAILS=admin@example.com
   ADMIN_BOOTSTRAP_KEY=replace-with-a-private-admin-bootstrap-key

   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USERNAME=your-email@example.com
   SMTP_PASSWORD=your-provider-app-password
   MAIL_FROM_EMAIL=your-email@example.com

   SUPABASE_URL=https://your-project.supabase.co
   SUPABASE_SERVICE_ROLE_KEY=your-service-role-key
   SUPABASE_STORAGE_BUCKET=product-images

   FLUTTERWAVE_SECRET_KEY=your-flutterwave-secret-key
   FLUTTERWAVE_WEBHOOK_SECRET_HASH=your-webhook-secret-hash
   FLUTTERWAVE_REDIRECT_URL=https://your-site.example/payment-complete

   # Optional: how long unpaid orders hold stock (default 30)
   RESERVATION_TTL_MINUTES=30
   ```

   Generate a JWT secret with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. With Gmail, use an app password, not your account password. Never commit `.env`.

2. Install dependencies, apply migrations and start the API:

   ```
   uv sync
   uv run alembic upgrade head
   uv run uvicorn e_commerce_website.main:app --reload
   ```

3. Open `http://127.0.0.1:8000/docs`. Register, verify your email, log in, and use the Authorize button to call protected routes.

4. In a second terminal, start the maintenance worker so unpaid orders expire and old auth records are cleaned up:

   ```
   uv run python -m e_commerce_website.expiry_job --loop --interval 60
   ```

   Without `--loop` it does a single pass. `--cleanup-interval` (seconds, default 3600) controls how often old tokens and codes are purged. Other routes also release expired reservations as a safety net, but the worker keeps this running when nobody is calling the API.

## Endpoints

### Authentication

- `POST /auth/register` and `POST /auth/login`
- `POST /auth/email-verification/request` and `POST /auth/email-verification/confirm`
- `POST /auth/refresh` rotates the refresh token; `POST /auth/logout` revokes the session.
- `POST /auth/password-reset/request` and `POST /auth/password-reset/confirm`
- `GET /auth/me` returns the signed-in user.
- `POST /auth/change-password` needs the current password and revokes all refresh tokens.

### Catalog

- Public: `GET /products`, `GET /products/{product_id}`, `GET /categories`, `GET /categories/{category_id}`.
- `GET /products` supports `search`, `min_price`, `max_price`, `in_stock_only`, `category_id`, `sort_by` (`newest`, `price`, `name`), `order` (`asc`, `desc`), `offset` and `limit`.
- Admin only: create, update and delete products and categories; `PUT` and `DELETE /products/{product_id}/image` manage the product image.

### Cart

- `GET /cart`, `POST /cart/items`, `PATCH /cart/items/{product_id}`, `DELETE /cart/items/{product_id}`, `DELETE /cart` (signed-in users).
- Quantities are checked against available stock (stock minus reserved stock). Totals use current prices.

### Orders and payments

- `POST /orders/checkout` creates a pending, unpaid order from the cart and reserves stock.
- `GET /orders`, `GET /orders/{order_id}` and `POST /orders/{order_id}/cancel` for the owner.
- The payment route starts a Flutterwave checkout for an active order, and `POST /payments/flutterwave/webhook` receives Flutterwave notifications.
- Admin: `GET /admin/orders` with filters `status`, `payment_status`, `created_from` and `created_to`; `POST /admin/orders/{order_id}/mark-paid`; `PATCH /admin/orders/{order_id}/status`; and a route to resolve orders in `payment_review`.

See `/docs` for the exact paths and request bodies.

## How an order works

1. **Checkout**: the cart becomes an order (`pending`, `unpaid`). Quantities are reserved for 30 minutes; on-hand stock is untouched.
2. **Payment**: the customer pays through Flutterwave. The webhook verifies the transaction with Flutterwave, checks amount, currency and reference, then marks the order paid and converts the reservation into a real stock deduction.
3. **Expiry**: if payment does not arrive in time, the order becomes `expired` and the reserved stock is released.
4. **Problems**: a payment that does not match, arrives after expiry, or is duplicated puts the order in `payment_review` for an admin to fulfil or mark as refunded.
5. **Fulfilment**: an admin moves paid orders through `processing`, `shipped` and `delivered`.

## Current limitations

- Payments have not been tested against a live Flutterwave account, and the project is not deployed.
- All prices and payments use NGN.
- There is no frontend, delivery scheduling, shipping fee, tax or refund processing; refunds are recorded manually.
- Rate limiting is in-memory per process, which is fine for a single instance but would need shared storage to run several.
