from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.connectors.google_workspace_credentials import (
    DIRECTORY_DOMAIN_READONLY_SCOPE,
    DIRECTORY_GROUP_READONLY_SCOPE,
    DIRECTORY_ORGUNIT_READONLY_SCOPE,
    DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE,
    DIRECTORY_USER_READONLY_SCOPE,
)
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
)
from app.models import (
    AuditEvent,
    ConnectorConfig,
    Customer,
    CustomerMembership,
    GoogleWorkspaceCapabilityEvidence,
    Organization,
    User,
)
from app.services.google_workspace_capabilities import workspace_capability_manifest
from app.services.passwords import hash_password
from app.services.workspace_tenant_diagnostics import (
    DiagnosticError,
    WorkspaceTenantDiagnostics,
    _connector_claim_statement,
)


class FakeRequest:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.response = {} if response is None else response
        self.error = error
        self.num_retries: int | None = None

    def execute(self, *, num_retries: int) -> Any:
        self.num_retries = num_retries
        if self.error:
            raise self.error
        return self.response


class FakeResource:
    def __init__(self, client: "FakeClient", name: str) -> None:
        self.client = client
        self.name = name

    def _request(self, method: str, kwargs: dict[str, Any]) -> FakeRequest:
        self.client.calls.append((self.name, method, kwargs))
        return FakeRequest(self.client.response, self.client.error)

    def get(self, **kwargs: Any) -> FakeRequest:
        return self._request("get", kwargs)

    def list(self, **kwargs: Any) -> FakeRequest:
        return self._request("list", kwargs)


class FakeClient:
    def __init__(self, response: Any, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.closed = False

    def users(self) -> FakeResource:
        return FakeResource(self, "users")

    def groups(self) -> FakeResource:
        return FakeResource(self, "groups")

    def orgunits(self) -> FakeResource:
        return FakeResource(self, "orgunits")

    def domains(self) -> FakeResource:
        return FakeResource(self, "domains")

    def roles(self) -> FakeResource:
        return FakeResource(self, "roles")

    def close(self) -> None:
        self.closed = True


class FakeFactory:
    def __init__(self, client: FakeClient) -> None:
        self.client = client
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def _return(self, name: str, kwargs: dict[str, Any]) -> FakeClient:
        self.calls.append((name, kwargs))
        return self.client

    def for_directory_users(self, **kwargs: Any) -> FakeClient:
        return self._return("users", kwargs)

    def for_directory_groups(self, **kwargs: Any) -> FakeClient:
        return self._return("groups", kwargs)

    def for_directory_orgunits(self, **kwargs: Any) -> FakeClient:
        return self._return("orgunits", kwargs)

    def for_directory_domains(self, **kwargs: Any) -> FakeClient:
        return self._return("domains", kwargs)

    def for_directory_role_management(self, **kwargs: Any) -> FakeClient:
        return self._return("roles", kwargs)


def create_context(db: Session) -> tuple[User, Customer, Organization, ConnectorConfig]:
    actor = db.scalar(select(User).where(User.email == "admin@example.local"))
    assert actor is not None
    customer = Customer(name="Diagnostic Customer", slug=f"diagnostic-{uuid4().hex}")
    db.add(customer)
    db.flush()
    organization = Organization(customer_id=customer.id, name="Diagnostic Organization")
    db.add(organization)
    db.flush()
    connector = ConnectorConfig(
        organization_id=organization.id,
        status="connected",
        lifecycle_state="active",
        connection_health="healthy",
        identity_verification_status="verified",
        google_customer_id="C-diagnostic",
        admin_subject_email="admin@example.invalid",
        credential_provider="managed_file",
        credential_ref="opaque",
    )
    db.add(connector)
    db.commit()
    return actor, customer, organization, connector


def test_manifest_is_canonical_and_separates_read_write_verification() -> None:
    manifest = workspace_capability_manifest()
    capabilities = {item["id"]: item for item in manifest["capabilities"]}

    assert len(capabilities) == 6
    assert capabilities["directory.users.read"]["read_scopes"] == [
        DIRECTORY_USER_READONLY_SCOPE
    ]
    assert capabilities["directory.users.read"]["write_scopes"] != []
    assert capabilities["directory.users.read"]["max_google_requests"] == 1
    assert capabilities["gmail.delegation.read"]["verification_supported"] is False
    assert capabilities["gmail.delegation.read"]["max_google_requests"] == 0


def test_postgres_claim_locks_only_connector_without_nullable_outer_join() -> None:
    sql = str(
        _connector_claim_statement(uuid4()).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    ).upper()

    assert "FOR UPDATE" in sql
    assert " JOIN " not in sql


@pytest.mark.parametrize(
    ("capability_id", "response", "factory_name", "scope", "resource", "method"),
    [
        (
            "directory.users.read",
            {
                "id": "user-1",
                "primaryEmail": "admin@example.invalid",
                "customerId": "C-diagnostic",
            },
            "users",
            DIRECTORY_USER_READONLY_SCOPE,
            "users",
            "get",
        ),
        (
            "directory.groups.read",
            {"groups": []},
            "groups",
            DIRECTORY_GROUP_READONLY_SCOPE,
            "groups",
            "list",
        ),
        (
            "directory.orgunits.read",
            {"organizationUnits": [{"orgUnitId": "id:child"}]},
            "orgunits",
            DIRECTORY_ORGUNIT_READONLY_SCOPE,
            "orgunits",
            "list",
        ),
        (
            "directory.domains.read",
            {"domains": [{"domainName": "example.invalid", "isPrimary": True}]},
            "domains",
            DIRECTORY_DOMAIN_READONLY_SCOPE,
            "domains",
            "list",
        ),
        (
            "directory.roles.read",
            {"items": []},
            "roles",
            DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE,
            "roles",
            "list",
        ),
    ],
)
def test_supported_probe_is_one_scoped_non_retried_read_and_closes_client(
    db_session: Session,
    capability_id: str,
    response: dict[str, Any],
    factory_name: str,
    scope: str,
    resource: str,
    method: str,
) -> None:
    actor, _, _, connector = create_context(db_session)
    client = FakeClient(response)
    factory = FakeFactory(client)

    outcome = WorkspaceTenantDiagnostics(db_session, factory).verify(
        actor=actor,
        tenant_id=connector.id,
        capability_id=capability_id,
        expected_config_revision=connector.connection_config_revision,
    )

    assert outcome.evidence.status == "verified"
    assert outcome.evidence.request_count == 1
    assert outcome.evidence.last_successful_at is not None
    assert factory.calls == [
        (
            factory_name,
            {
                "actor": actor,
                "organization_id": connector.organization_id,
                "scopes": [scope],
            },
        )
    ]
    assert len(client.calls) == 1
    assert client.calls[0][:2] == (resource, method)
    if capability_id == "directory.orgunits.read":
        assert client.calls[0][2] == {
            "customerId": "C-diagnostic",
            "orgUnitPath": "/",
            "type": "children",
            "fields": "organizationUnits(orgUnitId)",
        }
    assert client.closed is True
    audit = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "workspace_tenant.capability_verified",
            AuditEvent.object_id == str(connector.id),
        )
    )
    assert audit is not None
    assert audit.metadata_json["capability_id"] == capability_id
    assert "token" not in str(audit.metadata_json).lower()


@pytest.mark.parametrize(
    "error_code",
    [
        GoogleWorkspaceErrorCode.GOOGLE_UNAUTHORIZED,
        GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN,
        GoogleWorkspaceErrorCode.GOOGLE_SUBJECT_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED,
        GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE,
        GoogleWorkspaceErrorCode.GOOGLE_NETWORK_ERROR,
        GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT,
    ],
)
def test_failures_are_sanitized_and_preserve_last_success(
    db_session: Session, error_code: GoogleWorkspaceErrorCode
) -> None:
    actor, _, _, connector = create_context(db_session)
    prior = datetime(2026, 1, 1, tzinfo=UTC)
    evidence = GoogleWorkspaceCapabilityEvidence(
        connector_config_id=connector.id,
        capability_key="directory.groups.read",
        config_revision=connector.connection_config_revision,
        status="verified",
        checked_at=prior,
        last_successful_at=prior,
    )
    db_session.add(evidence)
    db_session.commit()
    client = FakeClient({}, GoogleWorkspaceError(error_code))

    outcome = WorkspaceTenantDiagnostics(db_session, FakeFactory(client)).verify(
        actor=actor,
        tenant_id=connector.id,
        capability_id="directory.groups.read",
        expected_config_revision=connector.connection_config_revision,
    )

    assert outcome.evidence.status == "failed"
    stored_success = outcome.evidence.last_successful_at
    assert stored_success is not None
    if stored_success.tzinfo is None:
        stored_success = stored_success.replace(tzinfo=UTC)
    assert stored_success == prior
    assert outcome.evidence.last_failed_at is not None
    assert outcome.evidence.request_count == 1
    assert outcome.evidence.error_code == (
        "google_not_found"
        if error_code == GoogleWorkspaceErrorCode.GOOGLE_SUBJECT_NOT_FOUND
        else error_code.value
    )
    message = (outcome.evidence.result_message or "").lower()
    assert "token" not in message
    assert "private key" not in message
    assert client.closed is True


def test_rejects_access_lifecycle_revision_concurrency_and_unsupported_before_client(
    db_session: Session,
) -> None:
    actor, customer, _, connector = create_context(db_session)
    client = FakeClient({})
    factory = FakeFactory(client)
    service = WorkspaceTenantDiagnostics(db_session, factory)

    with pytest.raises(DiagnosticError) as unsupported:
        service.verify(
            actor=actor,
            tenant_id=connector.id,
            capability_id="gmail.delegation.read",
            expected_config_revision=connector.connection_config_revision,
        )
    assert unsupported.value.code == "diagnostic_verification_unsupported"

    with pytest.raises(DiagnosticError) as stale:
        service.verify(
            actor=actor,
            tenant_id=connector.id,
            capability_id="directory.users.read",
            expected_config_revision=connector.connection_config_revision + 1,
        )
    assert stale.value.code == "stale_connector_revision"

    connector.lifecycle_state = "disabled"
    db_session.commit()
    with pytest.raises(DiagnosticError) as disabled:
        service.verify(
            actor=actor,
            tenant_id=connector.id,
            capability_id="directory.users.read",
            expected_config_revision=connector.connection_config_revision,
        )
    assert disabled.value.code == "tenant_lifecycle_blocked"

    connector.lifecycle_state = "active"
    customer.status = "inactive"
    db_session.commit()
    with pytest.raises(DiagnosticError) as inactive:
        service.verify(
            actor=actor,
            tenant_id=connector.id,
            capability_id="directory.users.read",
            expected_config_revision=connector.connection_config_revision,
        )
    assert inactive.value.code == "customer_inactive"
    assert factory.calls == []


def test_unauthorized_actor_and_existing_run_never_construct_client(db_session: Session) -> None:
    actor, customer, _, connector = create_context(db_session)
    viewer = User(
        email=f"viewer-{uuid4().hex}@example.invalid",
        full_name="Diagnostic Viewer",
        hashed_password=hash_password("ViewerPassword123!"),
        role="customer_user",
    )
    db_session.add(viewer)
    db_session.flush()
    db_session.add(
        CustomerMembership(
            user_id=viewer.id,
            customer_id=customer.id,
            role="customer_viewer",
            is_active=True,
        )
    )
    db_session.commit()
    factory = FakeFactory(FakeClient({}))
    service = WorkspaceTenantDiagnostics(db_session, factory)

    with pytest.raises(DiagnosticError) as denied:
        service.verify(
            actor=viewer,
            tenant_id=connector.id,
            capability_id="directory.users.read",
            expected_config_revision=connector.connection_config_revision,
        )
    assert denied.value.code == "workspace_tenant_not_found"

    db_session.add(
        GoogleWorkspaceCapabilityEvidence(
            connector_config_id=connector.id,
            capability_key="directory.users.read",
            config_revision=connector.connection_config_revision,
            active_run_id=uuid4(),
            verification_started_at=datetime.now(UTC),
        )
    )
    db_session.commit()
    with pytest.raises(DiagnosticError) as running:
        service.verify(
            actor=actor,
            tenant_id=connector.id,
            capability_id="directory.users.read",
            expected_config_revision=connector.connection_config_revision,
        )
    assert running.value.code == "diagnostic_already_running"
    assert factory.calls == []


def test_tenant_mismatch_fails_and_stale_completion_is_discarded(db_session: Session) -> None:
    actor, _, _, connector = create_context(db_session)
    mismatch_client = FakeClient(
        {
            "id": "user-1",
            "primaryEmail": "admin@example.invalid",
            "customerId": "C-other",
        }
    )
    mismatch = WorkspaceTenantDiagnostics(db_session, FakeFactory(mismatch_client)).verify(
        actor=actor,
        tenant_id=connector.id,
        capability_id="directory.users.read",
        expected_config_revision=connector.connection_config_revision,
    )
    assert mismatch.evidence.error_code == "google_tenant_mismatch"

    class RevisionChangingRequest(FakeRequest):
        def execute(self, *, num_retries: int) -> Any:
            connector.connection_config_revision += 1
            db_session.add(connector)
            db_session.commit()
            return super().execute(num_retries=num_retries)

    changing_client = FakeClient({"groups": []})
    resource = SimpleNamespace(
        list=lambda **_kwargs: RevisionChangingRequest({"groups": []})
    )
    changing_client.groups = lambda: resource  # type: ignore[method-assign]
    with pytest.raises(DiagnosticError) as stale:
        WorkspaceTenantDiagnostics(db_session, FakeFactory(changing_client)).verify(
            actor=actor,
            tenant_id=connector.id,
            capability_id="directory.groups.read",
            expected_config_revision=connector.connection_config_revision,
        )
    assert stale.value.code == "stale_connector_revision"


def test_connection_health_reflects_current_revision_evidence(db_session: Session) -> None:
    actor, _, _, connector = create_context(db_session)
    db_session.add(
        GoogleWorkspaceCapabilityEvidence(
            connector_config_id=connector.id,
            capability_key="directory.users.read",
            config_revision=connector.connection_config_revision,
            status="verified",
            checked_at=datetime.now(UTC),
        )
    )
    db_session.commit()
    failed_client = FakeClient(
        {}, GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN)
    )
    WorkspaceTenantDiagnostics(db_session, FakeFactory(failed_client)).verify(
        actor=actor,
        tenant_id=connector.id,
        capability_id="directory.groups.read",
        expected_config_revision=connector.connection_config_revision,
    )
    db_session.refresh(connector)
    assert connector.connection_health == "degraded"

    successful_client = FakeClient({"groups": []})
    WorkspaceTenantDiagnostics(db_session, FakeFactory(successful_client)).verify(
        actor=actor,
        tenant_id=connector.id,
        capability_id="directory.groups.read",
        expected_config_revision=connector.connection_config_revision,
    )
    db_session.refresh(connector)
    assert connector.connection_health == "healthy"
