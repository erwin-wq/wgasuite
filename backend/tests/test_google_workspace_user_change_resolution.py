"""Customer-admin resolution of a stuck user change by correlation ID (read-only observation).

All rows are created by, or shaped like, the real workflows; Google is a small fake directory
that only offers reads, so a second write would fail the test.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import (
    AuditEvent,
    Customer,
    GoogleWorkspaceUserOrgUnitConfirmation,
    GoogleWorkspaceUserStatusConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
    User,
)
from app.services.google_workspace_mutation_safety import (
    EXECUTION_LEASE,
    conflicting_user_mutation_exists,
    finish_confirmation_execution,
)
from app.services.google_workspace_user_change_resolution import (
    TYPED_ACKNOWLEDGEMENT,
    GoogleWorkspaceUserChangeResolutionService,
)
from app.services.google_workspace_user_status import (
    GoogleWorkspaceUserStatusReconciliationService,
    UserStatusMutationAmbiguousError,
)
from app.services.google_workspace_user_update import (
    GoogleWorkspaceUserUpdateService,
    UserUpdateAmbiguousError,
)
from tests import test_google_workspace_user_alias as alias_tests
from tests import test_google_workspace_user_orgunit as move_tests
from tests import test_google_workspace_user_status as status_tests
from tests import test_google_workspace_user_update as update_tests
from tests.orgunit_write_fakes import SESSION, FakeAdminRoles
from tests.test_customer_data_scoping import (
    add_membership,
    add_user,
    create_customer,
    create_organization,
    login_headers,
)
from tests.test_google_workspace_connection import create_connector

Code = GoogleWorkspaceErrorCode
SETTINGS = SimpleNamespace(google_workspace_recovery_lockdown=False)
GOOGLE_CUSTOMER = "C-google-1"
OLD_EMAIL = "casey@example.test"
NEW_EMAIL = "renamed@example.test"
ALIAS = "casey.alias@example.test"
LONG_AGO = timedelta(days=1)


class Directory:
    """What Google shows now. Reads only."""

    def __init__(self) -> None:
        self.user: Any = replace(
            update_tests.identity(OLD_EMAIL, "user-1"), org_unit_path="/People"
        )
        self.admin = update_tests.identity("admin@example.com", "admin-1", admin=True)
        self.aliases: list[str] = []
        self.raw = update_tests.raw_user()
        self.error: GoogleWorkspaceError | None = None
        self.reads: list[str] = []
        self.on_read: Callable[[], None] = lambda: None

    def lookup_by_id(self, **kwargs: Any) -> Any:
        self.reads.append("user")
        assert kwargs["user_id"] == "user-1"
        self.on_read()
        if self.error is not None:
            raise self.error
        if self.user is None:
            raise GoogleWorkspaceError(Code.GOOGLE_USER_NOT_FOUND)
        return self.user

    def lookup(self, **kwargs: Any) -> Any:
        self.reads.append("admin")
        assert kwargs["email"] == "admin@example.com"
        return self.admin

    # The two reads borrowed from the update and alias services.
    def _read_raw(self, *_: Any, **__: Any) -> dict[str, Any]:
        return self.raw

    _state_fingerprint = staticmethod(GoogleWorkspaceUserUpdateService._state_fingerprint)

    def _read_editable_aliases(self, *_: Any, **__: Any) -> list[str]:
        return self.aliases


@dataclass
class Setup:
    db: Session
    directory: Directory
    roles: FakeAdminRoles
    actor: Any
    connector: Any

    def service(self) -> GoogleWorkspaceUserChangeResolutionService:
        directory: Any = self.directory
        return GoogleWorkspaceUserChangeResolutionService(
            self.db,
            SETTINGS,  # type: ignore[arg-type]
            directory,
            self.roles,
            directory,
            directory,
        )

    def resolve(self, row_id: UUID, *, actor: Any = None, organization_id: Any = None) -> Any:
        return self.service().resolve_unknown(
            actor=actor or self.actor,
            organization_id=organization_id or self.connector.organization_id,
            correlation_id=row_id,
            typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
        )

    def refused(self, row_id: UUID, **kwargs: Any) -> GoogleWorkspaceErrorCode:
        with pytest.raises(GoogleWorkspaceError) as caught:
            self.resolve(row_id, **kwargs)
        return caught.value.code

    def blocks(self) -> bool:
        return conflicting_user_mutation_exists(
            self.db, organization_id=self.connector.organization_id, target_google_id="user-1"
        )


def make_setup(db: Session) -> Setup:
    connector, actor = create_connector(db)
    return Setup(db, Directory(), FakeAdminRoles(), actor, connector)


def add_row(
    setup: Setup, operation: str, *, status: str = "unknown", age: timedelta = LONG_AGO
) -> Any:
    submitted = datetime.now(UTC) - age
    common: dict[str, Any] = {
        "organization_id": setup.connector.organization_id,
        "customer_id": setup.connector.organization.customer_id,
        "connector_config_id": setup.connector.id,
        "actor_user_id": setup.actor.id,
        "google_customer_id": GOOGLE_CUSTOMER,
        "target_google_id": "user-1",
        "token_digest": uuid4().hex * 2,
        "status": status,
        "expires_at": submitted + timedelta(minutes=5),
        "consumed_at": submitted,
    }
    row: Any
    if operation in {"suspend", "reactivate"}:
        row = GoogleWorkspaceUserStatusConfirmation(
            **common,
            operation=operation,
            target_primary_email=OLD_EMAIL,
            expected_suspended=operation == "reactivate",
            requested_suspended=operation == "suspend",
        )
    elif operation == "user_orgunit_move":
        row = GoogleWorkspaceUserOrgUnitConfirmation(
            **common,
            target_primary_email=OLD_EMAIL,
            expected_source_path="/People",
            destination_org_unit_id="id:engineering",
            destination_path="/Engineering",
        )
    else:
        row = GoogleWorkspaceUserUpdateConfirmation(
            **common,
            connector_config_revision=1,
            expected_primary_email=OLD_EMAIL,
            destination_email_key={
                "primary_email_rename": NEW_EMAIL,
                "user_alias_add": ALIAS,
                "user_alias_remove": ALIAS,
            }.get(operation),
            operation=operation,
            changed_fields="[]",
            requested_changes_digest="b" * 64,
            state_fingerprint=Directory._state_fingerprint(update_tests.raw_user()),
        )
    setup.db.add(row)
    setup.db.commit()
    return row


def status_of(setup: Setup, row: Any) -> str:
    setup.db.expire_all()
    return row.status


def show(setup: Setup, **changes: Any) -> None:
    setup.directory.user = replace(setup.directory.user, **changes)


# --- the reported block, end to end ---------------------------------------------------------


def test_applied_suspend_that_nobody_reconciled_can_be_closed_and_frees_the_user(
    db_session: Session,
) -> None:
    target = status_tests.identity(OLD_EMAIL, "user-1")
    write = status_tests.FakeDirectoryClient(TimeoutError("timeout"))
    service, factory, connector, actor, lookup = status_tests.status_service(
        db_session, [write], target=target
    )
    change = {
        "actor": actor,
        "organization_id": connector.organization_id,
        "operation": "suspend",
    }
    preview = service.preview_change(**change, user_email=OLD_EMAIL)
    with pytest.raises(UserStatusMutationAmbiguousError) as ambiguous:
        service.execute_change(**change, confirmation_token=preview.confirmation_token)
    # The correlation ID is known from the preview, also when the request itself dies.
    assert ambiguous.value.correlation_id == preview.correlation_id
    row = db_session.scalar(select(GoogleWorkspaceUserStatusConfirmation))
    assert row is not None
    row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    row.consumed_at = datetime.now(UTC) - timedelta(minutes=6)
    db_session.commit()

    # Google did apply it, the window is over, and both existing ways out are closed.
    lookup.identities[OLD_EMAIL] = replace(target, suspended=True, suspension_reason="ADMIN")
    with pytest.raises(GoogleWorkspaceError) as expired:
        GoogleWorkspaceUserStatusReconciliationService(db_session, service).reconcile_change(
            **change, confirmation_token=preview.confirmation_token
        )
    assert expired.value.code == Code.GOOGLE_USER_RECONCILIATION_EXPIRED
    with pytest.raises(GoogleWorkspaceError) as repeated:
        service.preview_change(**change, user_email=OLD_EMAIL)
    assert repeated.value.code == Code.GOOGLE_USER_ALREADY_SUSPENDED
    setup = Setup(db_session, Directory(), FakeAdminRoles(), actor, connector)
    show(setup, suspended=True, customer_id=target.customer_id)
    assert setup.blocks()

    result = setup.resolve(UUID(preview.correlation_id or ""))

    assert result.status == "observed_unattributed"
    assert result.observed_state == "requested_state"
    assert "cannot be conclusively attributed to WGASuite" in result.message
    assert status_of(setup, row) == "reconciled"
    assert not setup.blocks()
    assert len(factory.calls) == 1  # only the original write


@pytest.mark.parametrize("operation", ["suspend", "user_orgunit_move"])
def test_another_user_workflow_is_blocked_before_and_free_after_resolution(
    db_session: Session, operation: str
) -> None:
    other = update_tests.setup_service(db_session, [update_tests.raw_user()])
    connector = other.organization.connector_configs[0]
    setup = Setup(db_session, Directory(), FakeAdminRoles(), other.actor, connector)
    row = add_row(setup, operation)
    show(setup, suspended=True, org_unit_path="/Engineering")

    def preview_profile() -> Any:
        return other.service.preview_profile(
            actor=other.actor,
            organization_id=other.organization.id,
            target_google_id="user-1",
            changes={"department": "Engineering"},
        )

    with pytest.raises(GoogleWorkspaceError) as blocked:
        preview_profile()
    assert blocked.value.code == Code.GOOGLE_USER_UPDATE_CONFIRMATION_USED

    setup.resolve(row.id)

    assert preview_profile().target_google_id == "user-1"


def test_move_preview_carries_the_correlation_id(db_session: Session) -> None:
    move, _, connector, actor, _ = move_tests.service(
        db_session, move_tests.user_response("/People")
    )
    preview = move.preview_move(
        actor=actor,
        organization_id=connector.organization_id,
        user_id="user-1",
        destination_org_unit_id="id:engineering",
        session_binding=SESSION,
    )
    row = db_session.scalar(select(GoogleWorkspaceUserOrgUnitConfirmation))
    assert row is not None and preview.correlation_id == str(row.id)


# --- what an observation concludes ----------------------------------------------------------

APPLIED: dict[str, Callable[[Setup], None]] = {
    "suspend": lambda s: show(s, suspended=True),
    "reactivate": lambda s: show(s, suspended=False),
    "user_orgunit_move": lambda s: show(s, org_unit_path="/Engineering"),
    "primary_email_rename": lambda s: show(s, primary_email="Renamed@example.test"),
    "user_alias_add": lambda s: s.directory.aliases.append(ALIAS),
    "user_alias_remove": lambda s: None,
}
PREVIOUS: dict[str, Callable[[Setup], None]] = {
    "suspend": lambda s: None,
    "reactivate": lambda s: show(s, suspended=True),
    "user_orgunit_move": lambda s: None,
    "primary_email_rename": lambda s: None,
    "user_alias_add": lambda s: None,
    "user_alias_remove": lambda s: s.directory.aliases.append(ALIAS),
    "profile_update": lambda s: None,
}


@pytest.mark.parametrize("age", [timedelta(seconds=30), LONG_AGO], ids=["fresh", "old"])
@pytest.mark.parametrize("operation", sorted(APPLIED))
def test_requested_state_closes_as_reconciled_at_any_age(
    db_session: Session, operation: str, age: timedelta
) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, operation, age=age)
    APPLIED[operation](setup)

    result = setup.resolve(row.id)

    assert (result.operation, result.status) == (operation, "observed_unattributed")
    assert result.target_primary_email == OLD_EMAIL
    assert status_of(setup, row) == "reconciled"


@pytest.mark.parametrize("operation", sorted(PREVIOUS))
def test_previous_state_closes_as_not_applied_only_when_a_late_write_is_impossible(
    db_session: Session, operation: str
) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, operation, age=EXECUTION_LEASE - timedelta(minutes=1))
    PREVIOUS[operation](setup)

    # Google may still apply the timed-out request: nothing is concluded, the claim stays.
    assert setup.refused(row.id) == Code.USER_CHANGE_RESOLUTION_TOO_EARLY
    assert status_of(setup, row) == "unknown"
    assert setup.blocks()

    row.consumed_at = datetime.now(UTC) - EXECUTION_LEASE - timedelta(seconds=1)
    db_session.commit()
    result = setup.resolve(row.id)

    assert (result.status, result.observed_state) == ("observed_not_applied", "previous_state")
    assert status_of(setup, row) == "failed"
    assert not setup.blocks()


def test_late_apply_after_too_early_is_observed_on_the_next_attempt(db_session: Session) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "suspend", age=timedelta(minutes=2))
    assert setup.refused(row.id) == Code.USER_CHANGE_RESOLUTION_TOO_EARLY
    show(setup, suspended=True)
    assert setup.resolve(row.id).status == "observed_unattributed"


@pytest.mark.parametrize(
    ("operation", "changes", "shown"),
    [
        ("user_orgunit_move", {"org_unit_path": "/Sales"}, "/Sales"),
        ("primary_email_rename", {"primary_email": "third@example.test"}, "third@example.test"),
    ],
)
def test_state_changed_outside_wgasuite_closes_without_claiming_not_applied(
    db_session: Session, operation: str, changes: dict[str, Any], shown: str
) -> None:
    setup = make_setup(db_session)
    fresh = add_row(setup, operation, age=timedelta(minutes=2))
    show(setup, **changes)
    assert setup.refused(fresh.id) == Code.USER_CHANGE_RESOLUTION_TOO_EARLY
    fresh.consumed_at = datetime.now(UTC) - LONG_AGO
    db_session.commit()

    result = setup.resolve(fresh.id)

    assert (result.status, result.observed_state) == ("observed_not_visible", "other_state")
    assert "not visible now; it may have been applied earlier" in result.message
    assert shown in result.message
    assert status_of(setup, fresh) == "failed"


def test_changed_profile_is_acknowledged_without_claiming_an_outcome(db_session: Session) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "profile_update", age=timedelta(minutes=2))
    setup.directory.raw["name"]["givenName"] = "Changed"
    assert setup.refused(row.id) == Code.USER_CHANGE_RESOLUTION_TOO_EARLY
    row.consumed_at = datetime.now(UTC) - LONG_AGO
    db_session.commit()

    result = setup.resolve(row.id)

    assert result.status == "acknowledged_not_comparable"
    assert "cannot tell whether this change was applied" in result.message
    assert status_of(setup, row) == "reconciled"


# --- user gone ------------------------------------------------------------------------------


@pytest.mark.parametrize("operation", sorted(PREVIOUS))
def test_deleted_user_closes_without_claiming_not_applied(
    db_session: Session, operation: str
) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, operation)
    setup.directory.user = None

    result = setup.resolve(row.id)

    assert (result.status, result.observed_state) == ("observed_not_visible", "user_absent")
    assert status_of(setup, row) == "failed"


def test_deleted_user_inside_the_late_window_stays_open(db_session: Session) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "suspend", age=timedelta(minutes=2))
    setup.directory.user = None
    assert setup.refused(row.id) == Code.USER_CHANGE_RESOLUTION_TOO_EARLY
    assert status_of(setup, row) == "unknown"


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        ("no_privilege", Code.USER_CHANGE_RESOLUTION_PRIVILEGE_REQUIRED),
        ("ou_scoped", Code.USER_CHANGE_RESOLUTION_PRIVILEGE_REQUIRED),
        ("no_reader", Code.USER_CHANGE_RESOLUTION_PRIVILEGE_REQUIRED),
        ("other_customer", Code.GOOGLE_TENANT_MISMATCH),
    ],
)
def test_absence_proves_nothing_without_a_customer_wide_observer(
    db_session: Session, evidence: str, expected: GoogleWorkspaceErrorCode
) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "suspend")
    setup.directory.user = None
    if evidence == "no_privilege":
        setup.roles.grant("GROUPS_RETRIEVE")
    elif evidence == "ou_scoped":
        setup.roles.grant("USERS_RETRIEVE", scope_type="ORG_UNIT")
    elif evidence == "no_reader":
        setup.roles = None  # type: ignore[assignment]
    else:
        setup.directory.admin = replace(setup.directory.admin, customer_id="C-other")

    assert setup.refused(row.id) == expected
    assert status_of(setup, row) == "unknown"


def test_delegated_user_reader_is_enough_to_prove_absence(db_session: Session) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "suspend")
    setup.directory.user = None
    setup.roles.grant("USERS_RETRIEVE")
    assert setup.resolve(row.id).observed_state == "user_absent"


# --- lease, races and late outcomes ---------------------------------------------------------


@pytest.mark.parametrize("operation", ["suspend", "user_orgunit_move", "user_alias_add"])
def test_executing_row_is_resolvable_only_after_its_lease(
    db_session: Session, operation: str
) -> None:
    setup = make_setup(db_session)
    row = add_row(
        setup, operation, status="executing", age=EXECUTION_LEASE - timedelta(minutes=1)
    )
    APPLIED[operation](setup)
    assert setup.refused(row.id) == Code.USER_CHANGE_RESOLUTION_IN_PROGRESS
    assert setup.directory.reads == []
    assert status_of(setup, row) == "executing"

    row.consumed_at = datetime.now(UTC) - EXECUTION_LEASE - timedelta(seconds=1)
    db_session.commit()
    result = setup.resolve(row.id)

    assert result.previous_status == "executing"
    assert status_of(setup, row) == "reconciled"


@pytest.mark.parametrize("late", ["succeeded", "failed", "unknown"])
def test_late_outcome_of_the_original_request_never_reopens_a_closed_row(
    db_session: Session, late: Any
) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "suspend", status="executing")
    setup.resolve(row.id)

    assert not finish_confirmation_execution(
        db_session, type(row), row.id, late, token_digest=row.token_digest
    )
    assert status_of(setup, row) == "failed"


@pytest.mark.parametrize("concurrent", ["concluded", "reissued"])
def test_losing_a_race_during_the_observation_reports_nothing_resolved(
    db_session: Session, concurrent: str
) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "suspend")
    show(setup, suspended=True)

    def race() -> None:
        row.status = "failed" if concurrent == "concluded" else "unknown"
        if concurrent == "reissued":  # a later attempt on the same row, also unknown
            row.token_digest = "d" * 64
        db_session.commit()

    setup.directory.on_read = race
    assert setup.refused(row.id) == Code.USER_CHANGE_RESOLUTION_NOT_AVAILABLE
    assert status_of(setup, row) == ("failed" if concurrent == "concluded" else "unknown")


@pytest.mark.parametrize(
    "status", ["pending", "succeeded", "failed", "reconciled", "rejected", "expired"]
)
def test_only_unresolved_rows_are_resolvable(db_session: Session, status: str) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "suspend", status=status)
    assert setup.refused(row.id) == Code.USER_CHANGE_RESOLUTION_NOT_AVAILABLE
    assert setup.directory.reads == []
    assert status_of(setup, row) == status


@pytest.mark.parametrize(
    "operation", ["user_delete", "user_undelete", "password_reset", "password_change_required"]
)
def test_platform_admin_operations_stay_out_of_scope(db_session: Session, operation: str) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, operation)
    assert setup.refused(row.id) == Code.USER_CHANGE_RESOLUTION_NOT_AVAILABLE
    assert status_of(setup, row) == "unknown"


# --- tenant and authorization ---------------------------------------------------------------


def test_another_customer_admin_can_resolve_and_outsiders_cannot(db_session: Session) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "suspend")
    show(setup, suspended=True)
    outsider = add_user(db_session, "outsider@example.test")
    assert setup.refused(row.id, actor=outsider) == Code.ORGANIZATION_ACCESS_DENIED
    viewer = add_user(db_session, "viewer@example.test")
    customer_id = str(setup.connector.organization.customer_id)
    add_membership(db_session, viewer, customer_id, "customer_viewer")
    assert setup.refused(row.id, actor=viewer) == Code.ORGANIZATION_ACCESS_DENIED
    assert setup.directory.reads == []

    colleague = add_user(db_session, "colleague@example.test")
    add_membership(db_session, colleague, customer_id, "customer_admin")
    db_session.refresh(colleague)
    result = setup.resolve(row.id, actor=colleague)

    assert result.resolved_by_original_actor is False
    assert status_of(setup, row) == "reconciled"


def test_row_of_another_tenant_is_not_visible(db_session: Session) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "suspend")
    other, _ = create_connector(db_session)
    code = setup.refused(row.id, organization_id=other.organization_id)
    assert code == Code.USER_CHANGE_RESOLUTION_NOT_AVAILABLE
    assert status_of(setup, row) == "unknown"


def test_changed_customer_binding_is_refused_before_any_read(db_session: Session) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "suspend")
    customer = Customer(name="Other customer", slug=f"other-{uuid4().hex}")
    db_session.add(customer)
    db_session.flush()
    row.customer_id = customer.id
    db_session.commit()
    assert setup.refused(row.id) == Code.USER_CHANGE_RESOLUTION_CONNECTION_CHANGED
    assert setup.directory.reads == []


def test_foreign_google_customer_or_failed_read_leaves_the_row_open(db_session: Session) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "suspend")
    show(setup, suspended=True, customer_id="C-other")
    assert setup.refused(row.id) == Code.GOOGLE_TENANT_MISMATCH
    setup.directory.error = GoogleWorkspaceError(Code.GOOGLE_TIMEOUT, retryable=True)
    assert setup.refused(row.id) == Code.GOOGLE_TIMEOUT
    assert status_of(setup, row) == "unknown"


def test_recovery_lockdown_and_wrong_acknowledgement_are_refused(db_session: Session) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "suspend")
    service = setup.service()
    arguments = {
        "actor": setup.actor,
        "organization_id": setup.connector.organization_id,
        "correlation_id": row.id,
    }
    with pytest.raises(GoogleWorkspaceError) as wrong:
        service.resolve_unknown(**arguments, typed_acknowledgement="acknowledge unknown")
    assert wrong.value.code == Code.USER_CHANGE_RESOLUTION_NOT_AVAILABLE
    service.settings = SimpleNamespace(  # type: ignore[assignment]
        google_workspace_recovery_lockdown=True
    )
    with pytest.raises(GoogleWorkspaceError) as locked:
        service.resolve_unknown(**arguments, typed_acknowledgement=TYPED_ACKNOWLEDGEMENT)
    assert locked.value.code == Code.RECOVERY_LOCKDOWN
    assert setup.directory.reads == []


# --- related gaps ---------------------------------------------------------------------------


@pytest.mark.parametrize("live", ["suspend", "reactivate"])
def test_final_or_stale_status_row_never_hides_the_live_sibling(
    db_session: Session, live: str
) -> None:
    setup = make_setup(db_session)
    sibling = "reactivate" if live == "suspend" else "suspend"
    add_row(setup, sibling, status="failed")
    live_row = add_row(setup, live, status="executing", age=timedelta(seconds=5))
    assert setup.blocks()
    organization_id = setup.connector.organization_id
    # The own-family stale exception skips stale rows only, never the live sibling.
    db_session.query(GoogleWorkspaceUserStatusConfirmation).filter_by(operation=sibling).update(
        {"status": "unknown"}
    )
    db_session.commit()
    assert conflicting_user_mutation_exists(
        db_session,
        organization_id=organization_id,
        target_google_id="user-1",
        own_model_recovering_stale=GoogleWorkspaceUserStatusConfirmation,
    )
    live_row.status = "failed"
    db_session.commit()
    assert not conflicting_user_mutation_exists(
        db_session,
        organization_id=organization_id,
        target_google_id="user-1",
        own_model_recovering_stale=GoogleWorkspaceUserStatusConfirmation,
    )


def _ambiguous_profile(db: Session, *reads: Any) -> tuple[Any, Any]:
    other = update_tests.setup_service(
        db,
        [
            update_tests.raw_user(),
            update_tests.raw_user(),
            GoogleWorkspaceError(Code.GOOGLE_TIMEOUT),
            *reads,
        ],
    )
    arguments = {
        "actor": other.actor,
        "organization_id": other.organization.id,
        "changes": {"given_name": "Changed"},
    }
    preview = other.service.preview_profile(**arguments, target_google_id="user-1")
    with pytest.raises(UserUpdateAmbiguousError):
        other.service.execute_profile(**arguments, confirmation_token=preview.confirmation_token)

    def reconcile() -> Any:
        return other.service.reconcile(
            **arguments,
            confirmation_token=preview.confirmation_token,
            new_primary_email=None,
            poll_delays=(0.0,),
            sleeper=lambda _: None,
        )

    return other, reconcile


def test_profile_reconcile_closes_the_row_it_observed(db_session: Session) -> None:
    applied = update_tests.raw_user()
    applied["name"]["givenName"] = "Changed"
    _, reconcile = _ambiguous_profile(db_session, applied)

    assert reconcile().status == "observed_unattributed"

    db_session.expire_all()
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "reconciled"


def test_profile_reconcile_leaves_unobserved_and_live_rows_open(db_session: Session) -> None:
    _, reconcile = _ambiguous_profile(db_session, update_tests.raw_user())
    assert reconcile().status == "unknown"
    row = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    assert row.status == "unknown"
    row.status = "executing"
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as live:
        reconcile()
    assert live.value.code == Code.GOOGLE_USER_UPDATE_RECONCILIATION_NOT_AVAILABLE
    db_session.expire_all()
    assert row.status == "executing"


# --- a request that dies mid-write is findable from its preview audit ------------------------


class ProcessDied(BaseException):
    """Not an Exception: no handler may turn it into a recorded outcome."""


@pytest.mark.parametrize(
    "operation",
    ["profile_update", "primary_email_rename", "user_alias_add", "user_alias_remove"],
)
def test_crashed_request_is_resolvable_with_the_id_from_the_preview_audit(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, operation: str
) -> None:
    free: dict[str, Any] = {"users": []}
    raw = update_tests.raw_user()
    execute_arguments: dict[str, Any]
    if operation.startswith("user_alias"):
        existing = [ALIAS] if operation == "user_alias_remove" else []
        reads = [alias_tests.alias_list(*existing)]
        if operation == "user_alias_add":
            reads.append(free)
        real: Any = alias_tests.setup_service(db_session, [*reads, *reads], aliases=existing)
        path = "aliases/add" if operation == "user_alias_add" else "aliases/remove"
        action = "alias"
        change: dict[str, Any] = {"alias": ALIAS}
        execute = real.service.execute
        execute_arguments = {"operation": operation, "typed_confirmation": ALIAS, **change}
        write, factory = "_write", "GoogleWorkspaceUserAliasService"
    elif operation == "primary_email_rename":
        real = update_tests.setup_service(db_session, [free, raw, free, raw])
        path, action = "rename", "rename"
        change = {"new_primary_email": NEW_EMAIL}
        execute = real.service.execute_rename
        execute_arguments = {"typed_confirmation": NEW_EMAIL, **change}
        write, factory = "_guarded_write", "GoogleWorkspaceUserUpdateService"
    else:
        real = update_tests.setup_service(db_session, [raw, raw])
        path, action = "profile", "profile"
        change = {"changes": {"given_name": "Changed"}}
        execute = real.service.execute_profile
        execute_arguments = change
        write, factory = "_guarded_write", "GoogleWorkspaceUserUpdateService"

    with patch(f"app.api.v1.router.{factory}.from_settings", return_value=real.service):
        preview = client.post(
            f"/api/v1/organizations/{real.organization.id}/google-workspace/users/{path}/preview",
            json={"target_google_id": "user-1", **change},
            headers=auth_headers,
        )
    assert preview.status_code == 200, preview.text
    event = db_session.scalars(
        select(AuditEvent).where(
            AuditEvent.action.contains(action), AuditEvent.outcome == "success"
        )
    ).one()
    assert event.metadata_json is not None
    if operation == "profile_update":  # the response carries the reviewed fields
        assert preview.json()["changes"][0]["proposed"] == "Changed"
    correlation_id = UUID(event.metadata_json["correlation_id"])

    row = db_session.scalars(select(GoogleWorkspaceUserUpdateConfirmation)).one()
    with patch.object(real.service, write, side_effect=ProcessDied), pytest.raises(ProcessDied):
        execute(
            actor=db_session.get(User, row.actor_user_id),
            organization_id=real.organization.id,
            confirmation_token=preview.json()["confirmation_token"],
            **execute_arguments,
        )
    connector = real.organization.connector_configs[0]
    setup = Setup(db_session, Directory(), FakeAdminRoles(), real.actor, connector)
    PREVIOUS[operation](setup)
    assert status_of(setup, row) == "executing"
    assert setup.refused(correlation_id) == Code.USER_CHANGE_RESOLUTION_IN_PROGRESS

    row.consumed_at = datetime.now(UTC) - EXECUTION_LEASE - timedelta(seconds=1)
    row.expires_at = datetime.now(UTC) - timedelta(minutes=5)
    db_session.commit()
    assert setup.blocks()
    result = setup.resolve(correlation_id)

    assert (result.operation, result.previous_status) == (operation, "executing")
    assert not setup.blocks()


# --- endpoint -------------------------------------------------------------------------------

FROM_SETTINGS = (
    "app.api.v1.user_change_resolution."
    "GoogleWorkspaceUserChangeResolutionService.from_settings"
)


def _url(organization_id: Any) -> str:
    return (
        f"/api/v1/organizations/{organization_id}/google-workspace/users/changes/resolve-unknown"
    )


def test_endpoint_resolves_and_audits_without_identities(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, "user_orgunit_move")
    show(setup, org_unit_path="/Engineering")
    body = {"correlation_id": str(row.id), "typed_acknowledgement": TYPED_ACKNOWLEDGEMENT}

    with patch(FROM_SETTINGS, return_value=setup.service()):
        url = _url(setup.connector.organization_id)
        response = client.post(url, json=body, headers=auth_headers)
        again = client.post(url, json=body, headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store, max-age=0"
    assert response.json()["status"] == "observed_unattributed"
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "user_change_resolution_not_available"
    events = db_session.scalars(
        select(AuditEvent)
        .where(AuditEvent.action == "google_workspace.user_change.unknown_resolved")
        .order_by(AuditEvent.created_at)
    ).all()
    assert sorted(event.outcome for event in events) == ["rejected", "success"]
    success = next(event for event in events if event.outcome == "success")
    assert success.object_id == "user-1"
    assert success.metadata_json == {
        "operation": "user_orgunit_move",
        "correlation_id": str(row.id),
        "previous_state": "unknown",
        "observed_state": "requested_state",
        "final_state": "observed_unattributed",
        "resolved_by_original_actor": True,
    }


@pytest.mark.parametrize(
    ("operation", "status", "outcome"),
    [
        ("suspend", "observed_not_applied", "failure"),
        ("user_orgunit_move", "observed_not_visible", "unknown"),
        ("profile_update", "acknowledged_not_comparable", "unknown"),
    ],
)
def test_audit_outcome_never_reads_as_an_applied_change_without_evidence(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
    operation: str,
    status: str,
    outcome: str,
) -> None:
    setup = make_setup(db_session)
    row = add_row(setup, operation)
    setup.directory.raw["name"]["givenName"] = "Changed"
    show(setup, org_unit_path="/Sales")
    with patch(FROM_SETTINGS, return_value=setup.service()):
        response = client.post(
            _url(setup.connector.organization_id),
            json={"correlation_id": str(row.id), "typed_acknowledgement": TYPED_ACKNOWLEDGEMENT},
            headers=auth_headers,
        )
    assert response.json()["status"] == status
    event = db_session.scalars(
        select(AuditEvent).where(
            AuditEvent.action == "google_workspace.user_change.unknown_resolved"
        )
    ).one()
    assert (event.outcome, event.reason) == (outcome, status)


@pytest.mark.parametrize("role", ["customer_user", "customer_viewer"])
def test_endpoint_requires_customer_admin_and_typed_acknowledgement(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, role: str
) -> None:
    customer = create_customer(client, auth_headers, f"Change RBAC {role}")
    organization = create_organization(client, auth_headers, customer["id"], "Change RBAC")
    operator = add_user(db_session, f"change-{role}@example.test")
    add_membership(db_session, operator, customer["id"], role)
    body = {"correlation_id": str(uuid4()), "typed_acknowledgement": TYPED_ACKNOWLEDGEMENT}
    url = _url(organization["id"])

    with patch(FROM_SETTINGS) as from_settings:
        denied = client.post(url, json=body, headers=login_headers(client, operator.email))
        untyped = client.post(
            url, json={**body, "typed_acknowledgement": "yes"}, headers=auth_headers
        )

    assert denied.status_code == 403
    assert untyped.status_code == 422
    from_settings.assert_not_called()
