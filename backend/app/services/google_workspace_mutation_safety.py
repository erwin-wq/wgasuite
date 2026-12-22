from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
)
from app.services.audit import sanitize_audit_metadata

logger = logging.getLogger(__name__)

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
    values: Mapping[str, Any] | None = None,
) -> bool:
    """Compare-and-set: change the status only while it is one of ``expected``.

    Returns whether the row was updated. A concurrent execute that already consumed the
    confirmation (``executing``/``unknown``/``succeeded``/...) is never overwritten by a late
    rejection from a duplicate request, and a late post-write outcome never overwrites a row a
    reconcile or resolve-unknown already concluded. ``values`` are extra columns written in the
    same conditional update (for example the created object's immutable ID).
    """

    expected_statuses = tuple(expected)
    if not expected_statuses:
        raise ValueError("a conditional transition needs at least one expected status")
    updated_id = db.execute(
        update(model)
        .where(model.id == confirmation_id, model.status.in_(expected_statuses))
        .values(status=status, **dict(values or {}))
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


PostWriteStatus = Literal["succeeded", "failed", "unknown"]
POST_WRITE_STATUSES: frozenset[str] = frozenset({"succeeded", "failed", "unknown"})


def finish_confirmation_execution(
    db: Session,
    model: type[Any],
    confirmation_id: UUID,
    status: PostWriteStatus,
    *,
    values: Mapping[str, Any] | None = None,
) -> bool:
    """Record the outcome of the single Google write: only from ``executing``.

    The consuming request is the only one that may move its own ``executing`` row. If a
    stale-lease resolution or another resolver already concluded the row, this is a no-op and
    returns False; the caller still reports what Google answered to its own request.
    """

    if status not in POST_WRITE_STATUSES:
        raise ValueError(f"not a post-write status: {status!r}")
    changed = transition_confirmation_status(
        db, model, confirmation_id, expected=("executing",), status=status, values=values
    )
    if not changed:
        logger.warning(
            "Stale post-write transition ignored table=%s confirmation_id=%s status=%s",
            getattr(model, "__tablename__", model.__name__),
            confirmation_id,
            status,
        )
    return changed


def conclude_unknown_confirmation(
    db: Session,
    model: type[Any],
    confirmation_id: UUID,
    status: Literal["reconciled", "failed"],
    *,
    values: Mapping[str, Any] | None = None,
) -> bool:
    """Close an ``unknown`` outcome after a read-only observation: only from ``unknown``."""

    if status not in {"reconciled", "failed"}:
        raise ValueError(f"an unknown outcome closes as reconciled or failed, not {status!r}")
    return transition_confirmation_status(
        db, model, confirmation_id, expected=("unknown",), status=status, values=values
    )


def set_confirmation_status(
    db: Session,
    model: type[Any],
    confirmation_id: UUID,
    status: ConfirmationStatus,
) -> bool:
    """Conditionally set a confirmation status from the state it may legally come from.

    There is no unconditional status write:

    * ``rejected``/``expired`` are pre-consume outcomes and only apply to a ``pending`` row;
    * ``succeeded``/``failed``/``unknown`` are post-write outcomes and only apply to the
      ``executing`` row the request itself consumed (``finish_confirmation_execution``);
    * ``reconciled`` only closes an ``unknown`` row. A reconciliation that concludes ``failed``
      must call ``conclude_unknown_confirmation`` explicitly.

    Returns whether the row changed; a stale transition is a no-op.
    """

    if status in PRE_CONSUME_REJECTION_STATUSES:
        return reject_pending_confirmation(db, model, confirmation_id, status)  # type: ignore[arg-type]
    if status in POST_WRITE_STATUSES:
        return finish_confirmation_execution(db, model, confirmation_id, status)  # type: ignore[arg-type]
    if status == "reconciled":
        return conclude_unknown_confirmation(db, model, confirmation_id, "reconciled")
    raise ValueError(f"status {status!r} is only set by consume_confirmation or a preview")


def mark_confirmation_reconciled(
    db: Session,
    model: type[Any],
    confirmation_id: UUID,
) -> bool:
    """Atomically finalize only an unknown confirmation after read-only observation."""

    return conclude_unknown_confirmation(db, model, confirmation_id, "reconciled")


ACTIVE_CONFIRMATION_STATUSES: frozenset[str] = frozenset({"executing", "unknown"})


class ConfirmationReissueConflict(Exception):
    """A preview may not re-issue a row that is in flight or changed since it was read."""


def reissue_confirmation(
    db: Session,
    model: type[Any],
    row: Any,
    values: Mapping[str, Any],
) -> None:
    """Conditionally overwrite an existing confirmation row for a new preview.

    A preview reuses the one row per target. The overwrite (new token digest, ``pending``) only
    applies while the row still has the status *and* token digest this preview read, and never
    to an ``executing``/``unknown`` row. A concurrent execute that consumed the row in between
    therefore makes this a no-op instead of resetting an in-flight or written row to ``pending``
    (which could otherwise allow a second write). Raises ``ConfirmationReissueConflict`` when no
    row matched; callers refuse the preview with their "confirmation in use" error. The caller
    commits.
    """

    state = sa_inspect(row)
    if {"status", "token_digest"} & set(state.expired_attributes):
        # The row was expired (for example by a commit) after the preview read and checked it.
        # Reloading it now would replace the state the preview validated with whatever is
        # current, so refuse instead; the administrator simply previews again.
        raise ConfirmationReissueConflict
    read_status = row.status
    read_digest = row.token_digest
    if read_status in ACTIVE_CONFIRMATION_STATUSES:
        raise ConfirmationReissueConflict
    updated_id = db.execute(
        update(model)
        .where(
            model.id == row.id,
            model.status == read_status,
            model.token_digest == read_digest,
        )
        .values(**dict(values))
        .returning(model.id)
    ).scalar_one_or_none()
    if updated_id is None:
        raise ConfirmationReissueConflict


def is_ambiguous_mutation_error(error: GoogleWorkspaceError) -> bool:
    return error.code in AMBIGUOUS_MUTATION_CODES


# Global acquisition order of the per-tenant advisory claim locks. Within one transaction a
# workflow may only take locks in this order (and, within one kind, in ascending key order),
# so two workflows that need overlapping locks can never wait on each other in a cycle. The
# order follows what existing workflows already did: a user or group lock is taken before the
# address it touches (rename, aliases, restore), the membership lock before the group-owner lock
# (role changes), and the Organizational Unit lock last, because the destination OU of a user
# creation, restore or move is only known after the user/address claim is checked.
MUTATION_CLAIM_LOCK_ORDER: tuple[str, ...] = (
    "user",
    "group",
    "group-member",
    "group-owners",
    "address",
    "orgunit",
)
_LOCK_RANK = {kind: rank for rank, kind in enumerate(MUTATION_CLAIM_LOCK_ORDER)}
_HELD_LOCKS_INFO_KEY = "wgasuite_mutation_claim_locks"


class MutationClaimLockOrderError(RuntimeError):
    """A workflow tried to take claim locks out of the global order (a deadlock risk)."""


def _claim_sort_key(claim: str) -> tuple[int, str]:
    normalized = claim.strip().casefold()
    kind, separator, _ = normalized.partition(":")
    if not separator or kind not in _LOCK_RANK:
        raise MutationClaimLockOrderError(f"unknown mutation claim lock kind: {kind!r}")
    return _LOCK_RANK[kind], normalized


def _check_and_record_lock_order(db: Session, sort_key: tuple[int, str]) -> None:
    """Fail closed (before locking) when a lock would be taken out of the global order.

    The highest lock taken so far is remembered per root transaction in ``Session.info``;
    advisory transaction locks are released at commit/rollback, so a new transaction starts
    from an empty set. This runs on every dialect so the SQLite test-suite enforces the order.
    """

    get_transaction = getattr(db, "get_transaction", None)
    info = getattr(db, "info", None)
    if not callable(get_transaction) or not isinstance(info, dict):
        return
    transaction = get_transaction()
    if transaction is None:
        db.connection()  # autobegin, so the record below is bound to this transaction
        transaction = get_transaction()
    held = info.get(_HELD_LOCKS_INFO_KEY)
    if held is not None and held[0] is transaction and sort_key < held[1]:
        raise MutationClaimLockOrderError(
            f"claim lock {sort_key[1]!r} requested after {held[1][1]!r}; "
            f"locks must follow {MUTATION_CLAIM_LOCK_ORDER}"
        )
    if held is None or held[0] is not transaction or sort_key > held[1]:
        info[_HELD_LOCKS_INFO_KEY] = (transaction, sort_key)


def acquire_mutation_claim_lock(db: Session, organization_id: UUID, claim: str) -> None:
    """Serialize one operation claim on PostgreSQL until the current transaction commits.

    Claims are ``<kind>:<key>``; kinds must be acquired in ``MUTATION_CLAIM_LOCK_ORDER``.
    """

    sort_key = _claim_sort_key(claim)
    _check_and_record_lock_order(db, sort_key)
    if db.get_bind().dialect.name != "postgresql":
        return
    normalized_claim = sort_key[1]
    digest = hashlib.sha256(f"{organization_id}:{normalized_claim}".encode()).digest()
    lock_key = int.from_bytes(digest[:8], byteorder="big", signed=True)
    db.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": lock_key})


def orgunit_claim(org_unit_id: str) -> str:
    """The shared advisory claim for one Organizational Unit, by immutable ID."""

    normalized = org_unit_id.strip()
    if normalized.startswith("id:"):
        normalized = normalized[3:]
    return f"orgunit:{normalized}"


ACTIVE_ORGUNIT_DELETE_STATUSES = ("pending", "executing", "unknown")


def orgunit_delete_is_active(
    db: Session,
    *,
    organization_id: UUID,
    org_unit_id: str,
    now: datetime | None = None,
) -> bool:
    """Whether an OU delete confirmation for this OU is pending, executing or unresolved.

    Call after ``acquire_mutation_claim_lock(db, organization_id, orgunit_claim(...))`` so the
    answer cannot change before the caller's own confirmation write or consumption commits. An
    expired pending delete can no longer be consumed and does not block.
    """

    from app.models import GoogleWorkspaceOrgUnitDeleteConfirmation  # lazy: keep the kernel light

    model = GoogleWorkspaceOrgUnitDeleteConfirmation
    wanted = orgunit_claim(org_unit_id).partition(":")[2]
    rows = db.execute(
        select(model.target_org_unit_id, model.status, model.expires_at).where(
            model.organization_id == organization_id,
            model.status.in_(ACTIVE_ORGUNIT_DELETE_STATUSES),
        )
    ).all()
    for target_id, status, expires_at in rows:
        if orgunit_claim(target_id).partition(":")[2] != wanted:
            continue
        if status != "pending" or not confirmation_is_expired(expires_at, now=now):
            return True
    return False


def conflicting_user_mutation_exists(
    db: Session,
    *,
    organization_id: UUID,
    target_google_id: str,
    ignore_confirmation_id: UUID | None = None,
) -> bool:
    """Check active cross-workflow claims after acquiring the shared target lock.

    ``ignore_confirmation_id`` lets a caller that is about to replace one specific, already
    final row (for example a completed user delete replaced by a restore preview) skip it.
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
