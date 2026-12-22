"""Post-write and reconcile transitions are conditional on the expected prior state.

A late post-write outcome must never overwrite a row that a reconcile, resolve-unknown or
stale-lease resolver already concluded, and a reconcile must only close an ``unknown`` row.
Each family test simulates that concurrent resolver by concluding the row right after the
family consumed it (and before it records the Google outcome). All Google clients are fakes.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.models import (
    GoogleWorkspaceDelegateConfirmation,
    GoogleWorkspaceGroupAliasConfirmation,
    GoogleWorkspaceGroupChangeConfirmation,
    GoogleWorkspaceGroupMembershipConfirmation,
    GoogleWorkspaceLicenseChangeConfirmation,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserSecurityConfirmation,
    GoogleWorkspaceUserStatusConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
)
from app.services import (
    google_workspace_gmail_delegation,
    google_workspace_group_alias,
    google_workspace_group_changes,
    google_workspace_group_member_role,
    google_workspace_license_changes,
    google_workspace_orgunit_creation,
    google_workspace_orgunit_description,
    google_workspace_user_creation,
    google_workspace_user_delete,
    google_workspace_user_orgunit,
    google_workspace_user_security_writes,
    google_workspace_user_status,
    google_workspace_user_undelete,
)
from app.services.google_workspace_mutation_safety import (
    EXECUTION_LEASE,
    ConfirmationReissueConflict,
    MutationClaimLockOrderError,
    acquire_mutation_claim_lock,
    conclude_unknown_confirmation,
    conclude_unresolved_confirmation,
    confirmation_blocks_preview_without_resolver,
    consume_confirmation,
    finish_confirmation_execution,
    issue_confirmation,
    mark_confirmation_reconciled,
    reissue_confirmation,
    reject_pending_confirmation,
    set_confirmation_status,
    transition_confirmation_status,
)
from tests import test_google_workspace_gmail_delegation as gmail_tests
from tests import test_google_workspace_group_alias as group_alias_tests
from tests import test_google_workspace_group_changes as group_change_tests
from tests import test_google_workspace_group_delete as group_delete_tests
from tests import test_google_workspace_group_member_role as role_tests
from tests import test_google_workspace_license_changes as license_tests
from tests import test_google_workspace_user_creation as creation_tests
from tests import test_google_workspace_user_delete as delete_tests
from tests import test_google_workspace_user_security_writes as security_write_tests
from tests import test_google_workspace_user_status as status_tests
from tests import test_google_workspace_user_undelete as undelete_tests
from tests.orgunit_write_fakes import SESSION
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_orgunit_write_hardening import HARNESSES

SERVICES = Path(__file__).resolve().parents[1] / "app" / "services"


def _delegate_row(db: Session) -> tuple[Any, str]:
    connector, actor = create_connector(db)
    grant = issue_confirmation()
    row = GoogleWorkspaceDelegateConfirmation(
        organization_id=connector.organization_id,
        actor_user_id=actor.id,
        operation="remove",
        owner_google_id="owner-9",
        owner_primary_email="owner@example.test",
        delegate_google_id="delegate-9",
        delegate_primary_email="delegate@example.test",
        token_digest=grant.token_digest,
        expires_at=grant.expires_at,
    )
    db.add(row)
    db.commit()
    return row, grant.token_digest


def _status(db: Session, model: Any, row_id: Any) -> str:
    db.expire_all()
    return db.scalar(select(model.status).where(model.id == row_id))


# --- kernel ---------------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["succeeded", "failed", "unknown"])
def test_post_write_status_never_applies_to_a_pending_row(db_session: Session, status: str) -> None:
    row, digest = _delegate_row(db_session)
    model = GoogleWorkspaceDelegateConfirmation
    assert not set_confirmation_status(db_session, model, row.id, status, token_digest=digest)  # type: ignore[arg-type]
    assert not finish_confirmation_execution(db_session, model, row.id, status, token_digest=digest)  # type: ignore[arg-type]
    assert _status(db_session, model, row.id) == "pending"


@pytest.mark.parametrize("concluded", ["reconciled", "failed", "succeeded", "unknown"])
@pytest.mark.parametrize("late", ["succeeded", "failed", "unknown"])
def test_late_post_write_outcome_never_overwrites_a_concluded_row(
    db_session: Session, concluded: str, late: str
) -> None:
    row, digest = _delegate_row(db_session)
    model = GoogleWorkspaceDelegateConfirmation
    assert consume_confirmation(db_session, model, confirmation_id=row.id, token_digest=digest)
    db_session.execute(update(model).where(model.id == row.id).values(status=concluded))
    db_session.commit()

    assert not set_confirmation_status(db_session, model, row.id, late, token_digest=digest)  # type: ignore[arg-type]
    assert _status(db_session, model, row.id) == concluded


def test_post_write_outcome_applies_once_from_executing(db_session: Session) -> None:
    row, digest = _delegate_row(db_session)
    model = GoogleWorkspaceDelegateConfirmation
    assert consume_confirmation(db_session, model, confirmation_id=row.id, token_digest=digest)
    assert finish_confirmation_execution(db_session, model, row.id, "unknown", token_digest=digest)
    assert not finish_confirmation_execution(
        db_session, model, row.id, "succeeded", token_digest=digest
    )
    assert _status(db_session, model, row.id) == "unknown"


@pytest.mark.parametrize("prior", ["pending", "executing", "succeeded", "failed", "reconciled"])
def test_reconcile_only_closes_an_unknown_row(db_session: Session, prior: str) -> None:
    row, digest = _delegate_row(db_session)
    model = GoogleWorkspaceDelegateConfirmation
    db_session.execute(update(model).where(model.id == row.id).values(status=prior))
    db_session.commit()

    assert not conclude_unknown_confirmation(
        db_session, model, row.id, "failed", token_digest=digest
    )
    assert not conclude_unknown_confirmation(
        db_session, model, row.id, "reconciled", token_digest=digest
    )
    assert not mark_confirmation_reconciled(db_session, model, row.id, token_digest=digest)
    assert not set_confirmation_status(db_session, model, row.id, "reconciled", token_digest=digest)
    assert _status(db_session, model, row.id) == prior


def test_concurrent_reconciles_conclude_once(db_session: Session) -> None:
    row, digest = _delegate_row(db_session)
    model = GoogleWorkspaceDelegateConfirmation
    db_session.execute(update(model).where(model.id == row.id).values(status="unknown"))
    db_session.commit()
    assert conclude_unknown_confirmation(db_session, model, row.id, "failed", token_digest=digest)
    assert not conclude_unknown_confirmation(
        db_session, model, row.id, "reconciled", token_digest=digest
    )
    assert _status(db_session, model, row.id) == "failed"


def test_kernel_refuses_meaningless_transitions(db_session: Session) -> None:
    row, digest = _delegate_row(db_session)
    model = GoogleWorkspaceDelegateConfirmation
    with pytest.raises(ValueError):
        set_confirmation_status(db_session, model, row.id, "executing", token_digest=digest)
    with pytest.raises(ValueError):
        set_confirmation_status(db_session, model, row.id, "pending", token_digest=digest)
    with pytest.raises(ValueError):
        finish_confirmation_execution(db_session, model, row.id, "reconciled", token_digest=digest)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        conclude_unknown_confirmation(db_session, model, row.id, "succeeded", token_digest=digest)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        transition_confirmation_status(
            db_session, model, row.id, token_digest=digest, expected=(), status="failed"
        )
    with pytest.raises(ValueError):
        transition_confirmation_status(
            db_session, model, row.id, token_digest="", expected=("pending",), status="rejected"
        )


# --- kernel: transitions are bound to the attempt's token digest ----------------------------


def _reissue_as_second_attempt(db: Session, model: Any, row: Any) -> str:
    """Re-issue the shared row for attempt 2 (as a preview would once attempt 1 is final)."""

    second = issue_confirmation()
    db.refresh(row)
    reissue_confirmation(
        db,
        model,
        row,
        {
            "token_digest": second.token_digest,
            "status": "pending",
            "expires_at": second.expires_at,
            "consumed_at": None,
        },
        recover_stale_in_flight=True,
    )
    db.commit()
    return second.token_digest


def _age(db: Session, model: Any, row_id: Any, **values: Any) -> None:
    db.execute(
        update(model)
        .where(model.id == row_id)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    db.commit()


@pytest.mark.parametrize("late", ["succeeded", "failed", "unknown"])
def test_late_outcome_of_attempt_one_never_closes_attempt_two(
    db_session: Session, late: str
) -> None:
    row, first = _delegate_row(db_session)
    model = GoogleWorkspaceDelegateConfirmation
    assert consume_confirmation(db_session, model, confirmation_id=row.id, token_digest=first)
    assert finish_confirmation_execution(db_session, model, row.id, "unknown", token_digest=first)
    assert conclude_unknown_confirmation(db_session, model, row.id, "failed", token_digest=first)
    second = _reissue_as_second_attempt(db_session, model, row)
    assert consume_confirmation(db_session, model, confirmation_id=row.id, token_digest=second)

    # Attempt 1's late post-write outcome matches id + "executing" but not the digest.
    assert not finish_confirmation_execution(
        db_session,
        model,
        row.id,
        late,
        token_digest=first,  # type: ignore[arg-type]
    )
    assert not set_confirmation_status(
        db_session,
        model,
        row.id,
        late,
        token_digest=first,  # type: ignore[arg-type]
    )
    assert _status(db_session, model, row.id) == "executing"
    assert finish_confirmation_execution(
        db_session,
        model,
        row.id,
        late,
        token_digest=second,  # type: ignore[arg-type]
    )


def test_late_reconcile_of_attempt_one_never_closes_attempt_two(db_session: Session) -> None:
    row, first = _delegate_row(db_session)
    model = GoogleWorkspaceDelegateConfirmation
    assert consume_confirmation(db_session, model, confirmation_id=row.id, token_digest=first)
    assert finish_confirmation_execution(db_session, model, row.id, "unknown", token_digest=first)
    _age(db_session, model, row.id, expires_at=datetime.now(UTC) - timedelta(minutes=1))
    second = _reissue_as_second_attempt(db_session, model, row)
    assert consume_confirmation(db_session, model, confirmation_id=row.id, token_digest=second)
    assert finish_confirmation_execution(db_session, model, row.id, "unknown", token_digest=second)

    assert not mark_confirmation_reconciled(db_session, model, row.id, token_digest=first)
    assert not conclude_unknown_confirmation(
        db_session, model, row.id, "failed", token_digest=first
    )
    assert not conclude_unresolved_confirmation(
        db_session, model, row.id, "reconciled", token_digest=first
    )
    assert _status(db_session, model, row.id) == "unknown"
    assert mark_confirmation_reconciled(db_session, model, row.id, token_digest=second)


def test_stale_reject_of_attempt_one_never_rejects_attempt_two(db_session: Session) -> None:
    row, first = _delegate_row(db_session)
    model = GoogleWorkspaceDelegateConfirmation
    second = _reissue_as_second_attempt(db_session, model, row)

    assert not reject_pending_confirmation(
        db_session, model, row.id, "rejected", token_digest=first
    )
    assert not set_confirmation_status(db_session, model, row.id, "expired", token_digest=first)
    assert _status(db_session, model, row.id) == "pending"
    assert consume_confirmation(db_session, model, confirmation_id=row.id, token_digest=second)


def test_conclude_unresolved_leaves_a_live_execution_alone(db_session: Session) -> None:
    row, digest = _delegate_row(db_session)
    model = GoogleWorkspaceDelegateConfirmation
    assert consume_confirmation(db_session, model, confirmation_id=row.id, token_digest=digest)
    assert not conclude_unresolved_confirmation(
        db_session, model, row.id, "failed", token_digest=digest
    )
    assert _status(db_session, model, row.id) == "executing"
    _age(
        db_session,
        model,
        row.id,
        consumed_at=datetime.now(UTC) - EXECUTION_LEASE - timedelta(seconds=1),
    )
    assert conclude_unresolved_confirmation(
        db_session, model, row.id, "failed", token_digest=digest
    )
    assert _status(db_session, model, row.id) == "failed"
    with pytest.raises(ValueError):
        conclude_unresolved_confirmation(
            db_session,
            model,
            row.id,
            "succeeded",
            token_digest=digest,  # type: ignore[arg-type]
        )


# --- kernel: opt-in recovery of a stale in-flight row by a new preview ----------------------


def _in_flight(db: Session, status: str, *, aged: bool, inside_lease: bool = False) -> Any:
    row, digest = _delegate_row(db)
    model = GoogleWorkspaceDelegateConfirmation
    assert consume_confirmation(db, model, confirmation_id=row.id, token_digest=digest)
    now = datetime.now(UTC)
    values: dict[str, Any] = {"status": status}
    if aged:
        values["expires_at"] = now - timedelta(minutes=1)
        values["consumed_at"] = (
            now - timedelta(minutes=6)
            if inside_lease
            else now - EXECUTION_LEASE - timedelta(minutes=1)
        )
    _age(db, model, row.id, **values)
    db.refresh(row)
    return row


def _reissue_values() -> dict[str, Any]:
    grant = issue_confirmation()
    return {
        "token_digest": grant.token_digest,
        "status": "pending",
        "expires_at": grant.expires_at,
        "consumed_at": None,
    }


@pytest.mark.parametrize("status", ["executing", "unknown"])
def test_strict_reissue_never_touches_an_in_flight_row(db_session: Session, status: str) -> None:
    row = _in_flight(db_session, status, aged=True)
    with pytest.raises(ConfirmationReissueConflict):
        reissue_confirmation(
            db_session, GoogleWorkspaceDelegateConfirmation, row, _reissue_values()
        )


@pytest.mark.parametrize(
    ("status", "aged", "inside_lease", "recoverable"),
    [
        ("unknown", False, False, False),
        ("executing", False, False, False),
        # Past the five-minute window but still inside the execution lease: may be live.
        ("executing", True, True, False),
        ("unknown", True, False, True),
        ("executing", True, False, True),
    ],
)
def test_opt_in_reissue_recovers_only_a_stale_in_flight_row(
    db_session: Session, status: str, aged: bool, inside_lease: bool, recoverable: bool
) -> None:
    model = GoogleWorkspaceDelegateConfirmation
    row = _in_flight(db_session, status, aged=aged, inside_lease=inside_lease)
    # The family gate and the helper agree.
    assert (
        confirmation_blocks_preview_without_resolver(row.status, row.expires_at, row.consumed_at)
        is not recoverable
    )
    values = _reissue_values()
    if recoverable:
        reissue_confirmation(db_session, model, row, values, recover_stale_in_flight=True)
        db_session.commit()
        assert _status(db_session, model, row.id) == "pending"
    else:
        with pytest.raises(ConfirmationReissueConflict):
            reissue_confirmation(db_session, model, row, values, recover_stale_in_flight=True)
        db_session.rollback()
        assert _status(db_session, model, row.id) == status


def test_opt_in_reissue_keeps_the_status_and_digest_compare_and_set(db_session: Session) -> None:
    model = GoogleWorkspaceDelegateConfirmation
    row = _in_flight(db_session, "unknown", aged=True)
    # A resolver concluded the row after this preview read it.
    _age(db_session, model, row.id, status="reconciled")
    set_committed_value(row, "status", "unknown")
    with pytest.raises(ConfirmationReissueConflict):
        reissue_confirmation(
            db_session, model, row, _reissue_values(), recover_stale_in_flight=True
        )
    db_session.rollback()
    assert _status(db_session, model, row.id) == "reconciled"


# --- kernel: claim-lock order tracks every key held -----------------------------------------


def test_lock_order_allows_reacquiring_any_held_key(db_session: Session) -> None:
    organization_id = uuid4()
    acquire_mutation_claim_lock(db_session, organization_id, "user:u-1")
    acquire_mutation_claim_lock(db_session, organization_id, "address:a@example.com")
    acquire_mutation_claim_lock(db_session, organization_id, "orgunit:id:ou-1")
    # Re-entrant: an already-held lower key (not only the highest) may be taken again.
    acquire_mutation_claim_lock(db_session, organization_id, "user:u-1")
    acquire_mutation_claim_lock(db_session, organization_id, "address:a@example.com")
    # A *new* key that sorts below the highest held key is still refused.
    with pytest.raises(MutationClaimLockOrderError):
        acquire_mutation_claim_lock(db_session, organization_id, "user:u-0")
    with pytest.raises(MutationClaimLockOrderError):
        acquire_mutation_claim_lock(db_session, organization_id, "address:b@example.com")
    db_session.rollback()
    # A new transaction starts from an empty set.
    acquire_mutation_claim_lock(db_session, organization_id, "user:u-0")
    db_session.rollback()


# --- families: a resolver concludes the row between consumption and the post-write ---------


def _race_after_consume(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType, concluded: str = "reconciled"
) -> list[Any]:
    real = module.consume_confirmation  # type: ignore[attr-defined]
    raced: list[Any] = []

    def racing(db: Session, model: Any, *, confirmation_id: Any, **kwargs: Any) -> bool:
        consumed = real(db, model, confirmation_id=confirmation_id, **kwargs)
        if consumed:
            db.execute(update(model).where(model.id == confirmation_id).values(status=concluded))
            db.commit()
            raced.append((model, confirmation_id))
        return consumed

    monkeypatch.setattr(module, "consume_confirmation", racing)
    return raced


OU_MODULES = {
    "orgunit_create": google_workspace_orgunit_creation,
    "orgunit_description": google_workspace_orgunit_description,
    "user_orgunit_move": google_workspace_user_orgunit,
}


@pytest.mark.parametrize("flow", sorted(HARNESSES))
def test_ou_write_families_do_not_overwrite_a_concluded_row(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, flow: str
) -> None:
    harness = HARNESSES[flow](db_session)
    preview = harness.preview(SESSION)
    raced = _race_after_consume(monkeypatch, OU_MODULES[flow])

    harness.execute(preview.confirmation_token, SESSION)

    assert raced and harness.writes() == 1
    model, row_id = raced[0]
    assert _status(db_session, model, row_id) == "reconciled"


def _user_creation(db: Session, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    service, _, _, _, _, connector, actor = creation_tests.creation_service(
        db, write_response=creation_tests.insert_response()
    )
    grant = creation_tests.preview(service, connector, actor)
    raced = _race_after_consume(monkeypatch, google_workspace_user_creation)
    service.execute_creation(
        actor=actor,
        organization_id=connector.organization_id,
        confirmation_token=grant.confirmation_token,
        initial_password=creation_tests.PASSWORD_MARKER,
    )
    row = db.scalar(select(GoogleWorkspaceUserCreationConfirmation))
    assert row is not None and row.created_google_user_id is None
    return raced


def _user_undelete(db: Session, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    setup = undelete_tests.setup_service(db, [""])
    preview = undelete_tests.authorize(setup)
    raced = _race_after_consume(monkeypatch, google_workspace_user_undelete)
    undelete_tests.execute(setup, preview)
    return raced


def _user_delete(db: Session, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    setup = delete_tests.setup_service(db, [""])
    preview = delete_tests.authorize(setup)
    raced = _race_after_consume(monkeypatch, google_workspace_user_delete)
    delete_tests.execute(setup, preview)
    return raced


def _group_alias(db: Session, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    t = group_alias_tests
    setup = t.setup_service(
        db,
        [
            *t.add_preview_script(),
            *t.resolution(),
            t.alias_list(),
            t.not_found(),
            {"users": []},
            {"id": t.GROUP_ID, "primaryEmail": t.GROUP_EMAIL, "alias": "sales@example.test"},
            t.alias_list("sales@example.test"),
        ],
    )
    preview = t.preview_add(setup)
    raced = _race_after_consume(monkeypatch, google_workspace_group_alias)
    t.execute(setup, preview)
    return raced


def _group_member_role(db: Session, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    t = role_tests
    write = t.FakeDirectoryClient(t.member_response(role="MANAGER"))
    setup = t.setup_service(
        db, [*t.resolution(t.member_response()), *t.resolution(t.member_response()), write]
    )
    previewed = t.preview(setup, "MANAGER")
    raced = _race_after_consume(monkeypatch, google_workspace_group_member_role)
    t.execute(setup, previewed.confirmation_token, "MANAGER")
    return raced


def _license_assign(db: Session, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    t = license_tests
    setup = t.setup_service(db)
    values = t.intent("license_assign")
    result = t.preview(setup, values)
    setup.factory.write_response = {
        "productId": t.PRODUCT,
        "skuId": t.STARTER,
        "userId": t.TARGET_EMAIL,
    }
    raced = _race_after_consume(monkeypatch, google_workspace_license_changes)
    t.execute(setup, result, values)
    return raced


def _gmail_delegate(db: Session, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    t = gmail_tests
    created = t.FakeGmailClient(
        {"delegateEmail": "delegate@example.com", "verificationStatus": "accepted"}
    )
    service, _, _, organization_id, actor = t.delegation_service(
        db, [t.FakeGmailClient({"delegates": []}), t.FakeGmailClient({"delegates": []}), created]
    )
    preview = t.preview_create(service, actor, organization_id)
    raced = _race_after_consume(monkeypatch, google_workspace_gmail_delegation)
    service.execute_change(
        actor=actor,
        organization_id=organization_id,
        operation="create",
        confirmation_token=preview.confirmation_token,
    )
    return raced


def _user_status(db: Session, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    t = status_tests
    target = t.identity("person@example.com", "user-1")
    client = t.FakeDirectoryClient(t.google_response(target, True))
    service, _, connector, actor, _ = t.status_service(db, [client], target=target)
    preview = service.preview_change(
        actor=actor,
        organization_id=connector.organization_id,
        operation="suspend",
        user_email=target.primary_email,
    )
    raced = _race_after_consume(monkeypatch, google_workspace_user_status)
    service.execute_change(
        actor=actor,
        organization_id=connector.organization_id,
        operation="suspend",
        confirmation_token=preview.confirmation_token,
    )
    return raced


def _group_create(db: Session, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    t = group_change_tests
    setup = t.setup_service(db, [*t.ADDRESS_FREE, *t.ADDRESS_FREE, t.created_group()])
    preview = t.preview_create(setup)
    raced = _race_after_consume(monkeypatch, google_workspace_group_changes)
    t.execute_create(setup, preview)
    # The late success wrote nothing, not even the created group's ID.
    row = db.scalar(select(GoogleWorkspaceGroupChangeConfirmation))
    assert row is not None and row.group_google_id is None
    return raced


def _group_update(db: Session, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    t = group_change_tests
    setup = t.setup_service(
        db, [*t.read_existing(), *t.read_existing(), t.existing_group(name="Team renamed")]
    )
    preview = t.preview_update(setup)
    raced = _race_after_consume(monkeypatch, google_workspace_group_changes)
    t.execute_update(setup, preview)
    return raced


def _group_delete(db: Session, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    t = group_delete_tests
    setup = t.setup_service(db, [*t.evidence_script(), *t.evidence_script(), ""])
    approved = t.preview(setup)
    raced = _race_after_consume(monkeypatch, google_workspace_group_changes)
    t.execute(setup, approved)
    return raced


def _user_security_write(db: Session, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    t = security_write_tests
    setup = t.setup_service(db)
    preview = t.preview(setup)
    raced = _race_after_consume(monkeypatch, google_workspace_user_security_writes)
    # Google's answer is still reported; only the row keeps the resolver's conclusion.
    assert t.execute(setup, preview).outcome == "revoked"
    assert len(setup.factory.writes()) == 1
    return raced


FAMILIES: dict[str, tuple[Callable[[Session, pytest.MonkeyPatch], list[Any]], Any]] = {
    "user_creation": (_user_creation, GoogleWorkspaceUserCreationConfirmation),
    "user_undelete": (_user_undelete, GoogleWorkspaceUserUpdateConfirmation),
    "user_delete": (_user_delete, GoogleWorkspaceUserUpdateConfirmation),
    "group_alias": (_group_alias, GoogleWorkspaceGroupAliasConfirmation),
    "group_create": (_group_create, GoogleWorkspaceGroupChangeConfirmation),
    "group_update": (_group_update, GoogleWorkspaceGroupChangeConfirmation),
    "group_delete": (_group_delete, GoogleWorkspaceGroupChangeConfirmation),
    "group_member_role": (_group_member_role, GoogleWorkspaceGroupMembershipConfirmation),
    "license_change": (_license_assign, GoogleWorkspaceLicenseChangeConfirmation),
    "gmail_delegation": (_gmail_delegate, GoogleWorkspaceDelegateConfirmation),
    "user_status": (_user_status, GoogleWorkspaceUserStatusConfirmation),
    "user_security_write": (_user_security_write, GoogleWorkspaceUserSecurityConfirmation),
}


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_family_success_does_not_overwrite_a_concluded_row(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, family: str
) -> None:
    run, model = FAMILIES[family]
    raced = run(db_session, monkeypatch)
    assert len(raced) == 1
    raced_model, row_id = raced[0]
    assert raced_model is model
    assert _status(db_session, model, row_id) == "reconciled"


# --- structural guard -----------------------------------------------------------------------

# Modules owned by other in-flight work or that are not confirmation families.
EXCLUDED_MODULES = {
    "google_workspace_mutation_safety.py",  # the kernel itself
    "google_workspace_connection.py",  # connector/evidence status, not a confirmation family
}
# Columns that decide whether a confirmation can be consumed. Writing them on a loaded row (an
# unconditional ORM UPDATE) could reset a consumed row to ``pending``; previews must re-issue a
# row through ``reissue_confirmation`` (status and token-digest guarded) instead.
GUARDED_COLUMNS = {"status", "token_digest", "expires_at", "consumed_at"}
CONFIRMATION_OUTCOMES = {"succeeded", "failed", "unknown", "reconciled", "executing", "pending"}


def _where_mentions_status(node: ast.AST) -> bool:
    """Whether an ``update(...)...where(...)`` chain constrains a ``status`` column."""

    for inner in ast.walk(node):
        if (
            isinstance(inner, ast.Call)
            and isinstance(inner.func, ast.Attribute)
            and inner.func.attr == "where"
        ):
            for argument in ast.walk(inner):
                if isinstance(argument, ast.Attribute) and argument.attr == "status":
                    return True
    return False


# Kernel transition helpers: every call must name the attempt (``token_digest=``).
BOUND_TRANSITIONS = {
    "transition_confirmation_status",
    "reject_pending_confirmation",
    "finish_confirmation_execution",
    "conclude_unknown_confirmation",
    "conclude_unresolved_confirmation",
    "set_confirmation_status",
    "mark_confirmation_reconciled",
    "finalize_unresolved_confirmation",
}
# Transitions that *conclude* an outcome: a caller must look at the result, or it may report a
# conclusion that a concurrent resolver or a later attempt prevented.
CONCLUDING_TRANSITIONS = {
    "conclude_unknown_confirmation",
    "conclude_unresolved_confirmation",
    "mark_confirmation_reconciled",
    "finalize_unresolved_confirmation",
}


def _call_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _concludes(call: ast.Call) -> bool:
    name = _call_name(call)
    if name in CONCLUDING_TRANSITIONS:
        return True
    if name not in {"set_confirmation_status", "transition_confirmation_status"}:
        return False
    literals = [*call.args, *(keyword.value for keyword in call.keywords)]
    return any(
        isinstance(value, ast.Constant) and value.value == "reconciled" for value in literals
    )


def _guard_problems(source: str, name: str) -> list[str]:
    problems: list[str] = []
    tree = ast.parse(source, filename=name)
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        site = f"{name}:{function.name}"
        for node in ast.walk(function):
            # ``row.status = "..."`` (or token/expiry/consumption) on a loaded object.
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (
                        isinstance(target, ast.Attribute)
                        and target.attr in GUARDED_COLUMNS
                        # Reauthentication grants are a separate single-use record.
                        and not (isinstance(target.value, ast.Name) and target.value.id == "grant")
                    ):
                        problems.append(f"{site}:{node.lineno} assigns .{target.attr} directly")
            # A concluding transition whose result is thrown away.
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Call)
                and _concludes(node.value)
            ):
                problems.append(f"{site}:{node.lineno} ignores a concluding transition result")
            if not isinstance(node, ast.Call):
                continue
            # Any ``setattr(row, key, value)``: dynamic re-issue loops bypass the guard.
            if isinstance(node.func, ast.Name) and node.func.id == "setattr":
                problems.append(f"{site}:{node.lineno} setattr() on a row")
            # A kernel transition that is not bound to the attempt's token digest.
            if _call_name(node) in BOUND_TRANSITIONS and not any(
                keyword.arg == "token_digest" for keyword in node.keywords
            ):
                problems.append(f"{site}:{node.lineno} transition without token_digest=")
            if isinstance(node.func, ast.Attribute) and node.func.attr == "values":
                # ``.values(**mapping)`` can hide a status/token write from this guard.
                if any(keyword.arg is None for keyword in node.keywords):
                    problems.append(f"{site}:{node.lineno} .values(**...) hides its columns")
                # ``update(...).where(...).values(status=...)`` without a status condition.
                if any(
                    keyword.arg == "status" for keyword in node.keywords
                ) and not _where_mentions_status(node.func.value):
                    problems.append(
                        f"{site}:{node.lineno} .values(status=...) without a status where"
                    )
    return problems


def test_no_unconditional_confirmation_status_writes_in_services() -> None:
    problems: list[str] = []
    for path in sorted(SERVICES.glob("google_workspace_*.py")):
        if path.name in EXCLUDED_MODULES:
            continue
        problems.extend(_guard_problems(path.read_text(), path.name))
    assert problems == []


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("    row.status = 'pending'\n", "assigns .status directly"),
        ("    setattr(row, key, value)\n", "setattr() on a row"),
        (
            "    db.execute(update(M).where(M.id == i, M.status == 'x').values(**v))\n",
            ".values(**...) hides its columns",
        ),
        (
            "    mark_confirmation_reconciled(db, M, i, token_digest=d)\n",
            "ignores a concluding transition result",
        ),
        (
            "    set_confirmation_status(db, M, i, 'reconciled', token_digest=d)\n",
            "ignores a concluding transition result",
        ),
        (
            "    return finish_confirmation_execution(db, M, i, 'failed')\n",
            "transition without token_digest=",
        ),
    ],
)
def test_structural_guard_flags_each_pattern(source: str, expected: str) -> None:
    problems = _guard_problems("def f(db, M, i, d, row, key, value, v):\n" + source, "x.py")
    assert len(problems) == 1
    assert expected in problems[0]


def test_structural_guard_accepts_bound_checked_transitions() -> None:
    source = (
        "def f(db, M, i, d):\n"
        "    if not mark_confirmation_reconciled(db, M, i, token_digest=d):\n"
        "        raise ValueError\n"
        "    finish_confirmation_execution(db, M, i, 'failed', token_digest=d)\n"
    )
    assert _guard_problems(source, "x.py") == []


def test_structural_guard_flags_an_unconditional_update() -> None:
    sample = ast.parse(
        "def f(db, M, i):\n    db.execute(update(M).where(M.id == i).values(status='succeeded'))\n"
    )
    call = next(
        node
        for node in ast.walk(sample)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "values"
    )
    assert isinstance(call.func, ast.Attribute)
    assert not _where_mentions_status(call.func.value)
    guarded = ast.parse(
        "def f(db, M, i):\n"
        "    db.execute(update(M).where(M.id == i, M.status == 'executing')"
        ".values(status='succeeded'))\n"
    )
    call = next(
        node
        for node in ast.walk(guarded)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "values"
    )
    assert isinstance(call.func, ast.Attribute)
    assert _where_mentions_status(call.func.value)
    assert CONFIRMATION_OUTCOMES >= {"succeeded", "failed", "unknown", "reconciled"}
