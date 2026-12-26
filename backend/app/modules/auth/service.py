"""Authentication and user profile business logic."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ConflictError, UnauthorizedError, ValidationAppError
from app.core.security import (
    DUMMY_PASSWORD_HASH,
    create_access_token,
    generate_opaque_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.core.tenant import apply_db_tenant_context
from app.core.types import AuditOutcome, PlatformRole, UserStatus
from app.modules.audit.service import AuditService
from app.modules.auth.models import RefreshToken, User


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _ensure_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


class AuthService:
    """Manages registration, login, refresh-token rotation/replay detection, and logout."""

    def __init__(self, settings: Settings, audit_service: AuditService | None = None) -> None:
        self._settings = settings
        self._audit = audit_service or AuditService()

    def register(
        self,
        session: Session,
        *,
        email: str,
        password: str,
        full_name: str,
    ) -> User:
        normalized_email = email.strip().lower()
        existing = session.execute(
            select(User).where(User.email == normalized_email)
        ).scalar_one_or_none()
        if existing is not None:
            raise ConflictError("An account with this email already exists.", code="email_exists")

        user = User(
            email=normalized_email,
            full_name=full_name.strip(),
            password_hash=hash_password(password),
            platform_role=PlatformRole.USER.value,
            status=UserStatus.ACTIVE.value,
            email_verified=False,
        )
        session.add(user)
        session.flush()
        apply_db_tenant_context(session, org_id=None, bypass_rls=True)
        self._audit.record(
            session,
            action="auth.register",
            target_type="user",
            target_id=user.id,
            actor_user_id=user.id,
            actor_email=user.email,
            outcome=AuditOutcome.SUCCESS,
        )
        session.commit()
        session.refresh(user)
        return user

    def _issue_token_pair(
        self,
        session: Session,
        *,
        user: User,
        family_id: str | None = None,
    ) -> tuple[str, str, int, RefreshToken]:
        access_token, _jti, _access_exp = create_access_token(
            subject=user.id,
            platform_role=user.platform_role,
            settings=self._settings,
        )
        raw_refresh = generate_opaque_token(48)
        now = _utc_now()
        refresh_record = RefreshToken(
            user_id=user.id,
            token_hash=hash_token(raw_refresh),
            family_id=family_id or str(uuid.uuid4()),
            expires_at=now + timedelta(days=self._settings.refresh_token_expire_days),
        )
        session.add(refresh_record)
        session.flush()
        expires_in = self._settings.access_token_expire_minutes * 60
        return access_token, raw_refresh, expires_in, refresh_record

    def login(
        self,
        session: Session,
        *,
        email: str,
        password: str,
    ) -> tuple[str, str, int, User]:
        normalized_email = email.strip().lower()
        user = session.execute(
            select(User).where(User.email == normalized_email)
        ).scalar_one_or_none()

        # Always run scrypt verification to reduce user-enumeration timing signals.
        password_ok = verify_password(
            password, user.password_hash if user is not None else DUMMY_PASSWORD_HASH
        )
        if user is None or not password_ok:
            apply_db_tenant_context(session, org_id=None, bypass_rls=True)
            self._audit.record_and_commit(
                session,
                action="auth.login",
                target_type="user",
                target_id=user.id if user is not None else None,
                actor_user_id=user.id if user is not None else None,
                actor_email=normalized_email,
                outcome=AuditOutcome.DENIED,
                metadata={"reason": "invalid_credentials"},
            )
            raise UnauthorizedError("Invalid email or password.", code="invalid_credentials")

        if user.status != UserStatus.ACTIVE.value:
            apply_db_tenant_context(session, org_id=None, bypass_rls=True)
            self._audit.record_and_commit(
                session,
                action="auth.login",
                target_type="user",
                target_id=user.id,
                actor_user_id=user.id,
                actor_email=user.email,
                outcome=AuditOutcome.DENIED,
                metadata={"reason": "account_not_active", "status": user.status},
            )
            raise UnauthorizedError("Invalid email or password.", code="invalid_credentials")

        user.last_login_at = _utc_now()
        access_token, raw_refresh, expires_in, _ = self._issue_token_pair(session, user=user)
        apply_db_tenant_context(session, org_id=None, bypass_rls=True)
        self._audit.record(
            session,
            action="auth.login",
            target_type="user",
            target_id=user.id,
            actor_user_id=user.id,
            actor_email=user.email,
            outcome=AuditOutcome.SUCCESS,
        )
        session.commit()
        session.refresh(user)
        return access_token, raw_refresh, expires_in, user

    def refresh(
        self,
        session: Session,
        *,
        raw_refresh_token: str,
    ) -> tuple[str, str, int, User]:
        """Atomically consume a refresh token and issue exactly one replacement.

        Uses a database-level conditional UPDATE (compare-and-swap on ``revoked_at IS NULL``
        and ``expires_at > now``) inside a single transaction. Under PostgreSQL READ COMMITTED,
        competing transactions block on the row lock and re-evaluate the predicate after the
        winner commits, guaranteeing at most one transaction consumes the token. Any losing
        competitor observes ``rowcount == 0``, detects replay, and revokes the entire token
        family (including the winner's freshly committed replacement).
        """
        digest = hash_token(raw_refresh_token)
        stored = session.execute(
            select(RefreshToken).where(RefreshToken.token_hash == digest)
        ).scalar_one_or_none()
        if stored is None:
            raise UnauthorizedError("Invalid refresh token.", code="invalid_refresh_token")

        now = _utc_now()
        consume_result = session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.id == stored.id,
                RefreshToken.revoked_at.is_(None),
                RefreshToken.expires_at > now,
            )
            .values(revoked_at=now)
            .execution_options(synchronize_session=False)
        )

        if consume_result.rowcount != 1:
            current = session.execute(
                select(RefreshToken)
                .where(RefreshToken.id == stored.id)
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()

            if (
                current is not None
                and current.revoked_at is None
                and _ensure_aware(current.expires_at) <= now
            ):
                session.execute(
                    update(RefreshToken)
                    .where(RefreshToken.id == stored.id, RefreshToken.revoked_at.is_(None))
                    .values(revoked_at=now)
                )
                session.commit()
                raise UnauthorizedError("Refresh token has expired.", code="refresh_token_expired")

            # Replay detected (sequential or concurrent): revoke the entire family.
            self._revoke_family(session, family_id=stored.family_id, now=now)
            apply_db_tenant_context(session, org_id=None, bypass_rls=True)
            self._audit.record_and_commit(
                session,
                action="auth.refresh_replay_detected",
                target_type="refresh_token_family",
                target_id=stored.family_id,
                actor_user_id=stored.user_id,
                outcome=AuditOutcome.DENIED,
                metadata={"reason": "reused_revoked_refresh_token"},
            )
            raise UnauthorizedError(
                "Refresh token has been revoked. Please sign in again.",
                code="refresh_token_reused",
            )

        user = session.get(User, stored.user_id)
        if user is None or user.status != UserStatus.ACTIVE.value:
            self._revoke_family(session, family_id=stored.family_id, now=now)
            apply_db_tenant_context(session, org_id=None, bypass_rls=True)
            self._audit.record_and_commit(
                session,
                action="auth.refresh_denied",
                target_type="user",
                target_id=stored.user_id,
                actor_user_id=stored.user_id,
                outcome=AuditOutcome.DENIED,
                metadata={"reason": "account_not_active"},
            )
            raise UnauthorizedError("Account is not active.", code="account_inactive")

        access_token, new_raw_refresh, expires_in, new_record = self._issue_token_pair(
            session, user=user, family_id=stored.family_id
        )
        session.execute(
            update(RefreshToken)
            .where(RefreshToken.id == stored.id)
            .values(replaced_by_token_id=new_record.id)
        )
        apply_db_tenant_context(session, org_id=None, bypass_rls=True)
        self._audit.record(
            session,
            action="auth.token_refreshed",
            target_type="user",
            target_id=user.id,
            actor_user_id=user.id,
            actor_email=user.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={"family_id": stored.family_id},
        )
        session.commit()
        return access_token, new_raw_refresh, expires_in, user

    def logout(self, session: Session, *, raw_refresh_token: str, actor_user: User | None) -> None:
        digest = hash_token(raw_refresh_token)
        stored = session.execute(
            select(RefreshToken).where(RefreshToken.token_hash == digest)
        ).scalar_one_or_none()
        if stored is not None:
            now = _utc_now()
            self._revoke_family(session, family_id=stored.family_id, now=now)
            apply_db_tenant_context(session, org_id=None, bypass_rls=True)
            self._audit.record(
                session,
                action="auth.logout",
                target_type="user",
                target_id=stored.user_id,
                actor_user_id=actor_user.id if actor_user else stored.user_id,
                actor_email=actor_user.email if actor_user else None,
                outcome=AuditOutcome.SUCCESS,
            )
            session.commit()

    def update_profile(self, session: Session, *, user: User, full_name: str) -> User:
        user.full_name = full_name.strip()
        apply_db_tenant_context(session, org_id=None, bypass_rls=True)
        self._audit.record(
            session,
            action="user.profile_updated",
            target_type="user",
            target_id=user.id,
            actor_user_id=user.id,
            actor_email=user.email,
            outcome=AuditOutcome.SUCCESS,
        )
        session.commit()
        session.refresh(user)
        return user

    def change_password(
        self,
        session: Session,
        *,
        user: User,
        current_password: str,
        new_password: str,
    ) -> None:
        if not verify_password(current_password, user.password_hash):
            apply_db_tenant_context(session, org_id=None, bypass_rls=True)
            self._audit.record_and_commit(
                session,
                action="user.password_change_failed",
                target_type="user",
                target_id=user.id,
                actor_user_id=user.id,
                actor_email=user.email,
                outcome=AuditOutcome.DENIED,
                metadata={"reason": "invalid_current_password"},
            )
            raise UnauthorizedError("Current password is incorrect.", code="invalid_credentials")

        if current_password == new_password:
            raise ValidationAppError("New password must differ from the current password.")

        now = _utc_now()
        user.password_hash = hash_password(new_password)
        user.password_changed_at = now
        # Revoke all existing refresh tokens on password change.
        session.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        apply_db_tenant_context(session, org_id=None, bypass_rls=True)
        self._audit.record(
            session,
            action="user.password_changed",
            target_type="user",
            target_id=user.id,
            actor_user_id=user.id,
            actor_email=user.email,
            outcome=AuditOutcome.SUCCESS,
        )
        session.commit()

    def _revoke_family(self, session: Session, *, family_id: str, now: datetime) -> None:
        session.execute(
            update(RefreshToken)
            .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
