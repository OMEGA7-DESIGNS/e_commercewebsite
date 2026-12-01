# E-commerce API

A FastAPI backend starter with a PostgreSQL product catalog and JWT-based user
authentication. Product browsing is public; creating, updating, and deleting
products requires an admin account.

## Code structure

- `models.py` defines the SQLAlchemy `User` and `Product` models.
- `PasswordResetCode` stores only a keyed hash of each short-lived reset code.
- `config.py` loads and validates application settings from `.env` and the
  process environment.
- `services.py` contains the `AuthService`, `PasswordResetService`, and
  `ProductService` business logic.
- `email_service.py` sends password reset codes through SMTP with STARTTLS.
- `security.py` encapsulates password hashing, JWT handling, and admin bootstrap
  rules in `SecurityService`.
- `auth.py` and `routes.py` keep the FastAPI endpoints thin and delegate work to
  those services.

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
6. Install dependencies and start the API. Settings are loaded from `.env`
   automatically:

   ```powershell
   uv sync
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
- `POST /auth/password-reset/request` sends a six-digit code to a registered
  account's email (the response does not reveal whether the account exists).
- `POST /auth/password-reset/confirm` verifies the code and replaces the password.
- `GET /products` and `GET /products/{product_id}` (public)
- `POST /products`, `PATCH /products/{product_id}`, and
  `DELETE /products/{product_id}` (admin only)
- `GET /health`

This initial backend does not yet include carts, orders, or email verification.