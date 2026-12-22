"""DIR-002.3 guarded deletion of one Google group (mocked Google only)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_credentials import (
    DIRECTORY_GROUP_READONLY_SCOPE,
    DIRECTORY_GROUP_WRITE_SCOPE,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.core.config import get_settings
from app.models import (
    AuditEvent,
    ConnectorConfig,
    GoogleWorkspaceGroupChangeConfirmation,
)
from app.services import google_workspace_group_delete as delete_module
from app.services.google_workspace_address_claims import (
    group_alias_claim_exists,
    group_creation_claim_exists,
)
from app.services.google_workspace_admin_roles import (
    WorkspaceAdminPrincipal,
    WorkspaceAdminRole,
    WorkspaceAdminRoleInventory,
    WorkspaceRoleAssignment,
    WorkspaceRolePrivilege,
    WorkspaceUserRoleAssignment,
    WorkspaceUserRoleAssignmentInventory,
)
from app.services.google_workspace_group_changes import GroupChangeAmbiguousError
from app.services.google_workspace_group_delete import (
    GoogleWorkspaceGroupDeleteService,
    delete_typed_confirmation,
)
from app.services.google_workspace_groups import GoogleWorkspaceGroupsService
from app.services.google_workspace_mutation_safety import BoundedReconciliationWindow
from tests.conftest import DEMO_PASSWORD
from tests.group_alias_claims import group_alias_claim
from tests.test_customer_data_scoping import add_membership, add_user, login_headers
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_group_alias import (
    CUSTOMER,
    SESSION,
    FakeClient,
    FakeFactory,
    FakeLookup,
    FakeResource,
    http_error,
    identity,
    not_found,
)
from tests.test_google_workspace_group_changes import FakeDomains

GROUP_ID = "group-delete-1"
GROUP_EMAIL = "retired-team@example.test"
GROUP_NAME = "Retired team"
TIMEOUT = GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, retryable=True)


class DeleteFakeClient(FakeClient):
    def members(self) -> FakeResource:
        return FakeResource(self, "members")


class DeleteFakeFactory(FakeFactory):
    def for_directory_groups(self, **kwargs: Any) -> DeleteFakeClient:
        scopes = tuple(kwargs["scopes"])
        self.constructed.append(("groups", scopes))
        return DeleteFakeClient(self, scopes)


class FakeRoles:
    """DIR-004.6 role inventory double: assignments by immutable principal ID."""

    def __init__(self) -> None:
        self.assigned_to: list[str] = []
        self.error: GoogleWorkspaceError | None = None
        self.calls = 0
        # Delegated subject's own roles for the reconciliation authority check:
        # "super", "groups" (customer-scoped GROUPS_RETRIEVE), "ou_super" or "none".
        self.observer = "super"
        self.observer_calls: list[str] = []

    def list_user_assignments(self, **kwargs: Any) -> WorkspaceUserRoleAssignmentInventory:
        self.observer_calls.append(kwargs["user_id"])
        user = identity("admin@example.com", kwargs["user_id"])
        if self.observer == "none":
            return WorkspaceUserRoleAssignmentInventory(user=user, assignments=())
        super_admin = self.observer in {"super", "ou_super"}
        role = WorkspaceAdminRole(
            "1",
            "Super Admin" if super_admin else "Groups reader",
            None,
            True,
            super_admin,
            () if super_admin else (WorkspaceRolePrivilege("svc", "GROUPS_RETRIEVE"),),
        )
        assignment = WorkspaceRoleAssignment(
            assignment_id="9",
            role_id="1",
            assigned_to=kwargs["user_id"],
            assignee_type="USER",
            scope_type="ORG_UNIT" if self.observer == "ou_super" else "CUSTOMER",
            org_unit_id="ou-1" if self.observer == "ou_super" else None,
            condition=None,
        )
        principal = WorkspaceAdminPrincipal(
            outcome="verified", identity_type="USER", principal_id=kwargs["user_id"]
        )
        return WorkspaceUserRoleAssignmentInventory(
            user=user,
            assignments=(WorkspaceUserRoleAssignment(assignment, role, "DIRECT", principal),),
        )

    def list_inventory_for_verified_customer(self, **kwargs: Any) -> WorkspaceAdminRoleInventory:
        self.calls += 1
        assert kwargs["customer_id"] == CUSTOMER
        if self.error is not None:
            raise self.error
        role = WorkspaceAdminRole("100", "Help desk admin", None, False, False, ())
        assignments = tuple(
            WorkspaceRoleAssignment(
                assignment_id=str(200 + index),
                role_id="100",
                assigned_to=principal,
                assignee_type="GROUP",
                scope_type="CUSTOMER",
                org_unit_id=None,
                condition=None,
            )
            for index, principal in enumerate(self.assigned_to)
        )
        return WorkspaceAdminRoleInventory(roles=(role,), assignments=assignments)


def group_value(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "id": GROUP_ID,
        "email": GROUP_EMAIL,
        "name": GROUP_NAME,
        "description": "Synthetic group for deletion tests.",
        "aliases": ["old-team@example.test"],
        "nonEditableAliases": ["retired-team@example.test.test-google-a.com"],
        "directMembersCount": "3",
        "etag": '"etag-1"',
    }
    value.update(overrides)
    return value


MEMBERS = {
    "members": [
        {"id": "u-1", "email": "owner@example.test", "role": "OWNER", "type": "USER"},
        {"id": "u-2", "email": "member@example.test", "role": "MEMBER", "type": "USER"},
        {"id": "g-9", "email": "nested@example.test", "role": "MEMBER", "type": "GROUP"},
    ]
}
PARENTS = {"groups": [{"id": "parent-1", "email": "all-staff@example.test", "name": "All staff"}]}


def evidence_script(
    *, group: dict[str, Any] | None = None, members: Any = None, parents: Any = None
) -> list[Any]:
    value = group or group_value()
    return [
        value,
        {"groups": [value]},
        MEMBERS if members is None else members,
        PARENTS if parents is None else parents,
    ]


def quick_window() -> BoundedReconciliationWindow:
    return BoundedReconciliationWindow(poll_delays=(0.0, 0.0), sleeper=lambda _: None)


@dataclass
class Setup:
    service: GoogleWorkspaceGroupDeleteService
    factory: DeleteFakeFactory
    roles: FakeRoles
    connector: ConnectorConfig
    actor: Any
    organization_id: UUID


def build_service(db: Session, factory: DeleteFakeFactory, roles: FakeRoles) -> Any:
    lookup = FakeLookup()
    groups = GoogleWorkspaceGroupsService(db, factory, lookup)  # type: ignore[arg-type]
    return GoogleWorkspaceGroupDeleteService(
        db,
        factory,  # type: ignore[arg-type]
        groups,
        lookup,  # type: ignore[arg-type]
        FakeDomains(),  # type: ignore[arg-type]
        get_settings(),
        roles,
        reconciliation_window=quick_window,
    )


def setup_service(db: Session, responses: list[Any] | None = None) -> Setup:
    connector, actor = create_connector(db)
    connector.google_customer_id = CUSTOMER
    connector.identity_verification_status = "verified"
    db.commit()
    factory = DeleteFakeFactory(responses)
    roles = FakeRoles()
    return Setup(
        build_service(db, factory, roles),
        factory,
        roles,
        connector,
        actor,
        connector.organization_id,
    )


def reauthenticate(setup: Setup, group_id: str = GROUP_ID, session: str = SESSION) -> str:
    return setup.service.reauthenticate_delete(
        actor=setup.actor,
        organization_id=setup.organization_id,
        group_google_id=group_id,
        password=DEMO_PASSWORD,
        session_binding=session,
    ).reauthentication_token


def preview(setup: Setup, session: str = SESSION, token: str | None = None) -> Any:
    return setup.service.preview_delete(
        actor=setup.actor,
        organization_id=setup.organization_id,
        group_google_id=GROUP_ID,
        reauthentication_token=token if token is not None else reauthenticate(setup),
        session_binding=session,
    )


def execute(
    setup: Setup, approved: Any, *, typed: str | None = None, session: str = SESSION
) -> Any:
    return setup.service.execute_delete(
        actor=setup.actor,
        organization_id=setup.organization_id,
        group_google_id=GROUP_ID,
        confirmation_token=approved.confirmation_token,
        typed_confirmation=typed if typed is not None else approved.typed_confirmation,
        session_binding=session,
    )


def writes(factory: FakeFactory) -> list[dict[str, Any]]:
    return [
        call
        for call in factory.calls
        if call["method"] in {"groups.delete", "groups.insert", "groups.patch"}
    ]


def row(db: Session) -> GoogleWorkspaceGroupChangeConfirmation:
    return db.scalars(select(GoogleWorkspaceGroupChangeConfirmation)).one()


def age_row(db: Session, minutes: int) -> None:
    confirmation = row(db)
    confirmation.consumed_at = datetime.now(UTC) - timedelta(minutes=minutes)
    db.commit()


# Evidence ------------------------------------------------------------------------------------


def test_check_reports_members_owners_aliases_roles_and_parents_read_only(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, evidence_script())
    result = setup.service.check_delete(
        actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
    )
    evidence = result.evidence
    assert evidence.deletable is True
    assert evidence.direct_member_count == 3
    assert evidence.owner_count == 1
    assert evidence.manager_count == 0
    assert evidence.nested_group_count == 1
    assert evidence.aliases == ["old-team@example.test"]
    assert evidence.non_editable_aliases == ["retired-team@example.test.test-google-a.com"]
    assert evidence.admin_role_assignment_count == 0
    assert evidence.parent_group_count == 1
    assert evidence.parent_groups[0].email == "all-staff@example.test"
    assert result.typed_confirmation == f"DELETE GROUP {GROUP_EMAIL}"
    assert any("restore" in item for item in result.known_limitations)
    assert writes(setup.factory) == []
    assert {scopes for _, scopes in setup.factory.constructed} == {
        (DIRECTORY_GROUP_READONLY_SCOPE,)
    }
    members_call = next(c for c in setup.factory.calls if c["method"] == "members.list")
    assert members_call["kwargs"]["groupKey"] == GROUP_ID
    assert members_call["kwargs"]["includeDerivedMembership"] is False
    parents_call = setup.factory.calls[-1]
    assert parents_call["method"] == "groups.list"
    assert parents_call["kwargs"]["userKey"] == GROUP_EMAIL
    assert db_session.scalars(select(GoogleWorkspaceGroupChangeConfirmation)).all() == []


def test_group_holding_a_role_assignment_is_refused_and_preview_issues_nothing(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [*evidence_script(), *evidence_script()])
    setup.roles.assigned_to = [GROUP_ID]
    check = setup.service.check_delete(
        actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
    )
    assert check.evidence.deletable is False
    assert check.evidence.admin_role_assignment_count == 1
    assert check.evidence.admin_role_names == ["Help desk admin"]
    assert [r.code for r in check.evidence.refusals] == ["admin_role_assignments"]
    token = reauthenticate(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview(setup, token=token)
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_DELETE_REFUSED
    assert db_session.scalars(select(GoogleWorkspaceGroupChangeConfirmation)).all() == []
    assert writes(setup.factory) == []


def test_unverifiable_role_assignments_refuse_the_deletion(db_session: Session) -> None:
    setup = setup_service(db_session, [*evidence_script(), *evidence_script()])
    setup.roles.error = GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
    check = setup.service.check_delete(
        actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
    )
    assert check.evidence.admin_role_assignment_count is None
    assert [r.code for r in check.evidence.refusals] == ["admin_role_assignments_unverifiable"]
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview(setup)
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_DELETE_EVIDENCE_UNAVAILABLE


def test_tenant_context_failure_in_role_read_is_not_downgraded(db_session: Session) -> None:
    setup = setup_service(db_session, evidence_script())
    setup.roles.error = GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.check_delete(
            actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH


def test_member_page_budget_exceeded_is_a_permanent_refusal(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(delete_module, "MEMBER_PAGE_BUDGET", 2)
    page = {"members": [{"id": "u-1", "role": "MEMBER", "type": "USER"}], "nextPageToken": "p2"}
    page2 = {"members": [{"id": "u-2", "role": "MEMBER", "type": "USER"}], "nextPageToken": "p3"}
    value = group_value()
    setup = setup_service(db_session, [value, {"groups": [value]}, page, page2, PARENTS])
    evidence = setup.service.check_delete(
        actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
    ).evidence
    assert evidence.direct_member_count is None
    assert [r.code for r in evidence.refusals] == ["group_too_large_to_verify"]
    assert "cannot verify it exactly" in evidence.refusals[0].detail
    assert evidence.only_unverifiable is False


def test_too_large_group_preview_is_refused_not_retryable(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(delete_module, "PARENT_PAGE_BUDGET", 1)
    value = group_value()
    parents = {**PARENTS, "nextPageToken": "next"}
    setup = setup_service(db_session, [value, {"groups": [value]}, MEMBERS, parents])
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview(setup)
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_DELETE_REFUSED
    assert db_session.scalars(select(GoogleWorkspaceGroupChangeConfirmation)).all() == []


def test_parent_group_holding_an_admin_role_refuses(db_session: Session) -> None:
    setup = setup_service(db_session, evidence_script())
    setup.roles.assigned_to = ["parent-1"]
    evidence = setup.service.check_delete(
        actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
    ).evidence
    assert evidence.admin_role_assignment_count == 0
    assert [r.code for r in evidence.refusals] == ["parent_group_holds_admin_role"]
    assert evidence.deletable is False


def test_repeated_member_page_token_or_duplicate_member_is_unverifiable(
    db_session: Session,
) -> None:
    page = {"members": [{"id": "u-1", "role": "MEMBER", "type": "USER"}], "nextPageToken": "p"}
    value = group_value()
    setup = setup_service(db_session, [value, {"groups": [value]}, page, page, PARENTS])
    evidence = setup.service.check_delete(
        actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
    ).evidence
    assert [r.code for r in evidence.refusals] == ["members_unverifiable"]


def test_parent_group_failure_is_unverifiable_but_parents_alone_do_not_block(
    db_session: Session,
) -> None:
    value = group_value()
    setup = setup_service(db_session, [value, {"groups": [value]}, MEMBERS, http_error(500)])
    evidence = setup.service.check_delete(
        actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
    ).evidence
    assert evidence.parent_group_count is None
    assert [r.code for r in evidence.refusals] == ["parent_groups_unverifiable"]


def test_dynamic_or_special_group_is_refused(db_session: Session) -> None:
    special = group_value(dynamicGroupMetadata={"queries": [{"query": "synthetic"}]})
    setup = setup_service(db_session, evidence_script(group=special))
    evidence = setup.service.check_delete(
        actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
    ).evidence
    assert [r.code for r in evidence.refusals] == ["special_group"]


@pytest.mark.parametrize("status", ["executing", "unknown"])
def test_unresolved_alias_change_on_the_group_is_refused(db_session: Session, status: str) -> None:
    setup = setup_service(db_session, evidence_script())
    claim = group_alias_claim(
        organization_id=setup.organization_id,
        customer_id=setup.connector.organization.customer_id,
        connector=setup.connector,
        actor_id=setup.actor.id,
        address="old-team@example.test",
        status=status,
    )
    claim.group_google_id = GROUP_ID
    db_session.add(claim)
    db_session.commit()
    evidence = setup.service.check_delete(
        actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
    ).evidence
    assert [r.code for r in evidence.refusals] == ["group_change_in_progress"]


def test_group_outside_the_verified_customer_is_rejected(db_session: Session) -> None:
    value = group_value()
    setup = setup_service(db_session, [value, {"groups": []}])
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.check_delete(
            actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH


# Preview and execution ----------------------------------------------------------------------


def test_delete_sends_exactly_one_groups_delete_by_immutable_id(db_session: Session) -> None:
    setup = setup_service(db_session, [*evidence_script(), *evidence_script(), ""])
    approved = preview(setup)
    assert approved.typed_confirmation == f"DELETE GROUP {GROUP_EMAIL}"
    assert "cannot restore" in approved.effect
    stored = row(db_session)
    assert stored.operation == "group_delete"
    assert stored.target_key == f"group:{GROUP_ID}"
    assert stored.reauthentication_grant_id is not None
    assert stored.status == "pending"
    assert approved.confirmation_token not in json.dumps(
        {c.name: str(getattr(stored, c.name)) for c in stored.__table__.columns}
    )

    result = execute(setup, approved)
    assert result.outcome == "deleted"
    [write] = writes(setup.factory)
    assert write["method"] == "groups.delete"
    assert write["kwargs"] == {"groupKey": GROUP_ID}
    assert write["execute_kwargs"] == {"num_retries": 0}
    assert write["scopes"] == (DIRECTORY_GROUP_WRITE_SCOPE,)
    db_session.expire_all()
    assert row(db_session).status == "succeeded"
    # The deleted group's address is free again once success is observed.
    assert not group_creation_claim_exists(
        db_session, organization_id=setup.organization_id, address=GROUP_EMAIL
    )


def test_typed_confirmation_mismatch_sends_nothing_and_keeps_the_approval(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, evidence_script())
    approved = preview(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, approved, typed="DELETE GROUP other@example.test")
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_CHANGE_TYPED_CONFIRMATION_INVALID
    assert writes(setup.factory) == []
    db_session.expire_all()
    assert row(db_session).status == "pending"


def test_preview_requires_a_grant_bound_to_this_group(db_session: Session) -> None:
    setup = setup_service(db_session, [*evidence_script(), *evidence_script()])
    other = reauthenticate(setup, group_id="group-other")
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview(setup, token=other)
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_REQUIRED
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview(setup, token=reauthenticate(setup, session="session-other"))
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_REQUIRED
    assert db_session.scalars(select(GoogleWorkspaceGroupChangeConfirmation)).all() == []


def test_wrong_password_issues_no_grant(db_session: Session) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.reauthenticate_delete(
            actor=setup.actor,
            organization_id=setup.organization_id,
            group_google_id=GROUP_ID,
            password="not-the-password",
            session_binding=SESSION,
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_FAILED
    assert setup.factory.calls == []


def test_member_change_after_preview_rejects_the_approval(db_session: Session) -> None:
    changed = {"members": [*MEMBERS["members"], {"id": "u-3", "role": "MEMBER", "type": "USER"}]}
    setup = setup_service(db_session, [*evidence_script(), *evidence_script(members=changed)])
    approved = preview(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, approved)
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED
    assert writes(setup.factory) == []
    db_session.expire_all()
    assert row(db_session).status == "rejected"


def test_alias_change_after_preview_rejects_the_approval(db_session: Session) -> None:
    changed = group_value(aliases=["old-team@example.test", "new@example.test"])
    setup = setup_service(db_session, [*evidence_script(), *evidence_script(group=changed)])
    approved = preview(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, approved)
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED
    assert writes(setup.factory) == []


def test_role_assignment_added_after_preview_refuses_under_the_lock(db_session: Session) -> None:
    setup = setup_service(db_session, [*evidence_script(), *evidence_script()])
    approved = preview(setup)
    setup.roles.assigned_to = [GROUP_ID]
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, approved)
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_DELETE_REFUSED
    assert writes(setup.factory) == []
    db_session.expire_all()
    assert row(db_session).status == "rejected"


def test_transient_evidence_failure_at_execute_keeps_the_approval_pending(
    db_session: Session,
) -> None:
    value = group_value()
    setup = setup_service(
        db_session,
        [*evidence_script(), value, {"groups": [value]}, http_error(503), PARENTS],
    )
    approved = preview(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, approved)
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_DELETE_EVIDENCE_UNAVAILABLE
    assert writes(setup.factory) == []
    db_session.expire_all()
    assert row(db_session).status == "pending"


def test_group_gone_before_execute_rejects_without_write(db_session: Session) -> None:
    setup = setup_service(db_session, [*evidence_script(), not_found()])
    approved = preview(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, approved)
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND
    assert writes(setup.factory) == []
    db_session.expire_all()
    assert row(db_session).status == "rejected"


def test_session_or_connector_revision_change_rejects_before_google(db_session: Session) -> None:
    setup = setup_service(db_session, evidence_script())
    approved = preview(setup)
    calls = len(setup.factory.calls)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, approved, session="session-binding-b")
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED
    assert len(setup.factory.calls) == calls
    db_session.expire_all()
    assert row(db_session).status == "rejected"


def test_confirmation_is_single_use(db_session: Session) -> None:
    setup = setup_service(db_session, [*evidence_script(), *evidence_script(), ""])
    approved = preview(setup)
    execute(setup, approved)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, approved)
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_USED
    assert len(writes(setup.factory)) == 1


def test_google_404_on_delete_is_unknown_and_reconciled_read_only(db_session: Session) -> None:
    setup = setup_service(
        db_session, [*evidence_script(), *evidence_script(), not_found(), not_found()]
    )
    approved = preview(setup)
    with pytest.raises(GroupChangeAmbiguousError) as caught:
        execute(setup, approved)
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND
    assert len(writes(setup.factory)) == 1
    db_session.expire_all()
    assert row(db_session).status == "unknown"
    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=approved.confirmation_token,
    )
    assert result.status == "observed_applied_unattributed"
    assert len(writes(setup.factory)) == 1


def test_google_403_on_delete_is_failed_not_retried(db_session: Session) -> None:
    setup = setup_service(db_session, [*evidence_script(), *evidence_script(), http_error(403)])
    approved = preview(setup)
    with pytest.raises(GoogleWorkspaceError):
        execute(setup, approved)
    assert len(writes(setup.factory)) == 1
    db_session.expire_all()
    assert row(db_session).status == "failed"


@pytest.mark.parametrize("observer", ["none", "ou_super"])
def test_absent_group_is_not_concluded_without_customer_wide_authority(
    db_session: Session, observer: str
) -> None:
    setup, approved, correlation = ambiguous_setup(db_session, [])
    setup.roles.observer = observer
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization_id,
            confirmation_token=approved.confirmation_token,
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_CHANGE_RECONCILIATION_NOT_AVAILABLE
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.resolve_unknown(
            actor=setup.actor,
            organization_id=setup.organization_id,
            correlation_id=UUID(correlation),
            typed_acknowledgement="RESOLVE UNKNOWN",
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_CHANGE_RECONCILIATION_NOT_AVAILABLE
    db_session.expire_all()
    assert row(db_session).status == "unknown"
    # No Google read was made to observe the group.
    assert not [c for c in setup.factory.calls[-2:] if c["method"] == "groups.get"]


def test_absent_group_with_customer_scoped_groups_read_role_is_concluded(
    db_session: Session,
) -> None:
    setup, approved, _ = ambiguous_setup(db_session, [not_found()])
    setup.roles.observer = "groups"
    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=approved.confirmation_token,
    )
    assert result.status == "observed_applied_unattributed"
    assert setup.roles.observer_calls == ["admin-1"]


def test_customer_changed_since_preview_blocks_reconciliation(db_session: Session) -> None:
    setup, approved, _ = ambiguous_setup(db_session, [])
    stored = row(db_session)
    stored.google_customer_id = "customer-google-other"
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization_id,
            confirmation_token=approved.confirmation_token,
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_CHANGE_RECONCILIATION_NOT_AVAILABLE


# Unknown outcomes ------------------------------------------------------------------------------


def ambiguous_setup(db_session: Session, extra: list[Any]) -> tuple[Setup, Any, str]:
    setup = setup_service(db_session, [*evidence_script(), *evidence_script(), TIMEOUT, *extra])
    approved = preview(setup)
    with pytest.raises(GroupChangeAmbiguousError) as caught:
        execute(setup, approved)
    return setup, approved, caught.value.correlation_id


def test_ambiguous_delete_stays_unknown_and_keeps_the_address_claimed(
    db_session: Session,
) -> None:
    setup, _, correlation = ambiguous_setup(db_session, [])
    db_session.expire_all()
    stored = row(db_session)
    assert stored.status == "unknown"
    assert str(stored.id) == correlation
    assert len(writes(setup.factory)) == 1
    assert group_creation_claim_exists(
        db_session, organization_id=setup.organization_id, address=GROUP_EMAIL
    )
    assert group_alias_claim_exists(
        db_session, organization_id=setup.organization_id, address=GROUP_EMAIL.upper()
    )
    assert setup.service._address_claimed_elsewhere(setup.organization_id, GROUP_EMAIL)
    # A new preview (delete or update) on the same group is refused while unknown.
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview(setup)
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_CHANGE_UNRESOLVED


def test_reconcile_absent_group_is_recorded_as_deleted(db_session: Session) -> None:
    setup, approved, _ = ambiguous_setup(db_session, [not_found()])
    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=approved.confirmation_token,
    )
    assert result.operation == "group_delete"
    assert result.status == "observed_applied_unattributed"
    assert "no longer shows" in result.message
    db_session.expire_all()
    assert row(db_session).status == "reconciled"
    assert not group_creation_claim_exists(
        db_session, organization_id=setup.organization_id, address=GROUP_EMAIL
    )
    assert len(writes(setup.factory)) == 1


def test_reconcile_present_group_within_min_age_stays_unknown(db_session: Session) -> None:
    value = group_value()
    present = [value, {"groups": [value]}]
    setup, approved, _ = ambiguous_setup(db_session, [*present, *present])
    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=approved.confirmation_token,
    )
    assert result.status == "unknown"
    assert "just-deleted" in result.message
    db_session.expire_all()
    assert row(db_session).status == "unknown"


def test_reconcile_present_group_after_min_age_is_not_applied(db_session: Session) -> None:
    value = group_value()
    present = [value, {"groups": [value]}]
    setup, approved, _ = ambiguous_setup(db_session, [*present, *present])
    age_row(db_session, 11)
    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=approved.confirmation_token,
    )
    assert result.status == "observed_not_applied"
    db_session.expire_all()
    assert row(db_session).status == "failed"


def test_resolve_unknown_present_group_is_too_early_then_not_applied(
    db_session: Session,
) -> None:
    value = group_value()
    present = [value, {"groups": [value]}]
    setup, _, correlation = ambiguous_setup(db_session, [*present, *present])
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.resolve_unknown(
            actor=setup.actor,
            organization_id=setup.organization_id,
            correlation_id=UUID(correlation),
            typed_acknowledgement="RESOLVE UNKNOWN",
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GROUP_CHANGE_RESOLUTION_TOO_EARLY
    db_session.expire_all()
    assert row(db_session).status == "unknown"
    age_row(db_session, 11)
    result = setup.service.resolve_unknown(
        actor=setup.actor,
        organization_id=setup.organization_id,
        correlation_id=UUID(correlation),
        typed_acknowledgement="RESOLVE UNKNOWN",
    )
    assert result.status == "observed_not_applied"
    db_session.expire_all()
    assert row(db_session).status == "failed"
    assert len(writes(setup.factory)) == 1


def test_resolve_unknown_absent_group_is_deleted_immediately(db_session: Session) -> None:
    setup, _, correlation = ambiguous_setup(db_session, [not_found()])
    result = setup.service.resolve_unknown(
        actor=setup.actor,
        organization_id=setup.organization_id,
        correlation_id=UUID(correlation),
        typed_acknowledgement="RESOLVE UNKNOWN",
    )
    assert result.status == "observed_applied_unattributed"
    db_session.expire_all()
    assert row(db_session).status == "reconciled"


def test_delete_after_succeeded_update_keeps_update_evidence_as_history(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, evidence_script())
    update_row = GoogleWorkspaceGroupChangeConfirmation(
        organization_id=setup.organization_id,
        customer_id=setup.connector.organization.customer_id,
        connector_config_id=setup.connector.id,
        connector_config_revision=setup.connector.connection_config_revision,
        actor_user_id=setup.actor.id,
        session_binding_digest=SESSION,
        reauthentication_grant_id=None,
        google_customer_id=CUSTOMER,
        operation="group_update",
        target_key=f"group:{GROUP_ID}",
        group_google_id=GROUP_ID,
        group_email_key=GROUP_EMAIL,
        requested_changes_digest="a" * 64,
        target_state_digest="b" * 64,
        previous_state_digest="c" * 64,
        state_fingerprint="d" * 64,
        token_digest="e" * 64,
        status="succeeded",
        expires_at=datetime.now(UTC),
    )
    db_session.add(update_row)
    db_session.commit()
    preview(setup)
    rows = db_session.scalars(select(GoogleWorkspaceGroupChangeConfirmation)).all()
    by_operation = {item.operation: item for item in rows}
    assert by_operation["group_update"].target_key.startswith(f"group:{GROUP_ID}#")
    assert by_operation["group_delete"].target_key == f"group:{GROUP_ID}"


def test_typed_confirmation_helper() -> None:
    assert delete_typed_confirmation("a@example.test") == "DELETE GROUP a@example.test"


# API ---------------------------------------------------------------------------------------------

SERVICE_PATH = "app.api.v1.group_delete.GoogleWorkspaceGroupDeleteService.from_settings"


def _api_connector(db_session: Session) -> UUID:
    connector, _ = create_connector(db_session)
    connector.google_customer_id = CUSTOMER
    connector.identity_verification_status = "verified"
    db_session.commit()
    return connector.organization_id


def test_api_delete_flow_is_no_store_and_audits_without_secrets(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    factory = DeleteFakeFactory([*evidence_script(), *evidence_script(), *evidence_script(), ""])
    roles = FakeRoles()
    base = f"/api/v1/organizations/{organization_id}/google-workspace/groups/delete"
    target = {"group_google_id": GROUP_ID}
    with patch(SERVICE_PATH, side_effect=lambda db: build_service(db, factory, roles)):
        check = client.post(f"{base}/check", json=target, headers=auth_headers)
        reauth = client.post(
            f"{base}/reauthenticate",
            json={**target, "password": DEMO_PASSWORD},
            headers=auth_headers,
        )
        previewed = client.post(
            f"{base}/preview",
            json={**target, "reauthentication_token": reauth.json()["reauthentication_token"]},
            headers=auth_headers,
        )
        executed = client.post(
            f"{base}/execute",
            json={
                **target,
                "confirmation_token": previewed.json()["confirmation_token"],
                "typed_confirmation": previewed.json()["typed_confirmation"],
            },
            headers=auth_headers,
        )
    for response in (check, reauth, previewed, executed):
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store, max-age=0"
    body = check.json()
    assert body["evidence"]["deletable"] is True
    assert body["evidence"]["direct_member_count"] == 3
    assert "state_fingerprint" not in body["evidence"]
    assert executed.json()["outcome"] == "deleted"
    assert len(writes(factory)) == 1
    events = db_session.scalars(
        select(AuditEvent).where(AuditEvent.action.like("google_workspace.group_change.%"))
    ).all()
    assert {event.action for event in events} == {
        "google_workspace.group_change.delete_checked",
        "google_workspace.group_change.delete_reauthenticated",
        "google_workspace.group_change.delete_previewed",
        "google_workspace.group_change.deleted",
    }
    serialized = json.dumps([event.metadata_json for event in events], default=str)
    for secret in (
        reauth.json()["reauthentication_token"],
        previewed.json()["confirmation_token"],
        DEMO_PASSWORD,
        GROUP_NAME,
    ):
        assert secret not in serialized


def test_api_refused_preview_is_409_and_ambiguous_execute_offers_reconciliation(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    factory = DeleteFakeFactory(
        [*evidence_script(), *evidence_script(), *evidence_script(), TIMEOUT, not_found()]
    )
    roles = FakeRoles()
    roles.assigned_to = [GROUP_ID]
    base = f"/api/v1/organizations/{organization_id}/google-workspace/groups"
    target = {"group_google_id": GROUP_ID}
    with patch(SERVICE_PATH, side_effect=lambda db: build_service(db, factory, roles)):
        reauth = client.post(
            f"{base}/delete/reauthenticate",
            json={**target, "password": DEMO_PASSWORD},
            headers=auth_headers,
        )
        refused = client.post(
            f"{base}/delete/preview",
            json={**target, "reauthentication_token": reauth.json()["reauthentication_token"]},
            headers=auth_headers,
        )
        roles.assigned_to = []
        reauth = client.post(
            f"{base}/delete/reauthenticate",
            json={**target, "password": DEMO_PASSWORD},
            headers=auth_headers,
        )
        previewed = client.post(
            f"{base}/delete/preview",
            json={**target, "reauthentication_token": reauth.json()["reauthentication_token"]},
            headers=auth_headers,
        )
        executed = client.post(
            f"{base}/delete/execute",
            json={
                **target,
                "confirmation_token": previewed.json()["confirmation_token"],
                "typed_confirmation": previewed.json()["typed_confirmation"],
            },
            headers=auth_headers,
        )
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "group_delete_refused"
    assert executed.status_code >= 500
    assert executed.json()["detail"]["reconciliation_available"] is True
    reconcile_path = "app.api.v1.group_changes.GoogleWorkspaceGroupChangeService.from_settings"
    with patch(reconcile_path, side_effect=lambda db: build_service(db, factory, roles)):
        reconciled = client.post(
            f"{base}/changes/reconcile",
            json={"confirmation_token": previewed.json()["confirmation_token"]},
            headers=auth_headers,
        )
    assert reconciled.status_code == 200, reconciled.text
    assert reconciled.json()["operation"] == "group_delete"
    assert reconciled.json()["status"] == "observed_applied_unattributed"


def test_api_customer_user_is_rejected_before_the_service(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    connector = db_session.scalar(
        select(ConnectorConfig).where(ConnectorConfig.organization_id == organization_id)
    )
    assert connector is not None
    member = add_user(db_session, "group-delete-member@example.test")
    add_membership(db_session, member, str(connector.organization.customer_id), "customer_user")
    base = f"/api/v1/organizations/{organization_id}/google-workspace/groups/delete"
    target = {"group_google_id": GROUP_ID}
    with patch(SERVICE_PATH) as factory:
        headers = login_headers(client, member.email)
        responses = [
            client.post(f"{base}/check", json=target, headers=headers),
            client.post(
                f"{base}/reauthenticate", json={**target, "password": "x"}, headers=headers
            ),
            client.post(
                f"{base}/preview",
                json={**target, "reauthentication_token": "x" * 40},
                headers=headers,
            ),
            client.post(
                f"{base}/execute",
                json={**target, "confirmation_token": "x" * 40, "typed_confirmation": "x"},
                headers=headers,
            ),
        ]
    assert [response.status_code for response in responses] == [403, 403, 403, 403]
    factory.assert_not_called()


def test_api_rejects_unknown_fields_and_invalid_group_ids(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    base = f"/api/v1/organizations/{organization_id}/google-workspace/groups/delete"
    with patch(SERVICE_PATH) as factory:
        extra = client.post(
            f"{base}/check",
            json={"group_google_id": GROUP_ID, "email": GROUP_EMAIL},
            headers=auth_headers,
        )
        invalid = client.post(
            f"{base}/check", json={"group_google_id": "../groups"}, headers=auth_headers
        )
    assert extra.status_code == 422
    assert invalid.status_code == 422
    factory.assert_not_called()
