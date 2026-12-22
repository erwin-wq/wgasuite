from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
)
from app.services.audit import sanitize_audit_metadata

CONFIRMATION_LIFETIME = timedelta(minutes=5)
AMBIGUOUS_MUTATION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT,
        GoogleWorkspaceErrorCode.GOOGLE_NETWORK_ERROR,
        GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE,
    }
)
BLOCKING_CONFIRMATION_STATUSES = frozenset(
    {"executing", "succeeded", "unknown", "reconciled"}
)
RECONCILIATION_MAX_WAIT_SECONDS = 20.0
RECONCILIATION_REQUEST_TIMEOUT_SECONDS = 5.0
RECONCILIATION_BACKOFF_SECONDS = (0.0, 0.5, 1.0, 2.0)

ConfirmationStatus = Literal[
    "pending",
    "executing",
    "succeeded",
    "failed",
    "unknown",
    "reconciled",
    "rejected",
    "expired",
]


@dataclass(frozen=True)
class ConfirmationGrant:
    """A short-lived secret returned once while only its digest is persisted."""

    token: str
    token_digest: str
    expires_at: datetime


@dataclass(frozen=True)
class ReconciliationAttempt:
    """One bounded read-only observation opportunity."""

    number: int
    request_timeout_seconds: float


def confirmation_token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_confirmation(*, now: datetime | None = None) -> ConfirmationGrant:
    issued_at = aware_utc(now or datetime.now(UTC))
    token = secrets.token_urlsafe(32)
    return ConfirmationGrant(
        token=token,
        token_digest=confirmation_token_digest(token),
        expires_at=issued_at + CONFIRMATION_LIFETIME,
    )


def aware_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def confirmation_is_expired(
    expires_at: datetime,
    *,
    now: datetime | None = None,
) -> bool:
    return aware_utc(expires_at) <= aware_utc(now or datetime.now(UTC))


def confirmation_blocks_new_preview(
    status: str,
    expires_at: datetime,
    *,
    now: datetime | None = None,
) -> bool:
    return status in BLOCKING_CONFIRMATION_STATUSES and not confirmation_is_expired(
        expires_at, now=now
    )


def connector_session_binding_matches(
    *,
    bound_connector_id: UUID,
    bound_revision: int | None,
    bound_session: str | None,
    connector_id: UUID,
    connector_revision: int,
    session_binding: str,
) -> bool:
    """Return whether a confirmation's connector and bearer-session bindings still hold.

    A confirmation without a recorded revision or session binding (issued before the binding
    existed) never matches, so a legacy approval can only be refused, never executed.
    """

    if bound_revision is None or not bound_session or not session_binding:
        return False
    return (
        bound_connector_id == connector_id
        and bound_revision == connector_revision
        and secrets.compare_digest(bound_session, session_binding)
    )


def bound_connector_is_current(
    db: Session, organization_id: UUID, connector_config_id: UUID
) -> bool:
    """Return whether the organization's Workspace connector is still the bound connector.

    Read-only reconciliation only needs the same connector record (tenant identity is enforced
    by the client factory and by each family's observation checks); a configuration revision
    change must not strand an unknown outcome that can only be resolved by observation.
    """

    from app.models import ConnectorConfig  # Imported lazily to keep the kernel light.

    current = db.scalar(
        select(ConnectorConfig.id).where(
            ConnectorConfig.organization_id == organization_id,
            ConnectorConfig.connector_type == "google_workspace",
        )
    )
    return current is not None and current == connector_config_id


def confirmation_claim_is_active(
    status: str,
    expires_at: datetime,
    *,
    now: datetime | None = None,
) -> bool:
    """Return whether a cross-workflow claim must remain exclusive."""

    if status in {"executing", "unknown"}:
        return True
    return status in {"pending", "succeeded", "reconciled"} and not confirmation_is_expired(
        expires_at, now=now
    )


def consume_confirmation(
    db: Session,
    model: type[Any],
    *,
    confirmation_id: UUID,
    token_digest: str,
    consumed_at: datetime | None = None,
) -> bool:
    """Atomically consume a pending, unexpired confirmation before an external write."""

    consumed_timestamp = aware_utc(consumed_at or datetime.now(UTC))
    consumed_id = db.execute(
        update(model)
        .where(
            model.id == confirmation_id,
            model.status == "pending",
            model.token_digest == token_digest,
            model.expires_at > consumed_timestamp,
        )
        .values(
            status="executing",
            consumed_at=consumed_timestamp,
        )
        .returning(model.id)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    db.commit()
    return consumed_id is not None


PRE_CONSUME_REJECTION_STATUSES: frozenset[str] = frozenset({"rejected", "expired"})


def transition_confirmation_status(
    db: Session,
    model: type[Any],
    confirmation_id: UUID,
    *,
    expected: Iterable[ConfirmationStatus],
    status: ConfirmationStatus,
) -> bool:
    """Compare-and-set: change the status only while it is one of ``expected``.

    Returns whether the row was updated. A concurrent execute that already consumed the
    confirmation (``executing``/``unknown``/``succeeded``/...) is never overwritten by a late
    rejection from a duplicate request.
    """

    updated_id = db.execute(
        update(model)
        .where(model.id == confirmation_id, model.status.in_(tuple(expected)))
        .values(status=status)
        .returning(model.id)
    ).scalar_one_or_none()
    db.commit()
    return updated_id is not None


def reject_pending_confirmation(
    db: Session,
    model: type[Any],
    confirmation_id: UUID,
    status: Literal["rejected", "expired"],
) -> bool:
    """Mark a still-pending confirmation rejected or expired; leave any other state alone."""

    return transition_confirmation_status(
        db, model, confirmation_id, expected=("pending",), status=status
    )


def set_confirmation_status(
    db: Session,
    model: type[Any],
    confirmation_id: UUID,
    status: ConfirmationStatus,
) -> None:
    """Set a confirmation status.

    ``rejected`` and ``expired`` are pre-consume outcomes, so they only apply to a row that is
    still ``pending`` (see ``reject_pending_confirmation``); other statuses are written as given.
    """

    if status in PRE_CONSUME_REJECTION_STATUSES:
        reject_pending_confirmation(db, model, confirmation_id, status)  # type: ignore[arg-type]
        return
    db.execute(update(model).where(model.id == confirmation_id).values(status=status))
    db.commit()


def mark_confirmation_reconciled(
    db: Session,
    model: type[Any],
    confirmation_id: UUID,
) -> bool:
    """Atomically finalize only an unknown confirmation after read-only observation."""

    updated_id = db.execute(
        update(model)
        .where(model.id == confirmation_id, model.status == "unknown")
        .values(status="reconciled")
        .returning(model.id)
    ).scalar_one_or_none()
    db.commit()
    return updated_id is not None


def is_ambiguous_mutation_error(error: GoogleWorkspaceError) -> bool:
    return error.code in AMBIGUOUS_MUTATION_CODES


def acquire_mutation_claim_lock(db: Session, organization_id: UUID, claim: str) -> None:
    """Serialize one operation claim on PostgreSQL until the current transaction commits."""

    if db.get_bind().dialect.name != "postgresql":
        return
    normalized_claim = claim.strip().casefold()
    digest = hashlib.sha256(f"{organization_id}:{normalized_claim}".encode()).digest()
    lock_key = int.from_bytes(digest[:8], byteorder="big", signed=True)
    db.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": lock_key})


def conflicting_user_mutation_exists(
    db: Session,
    *,
    organization_id: UUID,
    target_google_id: str,
    ignore_confirmation_id: UUID | None = None,
    include_user_security: bool = True,
) -> bool:
    """Check active cross-workflow claims after acquiring the shared target lock.

    ``ignore_confirmation_id`` lets a caller that is about to replace one specific, already
    final row (for example a completed user delete replaced by a restore preview) skip it.
    ``include_user_security=False`` is only for the DIR-001.5 user-security family itself, which
    serializes its own items per (operation, item) instead of per user.
    """

    from app.models import (  # Imported lazily to keep the kernel dependency-light.
        GoogleWorkspaceUserOrgUnitConfirmation,
        GoogleWorkspaceUserStatusConfirmation,
        GoogleWorkspaceUserUpdateConfirmation,
    )

    models = (
        GoogleWorkspaceUserOrgUnitConfirmation,
        GoogleWorkspaceUserStatusConfirmation,
        GoogleWorkspaceUserUpdateConfirmation,
    )
    for model in models:
        confirmation = db.scalar(
            select(model).where(
                model.organization_id == organization_id,
                model.target_google_id == target_google_id,
            )
        )
        if confirmation is None or (
            ignore_confirmation_id is not None and confirmation.id == ignore_confirmation_id
        ):
            continue
        if confirmation_claim_is_active(confirmation.status, confirmation.expires_at):
            return True
    if include_user_security:
        # DIR-001.5 keeps several rows per user (one per item); a write to Google that is still
        # executing or has an unknown outcome blocks the other user write families.
        from app.models import GoogleWorkspaceUserSecurityConfirmation

        security = GoogleWorkspaceUserSecurityConfirmation
        if db.scalars(
            select(security.id).where(
                security.organization_id == organization_id,
                security.target_google_id == target_google_id,
                security.status.in_(("executing", "unknown")),
            )
        ).first() is not None:
            return True
    return False


class BoundedReconciliationWindow:
    """Generate bounded, explicitly read-only reconciliation attempts."""

    def __init__(
        self,
        *,
        poll_delays: Sequence[float] = RECONCILIATION_BACKOFF_SECONDS,
        max_wait_seconds: float = RECONCILIATION_MAX_WAIT_SECONDS,
        request_timeout_seconds: float = RECONCILIATION_REQUEST_TIMEOUT_SECONDS,
        sleeper: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not poll_delays or poll_delays[0] != 0:
            raise ValueError("reconciliation polling must start without a delay")
        if max_wait_seconds <= 0 or request_timeout_seconds <= 0:
            raise ValueError("reconciliation timeouts must be positive")
        if any(delay < 0 for delay in poll_delays):
            raise ValueError("reconciliation delays cannot be negative")
        self.poll_delays = tuple(poll_delays)
        self.max_wait_seconds = max_wait_seconds
        self.request_timeout_seconds = request_timeout_seconds
        self.sleeper = sleeper
        self.monotonic = monotonic

    def attempts(self) -> Iterator[ReconciliationAttempt]:
        started_at = self.monotonic()
        for number, delay in enumerate(self.poll_delays, start=1):
            remaining = self.max_wait_seconds - (self.monotonic() - started_at)
            if remaining <= 0:
                break
            if delay:
                if delay >= remaining:
                    break
                self.sleeper(delay)
                remaining = self.max_wait_seconds - (self.monotonic() - started_at)
                if remaining <= 0:
                    break
            yield ReconciliationAttempt(
                number=number,
                request_timeout_seconds=min(self.request_timeout_seconds, remaining),
            )


def mutation_audit_metadata(
    metadata: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Validate hard-coded mutation audit metadata before persistence.

    General audit logging still sanitizes defensively. Mutation paths additionally fail
    their tests when a developer introduces a secret-bearing key or a non-JSON value.
    """

    if metadata is None:
        return None
    original = dict(metadata)
    sanitized = sanitize_audit_metadata(original)
    if sanitized != original:
        raise ValueError("mutation audit metadata contains a sensitive key")
    try:
        json.dumps(sanitized, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError("mutation audit metadata must be JSON-safe") from error
    return sanitized
