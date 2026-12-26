"""Transaction-scoped tenant context propagation and PostgreSQL RLS helpers."""

from collections.abc import Generator
from contextlib import contextmanager, suppress
from contextvars import ContextVar

from sqlalchemy import text
from sqlalchemy.orm import Session

_current_org_id: ContextVar[str | None] = ContextVar("current_org_id", default=None)
_rls_bypass: ContextVar[bool] = ContextVar("rls_bypass", default=False)


def get_current_org_id() -> str | None:
    """Return the active organization ID bound to the current execution context."""
    return _current_org_id.get()


def is_rls_bypass_enabled() -> bool:
    """Return True only when an explicitly authorized platform-level context is active."""
    return _rls_bypass.get()


def apply_db_tenant_context(
    session: Session,
    *,
    org_id: str | None,
    bypass_rls: bool = False,
) -> None:
    """Apply transaction-local PostgreSQL RLS settings safely for pooled connections.

    Uses ``set_config(..., is_local => true)`` so values automatically reset at the end
    of the current transaction and cannot leak across pooled connections.
    """
    bind = session.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return

    session.execute(
        text("SELECT set_config('app.current_org_id', :org_id, true)"),
        {"org_id": org_id or ""},
    )
    session.execute(
        text("SELECT set_config('app.rls_bypass', :bypass, true)"),
        {"bypass": "true" if bypass_rls else "false"},
    )


def clear_db_tenant_context(session: Session) -> None:
    """Explicitly clear transaction-local tenant variables on PostgreSQL."""
    apply_db_tenant_context(session, org_id="", bypass_rls=False)


@contextmanager
def tenant_scope(
    org_id: str | None,
    *,
    session: Session | None = None,
    bypass_rls: bool = False,
) -> Generator[None, None, None]:
    """Bind tenant context for the duration of a block and always restore previous state."""
    org_token = _current_org_id.set(org_id)
    bypass_token = _rls_bypass.set(bypass_rls)
    try:
        if session is not None:
            apply_db_tenant_context(session, org_id=org_id, bypass_rls=bypass_rls)
        yield
    finally:
        if session is not None:
            # Session may already be closed/rolled back during exception unwinding.
            with suppress(Exception):
                apply_db_tenant_context(
                    session,
                    org_id=org_token.old_value
                    if org_token.old_value is not org_token.MISSING
                    else None,  # type: ignore[attr-defined]
                    bypass_rls=bool(
                        bypass_token.old_value
                        if bypass_token.old_value is not bypass_token.MISSING  # type: ignore[attr-defined]
                        else False
                    ),
                )
        _current_org_id.reset(org_token)
        _rls_bypass.reset(bypass_token)
