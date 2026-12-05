"""SMTP email delivery for account verification and password recovery."""

import smtplib
import ssl
from email.message import EmailMessage

from .config import Settings


class SMTPEmailService:
    """Validate SMTP configuration and send account-related email messages."""

    def __init__(self, settings: Settings) -> None:
        """Store the settings used for SMTP connections and message metadata."""
        self._settings = settings

    def validate_configuration(self) -> None:
        """Ensure required sender and consistent optional credentials are set."""
        if not self._settings.smtp_host or not self._settings.mail_from_email:
            raise RuntimeError(
                "SMTP_HOST and MAIL_FROM_EMAIL must be configured for email delivery"
            )
        username = (self._settings.smtp_username or "").strip()
        password = (
            self._settings.smtp_password.get_secret_value()
            if self._settings.smtp_password
            else ""
        )
        if bool(username) != bool(password):
            raise RuntimeError(
                "SMTP_USERNAME and SMTP_PASSWORD must be configured together"
            )

    def send_password_reset_code(self, recipient: str, code: str) -> None:
        """Send a short-lived password-reset code to the account email."""
        self.validate_configuration()
        message = EmailMessage()
        message["Subject"] = "Your password reset code"
        message["From"] = self._settings.mail_from_email
        message["To"] = recipient
        message.set_content(
            f"Your password reset code is {code}. "
            "It expires in 10 minutes. If you did not request this, "
            "you can ignore this email."
        )

        with smtplib.SMTP(
            self._settings.smtp_host,
            self._settings.smtp_port,
            timeout=10,
        ) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            username = (self._settings.smtp_username or "").strip()
            password = (
                self._settings.smtp_password.get_secret_value()
                if self._settings.smtp_password
                else ""
            )
            if username and password:
                smtp.login(username, password)
            smtp.send_message(message)

    def send_email_verification_code(self, recipient: str, code: str) -> None:
        """Send an email-verification code to a newly registered account."""
        self.validate_configuration()
        message = EmailMessage()
        message["Subject"] = "Verify your email address"
        message["From"] = self._settings.mail_from_email
        message["To"] = recipient
        message.set_content(
            f"Your email verification code is {code}. "
            "It expires in 30 minutes. If you did not create an account, "
            "you can ignore this email."
        )

        with smtplib.SMTP(
            self._settings.smtp_host,
            self._settings.smtp_port,
            timeout=10,
        ) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            username = (self._settings.smtp_username or "").strip()
            password = (
                self._settings.smtp_password.get_secret_value()
                if self._settings.smtp_password
                else ""
            )
            if username and password:
                smtp.login(username, password)
            smtp.send_message(message)
