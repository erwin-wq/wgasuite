from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError
from httplib2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_credentials import (
    DIRECTORY_USER_READONLY_SCOPE,
    DIRECTORY_USER_WRITE_SCOPE,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import (
    AuditEvent,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
)
from app.services.google_workspace_domains import WorkspaceDomain, WorkspaceDomainInventory
from app.services.google_workspace_orgunits import OrganizationalUnit
from app.services.google_workspace_user_creation import (
    GoogleWorkspaceUserCreationReconciliationService,
    GoogleWorkspaceUserCreationService,
    UserCreationAmbiguousError,
    UserCreationPreview,
)
from app.services.google_workspace_user_lookup import (
    GoogleWorkspaceUserLookupResult,
    GoogleWorkspaceUserProfile,
    GoogleWorkspaceUserProfileContacts,
    GoogleWorkspaceUserProfileValue,
)
from tests.group_alias_claims import group_alias_claim
from tests.test_customer_data_scoping import (
    add_membership,
    add_user,
    create_customer,
    create_organization,
    login_headers,
)
from tests.test_google_workspace_connection import create_connector

PASSWORD_MARKER = "Fictional-Password-Marker-42!"


def profile(given_name: str = "Casey", family_name: str = "Example") -> GoogleWorkspaceUserProfile:
    empty_contacts = GoogleWorkspaceUserProfileContacts(status="not_configured", items=[])
    empty = GoogleWorkspaceUserProfileValue(status="not_configured")
    return GoogleWorkspaceUserProfile(
        first_name=GoogleWorkspaceUserProfileValue(status="available", value=given_name),
        last_name=GoogleWorkspaceUserProfileValue(status="available", value=family_name),
        display_name=empty,
        employee_id=GoogleWorkspaceUserProfileValue(status="unsupported"),
        department=empty,
        job_title=empty,
        manager=empty,
        organization_name=empty,
        organization_location=empty,
        work_phones=empty_contacts,
        work_emails=empty_contacts,
        recovery_email=GoogleWorkspaceUserProfileValue(status="withheld"),
        recovery_phone=GoogleWorkspaceUserProfileValue(status="withheld"),
        password_change_required=GoogleWorkspaceUserProfileValue(status="available", value=True),
    )


def identity(
    email: str,
    user_id: str,
    *,
    customer_id: str = "C-google-1",
    is_super_admin: bool = False,
    is_delegated_admin: bool = False,
    org_unit_path: str = "/Engineering",
) -> GoogleWorkspaceUserLookupResult:
    return GoogleWorkspaceUserLookupResult(
        id=user_id,
        customer_id=customer_id,
        full_name="Casey Example",
        primary_email=email,
        aliases=[],
        non_editable_aliases=[],
        suspended=False,
        archived=False,
        org_unit_path=org_unit_path,
        is_mailbox_setup=True,
        matched_by="primary_email",
        is_super_admin=is_super_admin,
        is_delegated_admin=is_delegated_admin,
        is_guest_user=False,
        profile=profile(),
    )


class FakeLookup:
    def __init__(self) -> None:
        self.admin = identity("admin@example.com", "admin-1", is_super_admin=True)
        self.conflict: GoogleWorkspaceUserLookupResult | None = None
        self.created = identity("casey@example.test", "created-1")
        self.calls: list[dict[str, Any]] = []

    def lookup(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        self.calls.append({"method": "lookup", **kwargs})
        email = kwargs["email"].casefold()
        if email == self.admin.primary_email:
            return self.admin
        if self.conflict is not None:
            return self.conflict
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND)

    def lookup_by_id(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        self.calls.append({"method": "lookup_by_id", **kwargs})
        return self.created


class FakeDomains:
    def __init__(self) -> None:
        self.inventory = WorkspaceDomainInventory(
            domains=(WorkspaceDomain("example.test", "primary", True, None),),
            aliases=(),
        )

    def list_inventory(self, **kwargs: Any) -> WorkspaceDomainInventory:
        return self.inventory


class FakeOrgunits:
    def __init__(self) -> None:
        self.unit = OrganizationalUnit(
            "id:engineering", "Engineering", None, "/Engineering", "id:root", "/"
        )

    def get_organizational_unit(self, **kwargs: Any) -> OrganizationalUnit:
        return self.unit


class FakeRequest:
    def __init__(self, client: FakeClient) -> None:
        self.client = client

    def execute(self, **kwargs: Any) -> Any:
        self.client.calls[-1]["execute_kwargs"] = kwargs
        if isinstance(self.client.response, Exception):
            raise self.client.response
        return self.client.response


class FakeUsers:
    def __init__(self, client: FakeClient) -> None:
        self.client = client

    def list(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "list", "kwargs": kwargs})
        return FakeRequest(self.client)

    def insert(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "insert", "kwargs": kwargs})
        return FakeRequest(self.client)


class FakeClient:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    def users(self) -> FakeUsers:
        return FakeUsers(self)

    def close(self) -> None:
        self.closed = True


class FakeFactory:
    def __init__(self, clients: list[FakeClient]) -> None:
        self.clients = clients
        self.issued: list[FakeClient] = []
        self.calls: list[dict[str, Any]] = []

    def for_directory_users(self, **kwargs: Any) -> FakeClient:
        self.calls.append(kwargs)
        if not self.clients:
            raise AssertionError("unexpected Directory client construction")
        client = self.clients.pop(0)
        self.issued.append(client)
        return client


def insert_response() -> dict[str, Any]:
    return {
        "id": "created-1",
        "primaryEmail": "casey@example.test",
        "customerId": "C-google-1",
        "name": {"givenName": "Casey", "familyName": "Example"},
        "orgUnitPath": "/Engineering",
        "changePasswordAtNextLogin": True,
        "isAdmin": False,
        "isDelegatedAdmin": False,
        "isGuestUser": False,
    }


def creation_service(
    db: Session,
    *,
    deleted_response: Any | None = None,
    write_response: Any | None = None,
) -> tuple[
    GoogleWorkspaceUserCreationService,
    FakeFactory,
    FakeLookup,
    FakeDomains,
    FakeOrgunits,
    Any,
    Any,
]:
    connector, actor = create_connector(db)
    lookup = FakeLookup()
    domains = FakeDomains()
    orgunits = FakeOrgunits()
    normalized_deleted = deleted_response if deleted_response is not None else {"users": []}
    clients = [FakeClient(normalized_deleted), FakeClient(normalized_deleted)]
    if write_response is not None:
        clients.append(FakeClient(write_response))
    factory = FakeFactory(clients)
    service = GoogleWorkspaceUserCreationService(
        db,
        factory,  # type: ignore[arg-type]
        lookup,  # type: ignore[arg-type]
        domains,  # type: ignore[arg-type]
        orgunits,  # type: ignore[arg-type]
    )
    return service, factory, lookup, domains, orgunits, connector, actor


def preview(service: GoogleWorkspaceUserCreationService, connector: Any, actor: Any):
    return service.preview_creation(
        actor=actor,
        organization_id=connector.organization_id,
        given_name=" Casey ",
        family_name=" Example ",
        primary_email="CASEY@example.test",
        domain_name="example.test",
        org_unit_id="id:engineering",
        change_password_at_next_login=True,
    )


def test_preview_persists_only_non_secret_tenant_bound_configuration(
    db_session: Session,
) -> None:
    service, _, _, _, _, connector, actor = creation_service(db_session)
    result = preview(service, connector, actor)

    saved = db_session.scalar(select(GoogleWorkspaceUserCreationConfirmation))
    assert saved is not None
    assert saved.target_primary_email == "casey@example.test"
    assert saved.connector_config_revision == connector.connection_config_revision
    assert saved.google_customer_id == "C-google-1"
    assert saved.org_unit_id == "id:engineering"
    assert saved.token_digest != result.confirmation_token
    assert PASSWORD_MARKER not in repr(saved.__dict__)
    assert "initial_password" not in saved.__table__.columns
    assert "password_hash" not in saved.__table__.columns


def test_execute_uses_allowlisted_payload_no_conflict_takeover_and_no_retry(
    db_session: Session,
) -> None:
    service, factory, _, _, _, connector, actor = creation_service(
        db_session, write_response=insert_response()
    )
    grant = preview(service, connector, actor)
    result = service.execute_creation(
        actor=actor,
        organization_id=connector.organization_id,
        confirmation_token=grant.confirmation_token,
        initial_password=PASSWORD_MARKER,
    )

    assert result.google_user_id == "created-1"
    assert [call["scopes"] for call in factory.calls] == [
        (DIRECTORY_USER_READONLY_SCOPE,),
        (DIRECTORY_USER_READONLY_SCOPE,),
        (DIRECTORY_USER_WRITE_SCOPE,),
    ]
    assert sum(client.calls[0]["method"] == "insert" for client in factory.issued) == 1
    saved = db_session.scalar(select(GoogleWorkspaceUserCreationConfirmation))
    assert saved is not None and saved.status == "succeeded"
    assert saved.created_google_user_id == "created-1"
    assert PASSWORD_MARKER not in repr(saved.__dict__)


def test_exact_insert_payload_is_secret_only_in_transient_google_request(
    db_session: Session,
) -> None:
    deleted_client = FakeClient({"users": []})
    write_client = FakeClient(insert_response())
    connector, actor = create_connector(db_session)
    lookup, domains, orgunits = FakeLookup(), FakeDomains(), FakeOrgunits()
    factory = FakeFactory([deleted_client, FakeClient({"users": []}), write_client])
    service = GoogleWorkspaceUserCreationService(
        db_session,
        factory,  # type: ignore[arg-type]
        lookup,  # type: ignore[arg-type]
        domains,  # type: ignore[arg-type]
        orgunits,  # type: ignore[arg-type]
    )
    grant = preview(service, connector, actor)
    service.execute_creation(
        actor=actor,
        organization_id=connector.organization_id,
        confirmation_token=grant.confirmation_token,
        initial_password=PASSWORD_MARKER,
    )

    assert write_client.calls == [
        {
            "method": "insert",
            "kwargs": {
                "body": {
                    "primaryEmail": "casey@example.test",
                    "name": {"givenName": "Casey", "familyName": "Example"},
                    "password": PASSWORD_MARKER,
                    "changePasswordAtNextLogin": True,
                    "orgUnitPath": "/Engineering",
                },
                "resolveConflictAccount": False,
                "fields": (
                    "id,primaryEmail,customerId,name(fullName,givenName,familyName),"
                    "orgUnitPath,changePasswordAtNextLogin,isAdmin,isDelegatedAdmin,"
                    "isGuestUser"
                ),
            },
            "execute_kwargs": {"num_retries": 0},
        }
    ]
    assert write_client.closed is True


@pytest.mark.parametrize(
    ("password", "valid"),
    [("short", False), ("x" * 101, False), ("valid-Password-42!", True), ("bad\npass123", False)],
)
def test_password_validation_is_bounded_and_sanitized(password: str, valid: bool) -> None:
    if valid:
        GoogleWorkspaceUserCreationService._validate_password(password)
    else:
        with pytest.raises(GoogleWorkspaceError) as error:
            GoogleWorkspaceUserCreationService._validate_password(password)
        assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_PASSWORD_INVALID
        assert password not in str(error.value)


def test_alias_or_primary_conflict_fails_before_confirmation(db_session: Session) -> None:
    service, factory, lookup, _, _, connector, actor = creation_service(db_session)
    lookup.conflict = identity("existing@example.test", "existing-1")
    lookup.conflict.aliases.append("casey@example.test")

    with pytest.raises(GoogleWorkspaceError) as error:
        preview(service, connector, actor)

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADDRESS_CONFLICT
    assert factory.calls == []
    assert db_session.scalar(select(GoogleWorkspaceUserCreationConfirmation)) is None


def test_deleted_account_conflict_is_rejected(db_session: Session) -> None:
    service, _, _, _, _, connector, actor = creation_service(
        db_session,
        deleted_response={
            "users": [
                {
                    "id": "deleted-1",
                    "primaryEmail": "casey@example.test",
                    "customerId": "C-google-1",
                    "deletionTime": "2026-12-01T00:00:00Z",
                }
            ]
        },
    )

    with pytest.raises(GoogleWorkspaceError) as error:
        preview(service, connector, actor)

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_DELETED_CONFLICT


@pytest.mark.parametrize("kind,verified", [("alias", True), ("secondary", False), ("domain", True)])
def test_only_verified_primary_or_secondary_domains_are_eligible(
    db_session: Session, kind: Any, verified: bool
) -> None:
    service, factory, _, domains, _, connector, actor = creation_service(db_session)
    domains.inventory = WorkspaceDomainInventory(
        domains=(WorkspaceDomain("example.test", kind, verified, None),), aliases=()
    )

    with pytest.raises(GoogleWorkspaceError) as error:
        preview(service, connector, actor)

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_DOMAIN_INVALID
    assert factory.calls == []


def test_super_admin_subject_and_non_guest_ou_are_required(db_session: Session) -> None:
    service, factory, lookup, _, orgunits, connector, actor = creation_service(db_session)
    lookup.admin = identity("admin@example.com", "admin-1", is_delegated_admin=True)
    with pytest.raises(GoogleWorkspaceError) as admin_error:
        preview(service, connector, actor)
    assert admin_error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADMIN_REQUIRED
    assert factory.calls == []

    lookup.admin = identity("admin@example.com", "admin-1", is_super_admin=True)
    orgunits.unit = OrganizationalUnit(
        "id:guests", "Workspace Guests", None, "/Workspace Guests", "id:root", "/"
    )
    with pytest.raises(GoogleWorkspaceError) as ou_error:
        preview(service, connector, actor)
    assert ou_error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ORGUNIT_INVALID


def test_connector_revision_change_rejects_without_write(db_session: Session) -> None:
    service, factory, _, _, _, connector, actor = creation_service(db_session)
    grant = preview(service, connector, actor)
    connector.connection_config_revision += 1
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as error:
        service.execute_creation(
            actor=actor,
            organization_id=connector.organization_id,
            confirmation_token=grant.confirmation_token,
            initial_password=PASSWORD_MARKER,
        )

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_STATE_CHANGED
    assert all(call["scopes"] == (DIRECTORY_USER_READONLY_SCOPE,) for call in factory.calls)


def test_timeout_is_unknown_single_use_and_reconciliation_never_claims_creation(
    db_session: Session,
) -> None:
    service, factory, lookup, _, _, connector, actor = creation_service(
        db_session, write_response=TimeoutError("private timeout detail")
    )
    grant = preview(service, connector, actor)

    with pytest.raises(UserCreationAmbiguousError) as error:
        service.execute_creation(
            actor=actor,
            organization_id=connector.organization_id,
            confirmation_token=grant.confirmation_token,
            initial_password=PASSWORD_MARKER,
        )
    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT
    with pytest.raises(GoogleWorkspaceError) as replay:
        service.execute_creation(
            actor=actor,
            organization_id=connector.organization_id,
            confirmation_token=grant.confirmation_token,
            initial_password=PASSWORD_MARKER,
        )
    assert replay.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_USED

    lookup.conflict = lookup.created
    result = GoogleWorkspaceUserCreationReconciliationService(
        db_session, service, poll_delays=(0.0,), sleeper=lambda _: None
    ).reconcile_creation(
        actor=actor,
        organization_id=connector.organization_id,
        confirmation_token=grant.confirmation_token,
    )
    assert result.status == "observed_unattributed"
    assert "cannot be conclusively" in result.message
    assert sum(1 for call in factory.calls if call["scopes"] == (DIRECTORY_USER_WRITE_SCOPE,)) == 1


def test_unresolved_claim_blocks_new_preview_after_token_expiry(db_session: Session) -> None:
    service, _, _, _, _, connector, actor = creation_service(
        db_session, write_response=TimeoutError("timeout")
    )
    grant = preview(service, connector, actor)
    with pytest.raises(UserCreationAmbiguousError):
        service.execute_creation(
            actor=actor,
            organization_id=connector.organization_id,
            confirmation_token=grant.confirmation_token,
            initial_password=PASSWORD_MARKER,
        )
    confirmation = db_session.scalar(select(GoogleWorkspaceUserCreationConfirmation))
    assert confirmation is not None
    confirmation.expires_at = datetime.now(UTC) - timedelta(days=1)
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as blocked:
        preview(service, connector, actor)
    assert blocked.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_USED


def test_pending_rename_claim_blocks_creation_for_same_normalized_address(
    db_session: Session,
) -> None:
    service, factory, _, _, _, connector, actor = creation_service(db_session)
    db_session.add(
        GoogleWorkspaceUserUpdateConfirmation(
            organization_id=connector.organization_id,
            customer_id=connector.organization.customer_id,
            connector_config_id=connector.id,
            connector_config_revision=connector.connection_config_revision,
            actor_user_id=actor.id,
            google_customer_id="C-google-1",
            target_google_id="existing-1",
            expected_primary_email="existing@example.test",
            destination_email_key="casey@example.test",
            operation="primary_email_rename",
            changed_fields='["primary_email"]',
            requested_changes_digest="a" * 64,
            state_fingerprint="b" * 64,
            token_digest="c" * 64,
            status="pending",
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as error:
        preview(service, connector, actor)

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADDRESS_CONFLICT
    assert factory.calls == []


@pytest.mark.parametrize(
    ("claim_status", "expires_in_minutes", "blocks"),
    [("pending", 5, True), ("unknown", -60, True), ("failed", 5, False)],
)
def test_group_alias_claim_blocks_creation_for_same_normalized_address(
    db_session: Session, claim_status: str, expires_in_minutes: int, blocks: bool
) -> None:
    service, factory, _, _, _, connector, actor = creation_service(db_session)
    db_session.add(
        group_alias_claim(
            organization_id=connector.organization_id,
            customer_id=connector.organization.customer_id,
            connector=connector,
            actor_id=actor.id,
            address="casey@example.test",
            status=claim_status,
            expires_at=datetime.now(UTC) + timedelta(minutes=expires_in_minutes),
        )
    )
    db_session.commit()

    if not blocks:
        assert preview(service, connector, actor).confirmation_token
        return
    with pytest.raises(GoogleWorkspaceError) as error:
        preview(service, connector, actor)
    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADDRESS_CONFLICT
    assert factory.calls == []


def test_cross_tenant_actor_fails_before_google_client_construction(db_session: Session) -> None:
    service, factory, _, _, _, connector, _ = creation_service(db_session)
    other_connector, _ = create_connector(db_session)
    actor = add_user(db_session, f"cross-{uuid4().hex}@example.test")
    add_membership(
        db_session, actor, str(other_connector.organization.customer_id), "customer_admin"
    )

    with pytest.raises(GoogleWorkspaceError) as error:
        preview(service, connector, actor)

    assert error.value.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED
    assert factory.calls == []


def google_http_error(status_code: int, reason: str) -> HttpError:
    content = json.dumps(
        {"error": {"message": PASSWORD_MARKER, "errors": [{"reason": reason}]}}
    ).encode()
    return HttpError(Response({"status": str(status_code)}), content)


@pytest.mark.parametrize(
    ("upstream", "code", "status"),
    [
        (google_http_error(409, "duplicate"), GoogleWorkspaceErrorCode.GOOGLE_CONFLICT, "failed"),
        (google_http_error(403, "forbidden"), GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN, "failed"),
        (
            google_http_error(503, "backendError"),
            GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE,
            "unknown",
        ),
    ],
)
def test_google_failures_are_sanitized_and_never_retried(
    db_session: Session,
    upstream: Exception,
    code: GoogleWorkspaceErrorCode,
    status: str,
) -> None:
    service, factory, _, _, _, connector, actor = creation_service(
        db_session, write_response=upstream
    )
    grant = preview(service, connector, actor)
    with pytest.raises(GoogleWorkspaceError) as error:
        service.execute_creation(
            actor=actor,
            organization_id=connector.organization_id,
            confirmation_token=grant.confirmation_token,
            initial_password=PASSWORD_MARKER,
        )
    assert error.value.code == code
    assert PASSWORD_MARKER not in str(error.value)
    saved = db_session.scalar(select(GoogleWorkspaceUserCreationConfirmation))
    assert saved is not None and saved.status == status
    assert sum(call["scopes"] == (DIRECTORY_USER_WRITE_SCOPE,) for call in factory.calls) == 1


def test_execution_endpoint_does_not_echo_password_in_error_or_audit(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
) -> None:
    organization = create_organization(client, auth_headers, None, "Creation Secret Audit Org")

    def reject(**kwargs: Any) -> None:
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_PASSWORD_INVALID)

    fake = type("FakeCreation", (), {"execute_creation": lambda self, **kwargs: reject()})()
    with patch(
        "app.api.v1.router.GoogleWorkspaceUserCreationService.from_settings", return_value=fake
    ):
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/create",
            json={"confirmation_token": "x" * 40, "initial_password": PASSWORD_MARKER},
            headers=auth_headers,
        )

    assert response.status_code == 422
    assert PASSWORD_MARKER not in response.text
    event = db_session.scalar(
        select(AuditEvent)
        .where(AuditEvent.action == "google_workspace.user.created")
        .order_by(AuditEvent.created_at.desc())
    )
    assert event is not None
    assert PASSWORD_MARKER not in str(event.metadata_json)
    assert PASSWORD_MARKER not in (event.reason or "")


def test_customer_viewer_is_rejected_before_service_construction(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
) -> None:
    customer = create_customer(client, auth_headers, "Creation RBAC Customer")
    organization = create_organization(
        client, auth_headers, customer["id"], "Creation RBAC Organization"
    )
    viewer = add_user(db_session, "creation-viewer@example.test")
    add_membership(db_session, viewer, customer["id"], "customer_user")

    with patch(
        "app.api.v1.router.GoogleWorkspaceUserCreationService.from_settings"
    ) as service_factory:
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/create/preview",
            json={
                "given_name": "Casey",
                "family_name": "Example",
                "primary_email": "casey@example.test",
                "domain_name": "example.test",
                "org_unit_id": "id:engineering",
                "change_password_at_next_login": True,
            },
            headers=login_headers(client, viewer.email),
        )
    assert response.status_code == 403
    service_factory.assert_not_called()


def test_preview_endpoint_audit_excludes_confirmation_and_primary_email(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
) -> None:
    organization = create_organization(client, auth_headers, None, "Creation Preview Audit Org")
    result = UserCreationPreview(
        primary_email="casey@example.test",
        given_name="Casey",
        family_name="Example",
        domain_name="example.test",
        org_unit_id="id:engineering",
        org_unit_path="/Engineering",
        change_password_at_next_login=True,
        domain_verified=True,
        collision_check="no_directory_user_found",
        confirmation_token="fictional-confirmation-token-that-is-not-persisted",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        effect="One standard user may be created.",
    )
    fake = type("FakeCreation", (), {"preview_creation": lambda self, **kwargs: result})()
    with patch(
        "app.api.v1.router.GoogleWorkspaceUserCreationService.from_settings", return_value=fake
    ):
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/create/preview",
            json={
                "given_name": "Casey",
                "family_name": "Example",
                "primary_email": "casey@example.test",
                "domain_name": "example.test",
                "org_unit_id": "id:engineering",
                "change_password_at_next_login": True,
            },
            headers=auth_headers,
        )
    assert response.status_code == 200
    event = db_session.scalar(
        select(AuditEvent)
        .where(AuditEvent.action == "google_workspace.user.create_previewed")
        .order_by(AuditEvent.created_at.desc())
    )
    assert event is not None
    serialized = str(event.metadata_json)
    assert result.confirmation_token not in serialized
    assert result.primary_email not in serialized
