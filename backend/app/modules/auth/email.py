"""Email delivery abstraction for auth and invitation workflows.

When no external email provider is configured, ``UnconfiguredEmailSender`` explicitly
returns ``False`` rather than pretending a message was delivered.
"""

import logging
from typing import Protocol

logger = logging.getLogger(__name__)


class EmailSender(Protocol):
    """Protocol for transactional email delivery providers."""

    def send_invitation(self, *, recipient: str, organization_name: str, role: str) -> bool: ...

    def send_email_verification(self, *, recipient: str) -> bool: ...


class UnconfiguredEmailSender:
    """Honest fallback used when no SMTP/API email provider is configured."""

    def send_invitation(self, *, recipient: str, organization_name: str, role: str) -> bool:
        logger.info(
            "Email provider not configured; invitation email was not sent",
            extra={"recipient_domain": recipient.split("@")[-1], "role": role},
        )
        return False

    def send_email_verification(self, *, recipient: str) -> bool:
        logger.info(
            "Email provider not configured; verification email was not sent",
            extra={"recipient_domain": recipient.split("@")[-1]},
        )
        return False
