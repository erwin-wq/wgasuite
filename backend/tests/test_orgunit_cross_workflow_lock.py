"""Cross-workflow OU claim (follow-up of DIR-003.7) and the global claim-lock order.

Every workflow that can put something into an Organizational Unit, or change it, takes the
``orgunit:<id>`` advisory claim and refuses while a delete of that OU is pending, executing or
unresolved. All Google clients are fakes; nothing here contacts Google.
"""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import (
    GoogleWorkspaceOrgUnitDeleteConfirmation,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
    WorkspaceTenantReauthenticationGrant,
)
from app.services import google_workspace_mutation_safety as kernel
from app.services.google_workspace_mutation_safety import (
    MUTATION_CLAIM_LOCK_ORDER,
    MutationClaimLockOrderError,
    acquire_mutation_claim_lock,
    orgunit_claim,
    orgunit_delete_is_active,
)
from tests import test_google_workspace_user_creation as creation_tests
from tests import test_google_workspace_user_undelete as undelete_tests
from tests.orgunit_write_fakes import SESSION
from tests.test_google_workspace_orgunit_write_hardening import HARNESSES, Harness

PENDING_CODE = GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PENDING
FLOW_OU = {
    "orgunit_create": "id:root",  # parent of the new unit
    "orgunit_description": None,  # filled from the description fixture below
    "user_orgunit_move": "id:engineering",  # destination
}
ACTIVE = ("pending", "executing", "unknown")
SERVICES = Path(__file__).resolve().parents[1] / "app" / "services"


def _flow_ou(flow: str) -> str:
    if flow == "orgunit_description":
        from tests import test_google_workspace_orgunit_description as description_tests

        return description_tests.TARGET.id
    ou = FLOW_OU[flow]
    assert ou is not None
    return ou


def add_ou_delete(
    db: Session,
    *,
    organization_id: UUID,
    customer_id: UUID,
    connector_id: UUID,
    actor_id: UUID,
    org_unit_id: str,
    status: str = "pending",
    expires_in: timedelta = timedelta(minutes=5),
) -> GoogleWorkspaceOrgUnitDeleteConfirmation:
    grant = WorkspaceTenantReauthenticationGrant(
        actor_user_id=actor_id,
        purpose="google_workspace_orgunit_delete",
        token_digest=uuid4().hex + uuid4().hex,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        created_at=datetime.now(UTC),
    )
    db.add(grant)
    db.flush()
    row = GoogleWorkspaceOrgUnitDeleteConfirmation(
        organization_id=organization_id,
        customer_id=customer_id,
        connector_config_id=connector_id,
        connector_config_revision=1,
        actor_user_id=actor_id,
        session_binding_digest="s" * 64,
        reauthentication_grant_id=grant.id,
        google_customer_id="C-synthetic",
        target_org_unit_id=org_unit_id,
        target_name="Target",
        target_path="/Target",
        parent_org_unit_id="id:00root",
        parent_path="/",
        state_fingerprint="0" * 64,
        token_digest=uuid4().hex + uuid4().hex,
        status=status,
        expires_at=datetime.now(UTC) + expires_in,
    )
    db.add(row)
    db.commit()
    return row


def _harness_delete(db: Session, harness: Harness, org_unit_id: str, **kwargs: Any) -> None:
    add_ou_delete(
        db,
        organization_id=harness.connector.organization_id,
        customer_id=harness.connector.organization.customer_id,
        connector_id=harness.connector.id,
        actor_id=harness.actor.id,
        org_unit_id=org_unit_id,
        **kwargs,
    )


# --- OU create / description / user move --------------------------------------------------


@pytest.mark.parametrize("status", ACTIVE)
@pytest.mark.parametrize("flow", sorted(HARNESSES))
def test_ou_write_preview_refused_while_delete_is_active(
    db_session: Session, flow: str, status: str
) -> None:
    harness = HARNESSES[flow](db_session)
    _harness_delete(db_session, harness, _flow_ou(flow), status=status)

    with pytest.raises(GoogleWorkspaceError) as raised:
        harness.preview(SESSION)

    assert raised.value.code == PENDING_CODE
    assert db_session.scalar(select(harness.model)) is None
    assert harness.writes() == 0


@pytest.mark.parametrize("flow", sorted(HARNESSES))
def test_ou_write_execute_refused_when_delete_started_after_preview(
    db_session: Session, flow: str
) -> None:
    harness = HARNESSES[flow](db_session)
    preview = harness.preview(SESSION)
    _harness_delete(db_session, harness, _flow_ou(flow))

    with pytest.raises(GoogleWorkspaceError) as raised:
        harness.execute(preview.confirmation_token, SESSION)

    assert raised.value.code == PENDING_CODE
    assert harness.writes() == 0
    db_session.expire_all()
    row = db_session.scalar(select(harness.model))
    assert row is not None and row.status == "rejected"


@pytest.mark.parametrize("flow", sorted(HARNESSES))
def test_ou_write_allowed_when_delete_is_expired_or_final(db_session: Session, flow: str) -> None:
    harness = HARNESSES[flow](db_session)
    _harness_delete(db_session, harness, _flow_ou(flow), expires_in=timedelta(minutes=-1))
    assert harness.preview(SESSION).confirmation_token


@pytest.mark.parametrize("flow", sorted(HARNESSES))
def test_ou_claim_matches_ids_with_or_without_prefix(db_session: Session, flow: str) -> None:
    harness = HARNESSES[flow](db_session)
    bare = _flow_ou(flow).removeprefix("id:")
    _harness_delete(db_session, harness, bare)
    with pytest.raises(GoogleWorkspaceError) as raised:
        harness.preview(SESSION)
    assert raised.value.code == PENDING_CODE


def test_delete_of_another_ou_does_not_block(db_session: Session) -> None:
    harness = HARNESSES["user_orgunit_move"](db_session)
    _harness_delete(db_session, harness, "id:some-other-unit", status="unknown")
    assert harness.preview(SESSION).confirmation_token


# --- user creation --------------------------------------------------------------------------


def _creation_delete(db: Session, connector: Any, actor: Any, **kwargs: Any) -> None:
    add_ou_delete(
        db,
        organization_id=connector.organization_id,
        customer_id=connector.organization.customer_id,
        connector_id=connector.id,
        actor_id=actor.id,
        org_unit_id="id:engineering",
        **kwargs,
    )


@pytest.mark.parametrize("status", ACTIVE)
def test_user_creation_preview_refused_while_target_ou_delete_is_active(
    db_session: Session, status: str
) -> None:
    service, factory, _, _, _, connector, actor = creation_tests.creation_service(db_session)
    _creation_delete(db_session, connector, actor, status=status)

    with pytest.raises(GoogleWorkspaceError) as raised:
        creation_tests.preview(service, connector, actor)

    assert raised.value.code == PENDING_CODE
    assert db_session.scalar(select(GoogleWorkspaceUserCreationConfirmation)) is None


def test_user_creation_execute_refused_when_ou_delete_started_after_preview(
    db_session: Session,
) -> None:
    service, factory, _, _, _, connector, actor = creation_tests.creation_service(
        db_session, write_response=creation_tests.insert_response()
    )
    grant = creation_tests.preview(service, connector, actor)
    _creation_delete(db_session, connector, actor)

    with pytest.raises(GoogleWorkspaceError) as raised:
        service.execute_creation(
            actor=actor,
            organization_id=connector.organization_id,
            confirmation_token=grant.confirmation_token,
            initial_password=creation_tests.PASSWORD_MARKER,
        )

    assert raised.value.code == PENDING_CODE
    inserts = [
        call for client in factory.issued for call in client.calls if call["method"] == "insert"
    ]
    assert inserts == []
    db_session.expire_all()
    row = db_session.scalar(select(GoogleWorkspaceUserCreationConfirmation))
    assert row is not None and row.status == "rejected"


# --- user restore ---------------------------------------------------------------------------


def _undelete_delete(setup: Any, db: Session, **kwargs: Any) -> None:
    add_ou_delete(
        db,
        organization_id=setup.organization.id,
        customer_id=setup.organization.customer_id,
        connector_id=setup.connector.id,
        actor_id=setup.actor.id,
        org_unit_id=undelete_tests.OU_ID,
        **kwargs,
    )


@pytest.mark.parametrize("status", ACTIVE)
def test_restore_preview_refused_while_target_ou_delete_is_active(
    db_session: Session, status: str
) -> None:
    setup = undelete_tests.setup_service(db_session, [])
    _undelete_delete(setup, db_session, status=status)

    with pytest.raises(GoogleWorkspaceError) as raised:
        undelete_tests.authorize(setup)

    assert raised.value.code == PENDING_CODE
    assert db_session.scalar(select(GoogleWorkspaceUserUpdateConfirmation)) is None
    assert setup.factory.calls == []


def test_restore_execute_refused_when_ou_delete_started_after_preview(
    db_session: Session,
) -> None:
    setup = undelete_tests.setup_service(db_session, [])
    preview = undelete_tests.authorize(setup)
    _undelete_delete(setup, db_session)

    with pytest.raises(GoogleWorkspaceError) as raised:
        undelete_tests.execute(setup, preview)

    assert raised.value.code == PENDING_CODE
    assert setup.factory.calls == []
    db_session.expire_all()
    row = db_session.scalar(select(GoogleWorkspaceUserUpdateConfirmation))
    assert row is not None and row.status == "rejected"


# --- reverse direction: OU delete sees a pending user creation into the OU -----------------


def test_ou_delete_conflict_check_includes_pending_user_creation(db_session: Session) -> None:
    from app.services.google_workspace_orgunit_delete import GoogleWorkspaceOrgUnitDeleteService

    service, _, _, _, _, connector, actor = creation_tests.creation_service(db_session)
    creation_tests.preview(service, connector, actor)
    delete_service = GoogleWorkspaceOrgUnitDeleteService.__new__(
        GoogleWorkspaceOrgUnitDeleteService
    )
    delete_service.db = db_session
    assert delete_service._conflicting_orgunit_write_exists(
        connector.organization_id, "id:engineering"
    )
    assert not delete_service._conflicting_orgunit_write_exists(
        connector.organization_id, "id:elsewhere"
    )


def test_orgunit_delete_is_active_is_tenant_scoped(db_session: Session) -> None:
    harness = HARNESSES["user_orgunit_move"](db_session)
    _harness_delete(db_session, harness, "id:engineering")
    assert orgunit_delete_is_active(
        db_session, organization_id=harness.connector.organization_id, org_unit_id="id:engineering"
    )
    assert not orgunit_delete_is_active(
        db_session, organization_id=uuid4(), org_unit_id="id:engineering"
    )


# --- global lock order ----------------------------------------------------------------------


def test_lock_order_allows_ascending_kinds_in_one_transaction(db_session: Session) -> None:
    organization_id = uuid4()
    acquire_mutation_claim_lock(db_session, organization_id, "user:u1")
    acquire_mutation_claim_lock(db_session, organization_id, "group:g1")
    acquire_mutation_claim_lock(db_session, organization_id, "group-member:g1:u1")
    acquire_mutation_claim_lock(db_session, organization_id, "group-owners:g1")
    acquire_mutation_claim_lock(db_session, organization_id, "address:a@example.com")
    acquire_mutation_claim_lock(db_session, organization_id, orgunit_claim("id:ou1"))
    # Re-taking a lock already held is not a reversal.
    acquire_mutation_claim_lock(db_session, organization_id, orgunit_claim("ou1"))


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("address:a@example.com", "user:u1"),
        ("orgunit:ou1", "address:a@example.com"),
        ("orgunit:ou1", "user:u1"),
        ("group-owners:g1", "group-member:g1:u1"),
        ("address:b@example.com", "address:a@example.com"),
    ],
)
def test_lock_order_reversal_fails_closed_before_locking(
    db_session: Session, first: str, second: str
) -> None:
    organization_id = uuid4()
    acquire_mutation_claim_lock(db_session, organization_id, first)
    with pytest.raises(MutationClaimLockOrderError):
        acquire_mutation_claim_lock(db_session, organization_id, second)


def test_lock_order_resets_with_each_transaction(db_session: Session) -> None:
    organization_id = uuid4()
    acquire_mutation_claim_lock(db_session, organization_id, "orgunit:ou1")
    db_session.commit()
    acquire_mutation_claim_lock(db_session, organization_id, "user:u1")
    db_session.rollback()
    acquire_mutation_claim_lock(db_session, organization_id, "user:u1")


def test_unknown_lock_kind_is_refused(db_session: Session) -> None:
    with pytest.raises(MutationClaimLockOrderError):
        acquire_mutation_claim_lock(db_session, uuid4(), "mystery:1")
    with pytest.raises(MutationClaimLockOrderError):
        acquire_mutation_claim_lock(db_session, uuid4(), "no-separator")


def _claim_kind(node: ast.expr) -> str | None:
    if isinstance(node, ast.JoinedStr) and node.values:
        head = node.values[0]
        if isinstance(head, ast.Constant) and isinstance(head.value, str):
            return head.value.partition(":")[0]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.partition(":")[0]
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "orgunit_claim"
    ):
        return "orgunit"
    return None


def test_every_claim_lock_in_services_uses_a_ranked_kind_in_order() -> None:
    """Static guard: each function takes its claim locks in ``MUTATION_CLAIM_LOCK_ORDER``.

    The runtime check covers the paths the suite exercises; this scan also covers the rest.
    """

    rank = {kind: index for index, kind in enumerate(MUTATION_CLAIM_LOCK_ORDER)}
    problems: list[str] = []
    seen_kinds: set[str] = set()
    for path in sorted(SERVICES.glob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            calls = sorted(
                (
                    node
                    for node in ast.walk(function)
                    if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "acquire_mutation_claim_lock"
                ),
                key=lambda node: (node.lineno, node.col_offset),
            )
            previous = -1
            for call in calls:
                claim = call.args[2] if len(call.args) >= 3 else None
                kind = _claim_kind(claim) if claim is not None else None
                where = f"{path.name}:{call.lineno} ({function.name})"
                if kind is None or kind not in rank:
                    problems.append(f"{where}: unranked claim kind {kind!r}")
                    continue
                seen_kinds.add(kind)
                if rank[kind] < previous:
                    problems.append(f"{where}: {kind!r} taken after a higher-ranked lock")
                previous = max(previous, rank[kind])
    assert problems == []
    assert {"user", "address", "orgunit"} <= seen_kinds
    assert kernel.MUTATION_CLAIM_LOCK_ORDER[-1] == "orgunit"
