"""A preview may never re-issue a confirmation row that was consumed after it read the row.

Every family keeps one confirmation row per target and a new preview re-issues it (new token
digest, ``pending``). If an execute consumed the row and wrote to Google between the preview's
read and its re-issue, an unconditional overwrite would put the written row back to ``pending``
with a fresh token, and a second execute could send a second Google write. Each case below
injects exactly that concurrent consume + write into the re-issue window and proves the preview
is refused, the row keeps its post-write state and nothing can consume it again. Google clients
are fakes; nothing contacts Google.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.models import (
    GoogleWorkspaceDelegateConfirmation,
    GoogleWorkspaceGroupAliasConfirmation,
    GoogleWorkspaceGroupChangeConfirmation,
    GoogleWorkspaceGroupMembershipConfirmation,
    GoogleWorkspaceLicenseChangeConfirmation,
    GoogleWorkspaceOrgUnitCreationConfirmation,
    GoogleWorkspaceOrgUnitDeleteConfirmation,
    GoogleWorkspaceOrgUnitDescriptionConfirmation,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserOrgUnitConfirmation,
    GoogleWorkspaceUserSecurityConfirmation,
    GoogleWorkspaceUserStatusConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
)
from app.services import (
    google_workspace_gmail_delegation,
    google_workspace_group_alias,
    google_workspace_group_changes,
    google_workspace_group_member_role,
    google_workspace_groups,
    google_workspace_license_changes,
    google_workspace_mutation_safety,
    google_workspace_orgunit_creation,
    google_workspace_orgunit_delete,
    google_workspace_orgunit_description,
    google_workspace_user_alias,
    google_workspace_user_creation,
    google_workspace_user_delete,
    google_workspace_user_orgunit,
    google_workspace_user_password,
    google_workspace_user_security_writes,
    google_workspace_user_status,
    google_workspace_user_undelete,
    google_workspace_user_update,
)
from app.services.google_workspace_mutation_safety import (
    ConfirmationReissueConflict,
    reissue_confirmation,
)
from tests import test_google_workspace_gmail_delegation as gmail_tests
from tests import test_google_workspace_group_alias as group_alias_tests
from tests import test_google_workspace_group_changes as group_change_tests
from tests import test_google_workspace_group_delete as group_delete_tests
from tests import test_google_workspace_group_member_role as role_tests
from tests import test_google_workspace_groups as groups_tests
from tests import test_google_workspace_license_changes as license_tests
from tests import test_google_workspace_orgunit_delete as ou_delete_tests
from tests import test_google_workspace_user_alias as user_alias_tests
from tests import test_google_workspace_user_creation as creation_tests
from tests import test_google_workspace_user_delete as delete_tests
from tests import test_google_workspace_user_password as password_tests
from tests import test_google_workspace_user_security_writes as security_write_tests
from tests import test_google_workspace_user_status as status_tests
from tests import test_google_workspace_user_undelete as undelete_tests
from tests import test_google_workspace_user_update as update_tests
from tests.orgunit_write_fakes import SESSION
from tests.test_google_workspace_orgunit_write_hardening import HARNESSES


@dataclass
class Case:
    module: ModuleType
    model: Any
    preview: Callable[[], Any]
    execute: Callable[[Any], Any] | None = None


def _ou_case(flow: str, module: ModuleType, model: Any) -> Callable[[Session], Case]:
    def build(db: Session) -> Case:
        harness = HARNESSES[flow](db)
        return Case(
            module,
            model,
            lambda: harness.preview(SESSION),
            lambda preview: harness.execute(preview.confirmation_token, SESSION),
        )

    return build


def _user_creation(db: Session) -> Case:
    service, _, _, _, _, connector, actor = creation_tests.creation_service(
        db, write_response=creation_tests.insert_response()
    )
    return Case(
        google_workspace_user_creation,
        GoogleWorkspaceUserCreationConfirmation,
        lambda: creation_tests.preview(service, connector, actor),
        lambda preview: service.execute_creation(
            actor=actor,
            organization_id=connector.organization_id,
            confirmation_token=preview.confirmation_token,
            initial_password=creation_tests.PASSWORD_MARKER,
        ),
    )


def _user_status(db: Session) -> Case:
    t = status_tests
    target = t.identity("person@example.com", "user-1")
    client = t.FakeDirectoryClient(t.google_response(target, True))
    service, _, connector, actor, _ = t.status_service(db, [client], target=target)

    def preview() -> Any:
        return service.preview_change(
            actor=actor,
            organization_id=connector.organization_id,
            operation="suspend",
            user_email=target.primary_email,
        )

    return Case(
        google_workspace_user_status,
        GoogleWorkspaceUserStatusConfirmation,
        preview,
        lambda result: service.execute_change(
            actor=actor,
            organization_id=connector.organization_id,
            operation="suspend",
            confirmation_token=result.confirmation_token,
        ),
    )


def _gmail(db: Session) -> Case:
    t = gmail_tests
    service, _, _, organization_id, actor = t.delegation_service(
        db,
        [
            t.FakeGmailClient({"delegates": []}),
            t.FakeGmailClient({"delegates": []}),
            t.FakeGmailClient({"delegateEmail": "delegate@example.com"}),
        ],
    )
    return Case(
        google_workspace_gmail_delegation,
        GoogleWorkspaceDelegateConfirmation,
        lambda: t.preview_create(service, actor, organization_id),
        lambda result: service.execute_change(
            actor=actor,
            organization_id=organization_id,
            operation="create",
            confirmation_token=result.confirmation_token,
        ),
    )


def _groups(db: Session) -> Case:
    t = groups_tests
    service, _, organization_id, actor = t.groups_service(
        db,
        [
            t.group_resolution_client(),
            t.FakeDirectoryClient({"members": []}),
            t.group_resolution_client(),
            t.FakeDirectoryClient({"members": []}),
        ],
    )

    def preview() -> Any:
        return service.preview_change(
            actor=actor,
            organization_id=organization_id,
            operation="add",
            session_binding=SESSION,
            group_email="team@primary.example",
            member_email="person@primary.example",
        )

    return Case(
        google_workspace_groups,
        GoogleWorkspaceGroupMembershipConfirmation,
        preview,
        lambda result: service.execute_change(
            actor=actor,
            organization_id=organization_id,
            operation="add",
            session_binding=SESSION,
            confirmation_token=result.confirmation_token,
        ),
    )


def _license(db: Session) -> Case:
    t = license_tests
    setup = t.setup_service(db)
    values = t.intent("license_assign")
    return Case(
        google_workspace_license_changes,
        GoogleWorkspaceLicenseChangeConfirmation,
        lambda: t.preview(setup, values),
        lambda result: t.execute(setup, result, values),
    )


def _group_alias(db: Session) -> Case:
    t = group_alias_tests
    setup = t.setup_service(db, [*t.add_preview_script(), *t.add_preview_script()])
    return Case(
        google_workspace_group_alias,
        GoogleWorkspaceGroupAliasConfirmation,
        lambda: t.preview_add(setup),
        lambda result: t.execute(setup, result),
    )


def _member_role(db: Session) -> Case:
    t = role_tests
    setup = t.setup_service(
        db, [*t.resolution(t.member_response()), *t.resolution(t.member_response())]
    )
    return Case(
        google_workspace_group_member_role,
        GoogleWorkspaceGroupMembershipConfirmation,
        lambda: t.preview(setup, "MANAGER"),
        lambda result: t.execute(setup, result.confirmation_token, "MANAGER"),
    )


def _user_delete(db: Session) -> Case:
    setup = delete_tests.setup_service(db, [""])
    return Case(
        google_workspace_user_delete,
        GoogleWorkspaceUserUpdateConfirmation,
        lambda: delete_tests.authorize(setup),
        lambda result: delete_tests.execute(setup, result),
    )


def _user_undelete(db: Session) -> Case:
    setup = undelete_tests.setup_service(db, [""])
    return Case(
        google_workspace_user_undelete,
        GoogleWorkspaceUserUpdateConfirmation,
        lambda: undelete_tests.authorize(setup),
        lambda result: undelete_tests.execute(setup, result),
    )


def _ou_delete(db: Session) -> Case:
    setup = ou_delete_tests.setup_service(db)
    return Case(
        google_workspace_orgunit_delete,
        GoogleWorkspaceOrgUnitDeleteConfirmation,
        lambda: ou_delete_tests.preview(setup),
        lambda result: ou_delete_tests.execute(setup, result),
    )


def _user_alias(db: Session) -> Case:
    t = user_alias_tests
    setup = t.setup_service(db, [t.alias_list(), {"users": []}, t.alias_list(), {"users": []}])
    return Case(
        google_workspace_user_alias,
        GoogleWorkspaceUserUpdateConfirmation,
        lambda: setup.service.preview_add(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            alias="casey.alias@example.test",
        ),
    )


def _user_update(db: Session) -> Case:
    t = update_tests
    setup = t.setup_service(db, [t.raw_user(), t.raw_user()])
    return Case(
        google_workspace_user_update,
        GoogleWorkspaceUserUpdateConfirmation,
        lambda: setup.service.preview_profile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            changes={"department": "Security"},
        ),
    )


def _user_password(db: Session) -> Case:
    setup = password_tests.setup_service(db, [])
    return Case(
        google_workspace_user_password,
        GoogleWorkspaceUserUpdateConfirmation,
        lambda: password_tests.authorize(setup),
    )


def _group_create(db: Session) -> Case:
    t = group_change_tests
    setup = t.setup_service(db, [*t.ADDRESS_FREE * 3, t.created_group()])
    return Case(
        google_workspace_group_changes,
        GoogleWorkspaceGroupChangeConfirmation,
        lambda: t.preview_create(setup),
        lambda preview: t.execute_create(setup, preview),
    )


def _group_update(db: Session) -> Case:
    t = group_change_tests
    setup = t.setup_service(db, [*t.read_existing() * 3, t.existing_group(name="Team renamed")])
    return Case(
        google_workspace_group_changes,
        GoogleWorkspaceGroupChangeConfirmation,
        lambda: t.preview_update(setup),
        lambda preview: t.execute_update(setup, preview),
    )


def _group_delete(db: Session) -> Case:
    t = group_delete_tests
    setup = t.setup_service(db, [*t.evidence_script() * 3, ""])
    # The delete service inherits the re-issue from the group-change base module.
    return Case(
        google_workspace_group_changes,
        GoogleWorkspaceGroupChangeConfirmation,
        lambda: t.preview(setup),
        lambda preview: t.execute(setup, preview),
    )


def _user_security_write(db: Session) -> Case:
    t = security_write_tests
    setup = t.setup_service(db)
    return Case(
        google_workspace_user_security_writes,
        GoogleWorkspaceUserSecurityConfirmation,
        lambda: t.preview(setup),
        lambda preview: t.execute(setup, preview),
    )


CASES: dict[str, Callable[[Session], Case]] = {
    "orgunit_create": _ou_case(
        "orgunit_create",
        google_workspace_orgunit_creation,
        GoogleWorkspaceOrgUnitCreationConfirmation,
    ),
    "orgunit_description": _ou_case(
        "orgunit_description",
        google_workspace_orgunit_description,
        GoogleWorkspaceOrgUnitDescriptionConfirmation,
    ),
    "user_orgunit_move": _ou_case(
        "user_orgunit_move", google_workspace_user_orgunit, GoogleWorkspaceUserOrgUnitConfirmation
    ),
    "orgunit_delete": _ou_delete,
    "user_creation": _user_creation,
    "user_status": _user_status,
    "gmail_delegation": _gmail,
    "group_membership": _groups,
    "group_member_role": _member_role,
    "group_alias": _group_alias,
    "group_create": _group_create,
    "group_update": _group_update,
    "group_delete": _group_delete,
    "license_change": _license,
    "user_delete": _user_delete,
    "user_undelete": _user_undelete,
    "user_alias": _user_alias,
    "user_profile_update": _user_update,
    "user_password": _user_password,
    "user_security_write": _user_security_write,
}


# Families whose own rules refuse a new preview while an unexpired pending row exists (the
# cross-workflow user claim, or the family's blocking rule). For them the re-issued row is one
# that is no longer consumable (here: rejected); everything else re-issues a pending row.
PENDING_BLOCKS_PREVIEW = {
    "group_alias",
    "user_alias",
    "user_delete",
    "user_orgunit_move",
    "user_password",
    "user_profile_update",
    "user_status",
    "user_undelete",
}


def _prepare_second_preview(db: Session, case: Case, family: str) -> None:
    if family not in PENDING_BLOCKS_PREVIEW:
        return
    db.execute(update(case.model).values(status="rejected"))
    db.commit()


def _inject_consume_and_write(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType, written_status: str
) -> list[Any]:
    """Between the preview's read and its re-issue, another request consumes and writes."""

    injected: list[Any] = []

    def racing(db: Session, model: Any, row: Any, values: Any, **kwargs: Any) -> None:
        seen_status, seen_digest = row.status, row.token_digest
        # Another request's committed consume + Google write (status and consumption change;
        # for this test the token digest stays the one the preview saw) ...
        db.execute(
            update(model)
            .where(model.id == row.id)
            .values(status=written_status)
            .execution_options(synchronize_session=False)
        )
        db.commit()
        # ... while the preview still holds the copy it read and validated.
        set_committed_value(row, "status", seen_status)
        set_committed_value(row, "token_digest", seen_digest)
        injected.append(row.id)
        reissue_confirmation(db, model, row, values, **kwargs)

    monkeypatch.setattr(module, "reissue_confirmation", racing)
    return injected


def _status(db: Session, model: Any, row_id: Any) -> str:
    db.expire_all()
    return db.scalar(select(model.status).where(model.id == row_id))


@pytest.mark.parametrize("written_status", ["executing", "succeeded", "unknown"])
@pytest.mark.parametrize("family", sorted(CASES))
def test_reissue_racing_a_consume_never_leaves_a_pending_row(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, family: str, written_status: str
) -> None:
    case = CASES[family](db_session)
    first = case.preview()
    _prepare_second_preview(db_session, case, family)
    injected = _inject_consume_and_write(monkeypatch, case.module, written_status)

    consumed: list[Any] = []
    real_consume = google_workspace_mutation_safety.consume_confirmation

    def recording_consume(*args: Any, **kwargs: Any) -> bool:
        result = real_consume(*args, **kwargs)
        consumed.append(result)
        return result

    monkeypatch.setattr(case.module, "consume_confirmation", recording_consume)

    with pytest.raises(GoogleWorkspaceError):
        case.preview()

    assert len(injected) == 1, "the preview must re-issue through the conditional helper"
    row_id = injected[0]
    assert _status(db_session, case.model, row_id) == written_status
    if case.execute is not None:
        # The original token can never be consumed again, so no second Google write is sent.
        with pytest.raises(GoogleWorkspaceError):
            case.execute(first)
        assert True not in consumed
        assert _status(db_session, case.model, row_id) == written_status


@pytest.mark.parametrize("family", sorted(CASES))
def test_reissue_of_a_row_refreshed_after_the_read_is_refused(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, family: str
) -> None:
    """A commit between read and re-issue expires the row: never re-validate silently."""

    case = CASES[family](db_session)
    case.preview()
    _prepare_second_preview(db_session, case, family)
    real = reissue_confirmation
    seen: list[str] = []

    def committing(db: Session, model: Any, row: Any, values: Any, **kwargs: Any) -> None:
        seen.append(row.status)
        db.commit()
        real(db, model, row, values, **kwargs)

    monkeypatch.setattr(case.module, "reissue_confirmation", committing)
    with pytest.raises(GoogleWorkspaceError):
        case.preview()
    assert len(seen) == 1
    row = db_session.scalar(select(case.model))
    assert row is not None
    assert _status(db_session, case.model, row.id) == seen[0]


@pytest.mark.parametrize("family", sorted(CASES))
def test_plain_reissue_still_works(db_session: Session, family: str) -> None:
    case = CASES[family](db_session)
    first = case.preview()
    _prepare_second_preview(db_session, case, family)
    second = case.preview()
    assert first.confirmation_token != second.confirmation_token
    row = db_session.scalar(select(case.model))
    assert row is not None
    assert _status(db_session, case.model, row.id) == "pending"


def test_reissue_refuses_in_flight_rows_without_touching_them(db_session: Session) -> None:
    case = _gmail(db_session)
    case.preview()
    model = GoogleWorkspaceDelegateConfirmation
    row = db_session.scalar(select(model))
    assert row is not None
    for status in ("executing", "unknown"):
        db_session.execute(update(model).where(model.id == row.id).values(status=status))
        db_session.commit()
        db_session.refresh(row)
        with pytest.raises(ConfirmationReissueConflict):
            reissue_confirmation(db_session, model, row, {"status": "pending"})
        db_session.rollback()
        assert _status(db_session, model, row.id) == status
