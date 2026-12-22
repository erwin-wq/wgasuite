"""LIC-001.2 guarded license assign/reassign/remove. Google clients are mocked; no live calls."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError
from httplib2 import Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.api.deps import get_current_session_binding
from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import (
    LICENSING_SCOPE,
    CredentialProviderRegistry,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.main import app
from app.models import (
    AuditEvent,
    ConnectorConfig,
    CustomerMembership,
    GoogleWorkspaceLicenseChangeConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_license_changes import (
    TYPED_ACKNOWLEDGEMENT,
    WRITABLE_SKUS,
    GoogleWorkspaceLicenseChangeService,
    LicenseChangeAmbiguousError,
    LicenseChangePreview,
    writable_catalogue,
)
from app.services.google_workspace_licensing import CATALOGUE_BY_PRODUCT_ID
from app.services.google_workspace_mutation_safety import (
    BoundedReconciliationWindow,
    issue_confirmation,
    reject_pending_confirmation,
    set_confirmation_status,
    transition_confirmation_status,
)
from app.services.google_workspace_user_lifecycle import EXECUTION_LEASE
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult
from tests.conftest import DEMO_PASSWORD
from tests.test_customer_data_scoping import (
    add_membership,
    add_user,
    create_customer,
    create_organization,
    login_headers,
)
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_foundation import (
    FakeBaseCredentials,
    InMemoryCredentialProvider,
    create_tenant_data,
)

TARGET_ID = "100000000000000000001"
ADMIN_ID = "100000000000000000009"
TARGET_EMAIL = "synthetic.license.user@example.com"
SESSION = "session-binding"
OTHER_SESSION = "other-session-binding"
PRODUCT = "Google-Apps"
STARTER = "1010020027"
STANDARD = "1010020028"
PRODUCT_SKUS = [sku.sku_id for sku in CATALOGUE_BY_PRODUCT_ID[PRODUCT].skus]


def http_error(status: int, reason: str | None = None) -> HttpError:
    content = json.dumps({"error": {"errors": [{"reason": reason}]}}).encode() if reason else b"{}"
    return HttpError(Response({"status": str(status)}), content)


def identity(
    email: str, user_id: str, *, super_admin: bool = False, delegated: bool = False
) -> GoogleWorkspaceUserLookupResult:
    return GoogleWorkspaceUserLookupResult(
        id=user_id,
        customer_id="C0synthetic",
        full_name="Synthetic License User",
        primary_email=email,
        aliases=[],
        non_editable_aliases=[],
        suspended=False,
        archived=False,
        org_unit_path="/",
        is_mailbox_setup=True,
        matched_by="id",
        is_super_admin=super_admin,
        is_delegated_admin=delegated,
        is_guest_user=False,
    )


class FakeLookup:
    def __init__(self) -> None:
        self.admin = identity("admin@example.com", ADMIN_ID, super_admin=True)
        self.target = identity(TARGET_EMAIL, TARGET_ID)

    def lookup_by_id(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        if kwargs["user_id"] == self.admin.id:
            return self.admin
        assert kwargs["user_id"] == self.target.id
        return self.target

    def lookup(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        assert kwargs["email"].casefold() == self.admin.primary_email
        return self.admin


class FakeRequest:
    def __init__(self, client: FakeLicensingClient, call: dict[str, Any], response: Any) -> None:
        self.client = client
        self.call = call
        self.response = response

    def execute(self, **kwargs: Any) -> Any:
        self.call["execute_kwargs"] = kwargs
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class FakeLicenseAssignments:
    def __init__(self, client: FakeLicensingClient) -> None:
        self.client = client

    def _record(self, method: str, kwargs: dict[str, Any], response: Any) -> FakeRequest:
        call = {"method": method, "kwargs": kwargs}
        self.client.calls.append(call)
        return FakeRequest(self.client, call, response)

    def get(self, **kwargs: Any) -> FakeRequest:
        state = self.client.state
        key = (kwargs["productId"], kwargs["skuId"])
        if self.client.get_error is not None:
            response: Any = self.client.get_error
        elif key in state.errors:
            response = state.errors[key]
        elif key in state.held:
            response = {
                "productId": kwargs["productId"],
                "skuId": kwargs["skuId"],
                "userId": kwargs["userId"].upper(),
            }
        else:
            response = http_error(404)
        return self._record("get", kwargs, response)

    def insert(self, **kwargs: Any) -> FakeRequest:
        return self._record("insert", kwargs, self.client.write_response)

    def patch(self, **kwargs: Any) -> FakeRequest:
        return self._record("patch", kwargs, self.client.write_response)

    def delete(self, **kwargs: Any) -> FakeRequest:
        return self._record("delete", kwargs, self.client.write_response)


@dataclass
class LicenseState:
    held: set[tuple[str, str]]
    errors: dict[tuple[str, str], Exception] = field(default_factory=dict)


class FakeBatch:
    """Mimics googleapiclient BatchHttpRequest: one callback per item, in request order."""

    def __init__(self, client: FakeLicensingClient, callback: Any) -> None:
        self.client = client
        self.callback = callback
        self.items: list[tuple[str, FakeRequest]] = []

    def add(
        self, request: FakeRequest, callback: Any = None, request_id: str | None = None
    ) -> None:
        assert callback is None and request_id is not None
        self.items.append((request_id, request))

    def execute(self, http: Any = None) -> None:
        self.client.batch_executions += 1
        if self.client.batch_error is not None:
            raise self.client.batch_error
        for request_id, request in self.items:
            if request_id in self.client.drop_request_ids:
                continue
            request.call["batched"] = True
            if isinstance(request.response, Exception):
                self.callback(request_id, None, request.response)
            else:
                self.callback(request_id, request.response, None)


class FakeLicensingClient:
    def __init__(self, state: LicenseState, write_response: Any = None) -> None:
        self.state = state
        self.write_response = write_response
        self.get_error: Exception | None = None
        self.calls: list[dict[str, Any]] = []
        self.closed = False
        self.batch_executions = 0
        self.batch_error: Exception | None = None
        self.drop_request_ids: set[str] = set()

    def new_batch_http_request(self, callback: Any = None) -> FakeBatch:
        return FakeBatch(self, callback)

    def licenseAssignments(self) -> FakeLicenseAssignments:  # noqa: N802 - Google client
        return FakeLicenseAssignments(self)

    def close(self) -> None:
        self.closed = True


class FakeFactory:
    def __init__(self, state: LicenseState) -> None:
        self.state = state
        self.write_response: Any = None
        self.read_calls: list[dict[str, Any]] = []
        self.write_factory_calls: list[dict[str, Any]] = []
        self.clients: list[FakeLicensingClient] = []
        self.get_error: Exception | None = None
        self.batch_error: Exception | None = None
        self.drop_request_ids: set[str] = set()

    def for_licensing_reads(self, **kwargs: Any) -> FakeLicensingClient:
        self.read_calls.append(kwargs)
        client = FakeLicensingClient(self.state)
        client.get_error = self.get_error
        client.batch_error = self.batch_error
        client.drop_request_ids = self.drop_request_ids
        self.clients.append(client)
        return client

    def for_licensing_writes(self, **kwargs: Any) -> FakeLicensingClient:
        self.write_factory_calls.append(kwargs)
        client = FakeLicensingClient(self.state, self.write_response)
        self.clients.append(client)
        return client

    def write_calls(self) -> list[dict[str, Any]]:
        return [
            call
            for client in self.clients
            for call in client.calls
            if call["method"] in {"insert", "patch", "delete"}
        ]

    def get_calls(self) -> list[dict[str, Any]]:
        return [call for client in self.clients for call in client.calls if call["method"] == "get"]


@dataclass
class Setup:
    service: GoogleWorkspaceLicenseChangeService
    factory: FakeFactory
    lookup: FakeLookup
    state: LicenseState
    actor: Any
    organization: Any
    connector: ConnectorConfig


def setup_service(db: Session, held: set[tuple[str, str]] | None = None) -> Setup:
    connector, actor = create_connector(db)
    connector.service_account_email = "svc@project.iam.gserviceaccount.com"
    db.commit()
    state = LicenseState(held=set(held or set()))
    factory = FakeFactory(state)
    lookup = FakeLookup()
    service = GoogleWorkspaceLicenseChangeService(
        db,
        factory,  # type: ignore[arg-type]
        lookup,  # type: ignore[arg-type]
        SimpleNamespace(
            google_workspace_recovery_lockdown=False,
            workspace_tenant_removal_reauthentication_minutes=5,
        ),  # type: ignore[arg-type]
        reconciliation_window=lambda: BoundedReconciliationWindow(
            poll_delays=(0.0, 0.5), sleeper=lambda _seconds: None
        ),
    )
    return Setup(service, factory, lookup, state, actor, connector.organization, connector)


def intent(operation: str, sku: str = STARTER, new_sku: str | None = None) -> dict[str, Any]:
    return {"operation": operation, "product_id": PRODUCT, "sku_id": sku, "new_sku_id": new_sku}


def reauthenticate(setup: Setup, values: dict[str, Any], *, session: str = SESSION) -> str:
    return setup.service.reauthenticate(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id=TARGET_ID,
        password=DEMO_PASSWORD,
        session_binding=session,
        **values,
    ).reauthentication_token


def preview(
    setup: Setup, values: dict[str, Any], *, session: str = SESSION
) -> LicenseChangePreview:
    token = (
        reauthenticate(setup, values, session=session)
        if values["operation"] != "license_assign"
        else None
    )
    return setup.service.preview(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id=TARGET_ID,
        impact_acknowledged=True,
        reauthentication_token=token,
        session_binding=session,
        **values,
    )


def execute(
    setup: Setup,
    result: LicenseChangePreview,
    values: dict[str, Any],
    *,
    session: str = SESSION,
    typed: str | None = None,
) -> Any:
    return setup.service.execute(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=result.confirmation_token,
        typed_confirmation=typed if typed is not None else result.typed_confirmation,
        impact_acknowledged=True,
        session_binding=session,
        **values,
    )


def confirmation(db: Session) -> GoogleWorkspaceLicenseChangeConfirmation:
    return db.scalars(select(GoogleWorkspaceLicenseChangeConfirmation)).one()


# --- catalogue -----------------------------------------------------------------------------


def test_writable_skus_are_a_reviewed_subset_of_the_read_catalogue() -> None:
    for product_id, sku_ids in WRITABLE_SKUS.items():
        catalogued = {sku.sku_id for sku in CATALOGUE_BY_PRODUCT_ID[product_id].skus}
        assert sku_ids <= catalogued
    # Archived-user, education and Gemini products stay read-only until reviewed.
    for product_id in ("101034", "101031", "101037", "101047", "101068"):
        assert product_id not in WRITABLE_SKUS
    assert "Google-Apps-Unlimited" not in WRITABLE_SKUS["Google-Apps"]
    products = writable_catalogue()
    assert products[0].product_id == "Google-Apps"
    assert sum(len(product.skus) for product in products) == sum(
        len(value) for value in WRITABLE_SKUS.values()
    )


# --- assign --------------------------------------------------------------------------------


def test_assign_preview_is_digest_only_bound_and_reads_only_the_product(
    db_session: Session,
) -> None:
    setup = setup_service(db_session)

    result = preview(setup, intent("license_assign"))

    row = confirmation(db_session)
    persisted = " ".join(str(value) for value in vars(row).values())
    assert result.confirmation_token not in persisted
    assert row.status == "pending"
    assert row.operation == "license_assign"
    assert (row.product_id, row.sku_id, row.new_sku_id) == (PRODUCT, STARTER, None)
    assert row.session_binding_digest == SESSION
    assert row.connector_config_id == setup.connector.id
    assert row.connector_config_revision == setup.connector.connection_config_revision
    assert row.target_google_id == TARGET_ID
    assert row.expected_primary_email == TARGET_EMAIL
    assert row.reauthentication_grant_id is None
    assert result.typed_confirmation is None
    assert result.requires_reauthentication is False
    assert result.current_sku_ids == []
    assert "billing" in " ".join(result.impact_warnings).casefold()
    assert setup.factory.write_factory_calls == []
    gets = setup.factory.get_calls()
    assert [call["kwargs"]["skuId"] for call in gets] == PRODUCT_SKUS
    assert all(call["kwargs"]["productId"] == PRODUCT for call in gets)
    # The state read is one License Manager batch (no per-request retries), not a get per SKU.
    assert all(call.get("batched") is True for call in gets)
    assert all(client.batch_executions <= 1 for client in setup.factory.clients)
    assert setup.factory.read_calls[0]["scopes"] == (LICENSING_SCOPE,)


def test_assign_sends_exactly_one_no_retry_insert_and_rejects_replay(
    db_session: Session,
) -> None:
    setup = setup_service(db_session)
    values = intent("license_assign")
    result = preview(setup, values)
    setup.factory.write_response = {"productId": PRODUCT, "skuId": STARTER, "userId": TARGET_EMAIL}

    outcome = execute(setup, result, values)

    assert outcome.outcome == "assigned"
    assert setup.factory.write_factory_calls[0]["scopes"] == (LICENSING_SCOPE,)
    assert setup.factory.write_calls() == [
        {
            "method": "insert",
            "kwargs": {"productId": PRODUCT, "skuId": STARTER, "body": {"userId": TARGET_EMAIL}},
            "execute_kwargs": {"num_retries": 0},
        }
    ]
    assert all(client.closed for client in setup.factory.clients)
    assert confirmation(db_session).status == "succeeded"
    with pytest.raises(GoogleWorkspaceError) as replay:
        execute(setup, result, values)
    assert replay.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_USED
    assert len(setup.factory.write_calls()) == 1


def test_assign_refused_when_user_already_holds_the_product(db_session: Session) -> None:
    setup = setup_service(db_session, {(PRODUCT, STANDARD)})

    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, intent("license_assign"))

    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_ALREADY_ASSIGNED
    assert db_session.scalars(select(GoogleWorkspaceLicenseChangeConfirmation)).all() == []


def test_assign_to_super_admin_is_allowed_but_remove_is_protected(db_session: Session) -> None:
    setup = setup_service(db_session, {(PRODUCT, STARTER)})
    setup.lookup.target = replace(setup.lookup.target, is_super_admin=True)

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup, intent("license_remove"))
    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_TARGET_PROTECTED
    assert db_session.query(WorkspaceTenantReauthenticationGrant).count() == 0

    setup.state.held.clear()
    assert preview(setup, intent("license_assign", sku=STANDARD)).operation == "license_assign"


@pytest.mark.parametrize(
    "google_error, expected",
    [
        (http_error(412), GoogleWorkspaceErrorCode.LICENSE_SEATS_UNAVAILABLE),
        (http_error(400, "limitExceeded"), GoogleWorkspaceErrorCode.LICENSE_SEATS_UNAVAILABLE),
        (http_error(400), GoogleWorkspaceErrorCode.LICENSE_CHANGE_REJECTED),
        (http_error(409), GoogleWorkspaceErrorCode.LICENSE_ALREADY_ASSIGNED),
        (http_error(404), GoogleWorkspaceErrorCode.LICENSE_PRODUCT_NOT_AVAILABLE),
        (
            http_error(403, "insufficientPermissions"),
            GoogleWorkspaceErrorCode.LICENSING_SCOPE_NOT_GRANTED,
        ),
        (
            RefreshError("denied", {"error": "unauthorized_client"}),
            GoogleWorkspaceErrorCode.LICENSING_SCOPE_NOT_GRANTED,
        ),
        (http_error(403), GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN),
        (http_error(429), GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED),
    ],
)
def test_definitive_write_rejections_fail_without_retry(
    db_session: Session, google_error: Exception, expected: GoogleWorkspaceErrorCode
) -> None:
    setup = setup_service(db_session)
    values = intent("license_assign")
    result = preview(setup, values)
    setup.factory.write_response = google_error

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, result, values)

    assert raised.value.code == expected
    assert not isinstance(raised.value, LicenseChangeAmbiguousError)
    assert len(setup.factory.write_calls()) == 1
    assert confirmation(db_session).status == "failed"


@pytest.mark.parametrize(
    "google_error",
    [TimeoutError("timed out"), ConnectionResetError("reset"), http_error(503)],
)
def test_ambiguous_write_is_unknown_with_correlation_and_never_retried(
    db_session: Session, google_error: Exception
) -> None:
    setup = setup_service(db_session)
    values = intent("license_assign")
    result = preview(setup, values)
    setup.factory.write_response = google_error

    with pytest.raises(LicenseChangeAmbiguousError) as raised:
        execute(setup, result, values)

    row = confirmation(db_session)
    assert raised.value.correlation_id == str(row.id)
    assert row.status == "unknown"
    assert len(setup.factory.write_calls()) == 1


def test_unverifiable_write_response_is_unknown(db_session: Session) -> None:
    setup = setup_service(db_session)
    values = intent("license_assign")
    result = preview(setup, values)
    setup.factory.write_response = {"productId": PRODUCT, "skuId": STANDARD}

    with pytest.raises(LicenseChangeAmbiguousError):
        execute(setup, result, values)

    assert confirmation(db_session).status == "unknown"


# --- remove and reassign -------------------------------------------------------------------


def test_remove_requires_purpose_bound_reauthentication(db_session: Session) -> None:
    setup = setup_service(db_session, {(PRODUCT, STARTER)})
    values = intent("license_remove")

    with pytest.raises(GoogleWorkspaceError) as missing:
        setup.service.preview(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id=TARGET_ID,
            impact_acknowledged=True,
            reauthentication_token=None,
            session_binding=SESSION,
            **values,
        )
    assert missing.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_REAUTHENTICATION_REQUIRED

    with pytest.raises(GoogleWorkspaceError) as wrong_password:
        setup.service.reauthenticate(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id=TARGET_ID,
            password="not-the-password",
            session_binding=SESSION,
            **values,
        )
    assert (
        wrong_password.value.code
        == GoogleWorkspaceErrorCode.LICENSE_CHANGE_REAUTHENTICATION_FAILED
    )

    # A grant for another SKU, another session or the reassign purpose is never accepted.
    for grant_values, session in (
        (intent("license_remove", sku=STANDARD), SESSION),
        (intent("license_remove"), OTHER_SESSION),
        (intent("license_reassign", new_sku=STANDARD), SESSION),
    ):
        token = reauthenticate(setup, grant_values, session=session)
        with pytest.raises(GoogleWorkspaceError) as raised:
            setup.service.preview(
                actor=setup.actor,
                organization_id=setup.organization.id,
                target_google_id=TARGET_ID,
                impact_acknowledged=True,
                reauthentication_token=token,
                session_binding=SESSION,
                **values,
            )
        assert (
            raised.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_REAUTHENTICATION_REQUIRED
        )
    assert db_session.scalars(select(GoogleWorkspaceLicenseChangeConfirmation)).all() == []


def test_assign_rejects_a_reauthentication_token_and_reauth_rejects_assign(
    db_session: Session,
) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup, intent("license_assign"))
    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_INPUT_INVALID


def test_remove_needs_typed_confirmation_and_sends_one_delete(db_session: Session) -> None:
    setup = setup_service(db_session, {(PRODUCT, STARTER)})
    values = intent("license_remove")
    result = preview(setup, values)
    grant = db_session.query(WorkspaceTenantReauthenticationGrant).one()
    row = confirmation(db_session)
    assert grant.purpose.startswith("google_workspace_license_remove:")
    assert grant.operation == "license_remove"
    assert grant.consumed_at is not None
    assert row.reauthentication_grant_id == grant.id
    assert result.typed_confirmation == f"REMOVE LICENSE {TARGET_EMAIL}"
    assert result.current_sku_ids == [STARTER]
    assert "Gmail" in " ".join(result.impact_warnings)
    assert DEMO_PASSWORD not in " ".join(str(value) for value in vars(row).values())

    with pytest.raises(GoogleWorkspaceError) as typed:
        execute(setup, result, values, typed="REMOVE LICENSE other@example.com")
    assert typed.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_TYPED_CONFIRMATION_INVALID
    assert setup.factory.write_calls() == []
    assert confirmation(db_session).status == "pending"

    outcome = execute(setup, result, values, typed=result.typed_confirmation.lower())

    assert outcome.outcome == "removed"
    assert setup.factory.write_calls() == [
        {
            "method": "delete",
            "kwargs": {"productId": PRODUCT, "skuId": STARTER, "userId": TARGET_EMAIL},
            "execute_kwargs": {"num_retries": 0},
        }
    ]
    assert confirmation(db_session).status == "succeeded"


def test_reassign_sends_one_patch_to_the_new_sku(db_session: Session) -> None:
    setup = setup_service(db_session, {(PRODUCT, STARTER)})
    values = intent("license_reassign", new_sku=STANDARD)
    result = preview(setup, values)
    setup.factory.write_response = {"productId": PRODUCT, "skuId": STANDARD, "userId": TARGET_EMAIL}

    assert result.typed_confirmation == f"CHANGE LICENSE {TARGET_EMAIL}"
    assert result.new_sku_name == "Google Workspace Business Standard"
    outcome = execute(setup, result, values)

    assert outcome.outcome == "reassigned"
    assert setup.factory.write_calls() == [
        {
            "method": "patch",
            "kwargs": {
                "productId": PRODUCT,
                "skuId": STARTER,
                "userId": TARGET_EMAIL,
                "body": {"skuId": STANDARD},
            },
            "execute_kwargs": {"num_retries": 0},
        }
    ]


def test_remove_of_unheld_license_and_missing_assignment_on_write(db_session: Session) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, intent("license_remove"))
    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_ASSIGNMENT_NOT_FOUND

    setup.state.held.add((PRODUCT, STARTER))
    values = intent("license_remove")
    result = preview(setup, values)
    setup.factory.write_response = http_error(404)
    with pytest.raises(GoogleWorkspaceError) as write:
        execute(setup, result, values)
    assert write.value.code == GoogleWorkspaceErrorCode.LICENSE_ASSIGNMENT_NOT_FOUND
    assert confirmation(db_session).status == "failed"


# --- input validation and protection --------------------------------------------------------


@pytest.mark.parametrize(
    "values, expected",
    [
        (
            {**intent("license_assign"), "product_id": "Unknown-Product"},
            GoogleWorkspaceErrorCode.LICENSING_PRODUCT_UNSUPPORTED,
        ),
        (
            {**intent("license_assign"), "product_id": "101034", "sku_id": "1010340004"},
            GoogleWorkspaceErrorCode.LICENSE_SKU_NOT_WRITABLE,
        ),
        (
            intent("license_assign", sku="Google-Apps-Unlimited"),
            GoogleWorkspaceErrorCode.LICENSE_SKU_NOT_WRITABLE,
        ),
        (intent("license_reassign"), GoogleWorkspaceErrorCode.LICENSE_CHANGE_INPUT_INVALID),
        (
            intent("license_reassign", new_sku=STARTER),
            GoogleWorkspaceErrorCode.LICENSE_CHANGE_INPUT_INVALID,
        ),
        (
            intent("license_remove", new_sku=STANDARD),
            GoogleWorkspaceErrorCode.LICENSE_CHANGE_INPUT_INVALID,
        ),
        (
            {**intent("license_assign"), "operation": "license_sync"},
            GoogleWorkspaceErrorCode.LICENSE_CHANGE_INPUT_INVALID,
        ),
    ],
)
def test_invalid_intents_are_refused_before_google(
    db_session: Session, values: dict[str, Any], expected: GoogleWorkspaceErrorCode
) -> None:
    setup = setup_service(db_session)

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.preview(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id=TARGET_ID,
            impact_acknowledged=True,
            reauthentication_token=None,
            session_binding=SESSION,
            **values,
        )

    assert raised.value.code == expected
    assert setup.factory.read_calls == []


def test_impact_acknowledgement_is_required(db_session: Session) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.preview(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id=TARGET_ID,
            impact_acknowledged=False,
            reauthentication_token=None,
            session_binding=SESSION,
            **intent("license_assign"),
        )
    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_INPUT_INVALID


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (
            lambda lookup, _connector, _actor: setattr(
                lookup, "target", replace(lookup.target, aliases=["admin@example.com"])
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        ),
        (
            lambda lookup, _connector, actor: setattr(
                lookup, "target", replace(lookup.target, aliases=[actor.email])
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_SELF_PROTECTED,
        ),
        (
            lambda lookup, connector, _actor: setattr(
                lookup,
                "target",
                replace(lookup.target, primary_email=connector.service_account_email),
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED,
        ),
        (
            lambda lookup, _connector, _actor: setattr(
                lookup, "target", replace(lookup.target, is_guest_user=True)
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED,
        ),
        (
            lambda lookup, _connector, _actor: setattr(
                lookup, "target", replace(lookup.target, archived=True)
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED,
        ),
        (
            lambda lookup, _connector, _actor: setattr(
                lookup, "target", replace(lookup.target, deletion_time=datetime.now(UTC))
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_DELETED,
        ),
        (
            lambda lookup, _connector, _actor: setattr(
                lookup, "target", replace(lookup.target, customer_id="C0other")
            ),
            GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
        ),
    ],
    ids=[
        "delegated-subject",
        "acting-admin",
        "service-identity",
        "guest",
        "archived",
        "deleted",
        "cross-tenant",
    ],
)
def test_protected_targets_are_refused_for_every_operation(
    db_session: Session, mutate: Any, expected: GoogleWorkspaceErrorCode
) -> None:
    setup = setup_service(db_session)
    mutate(setup.lookup, setup.connector, setup.actor)

    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, intent("license_assign"))

    assert raised.value.code == expected
    assert setup.factory.read_calls == []


def test_delegated_subject_by_immutable_id_is_protected(db_session: Session) -> None:
    setup = setup_service(db_session)
    setup.lookup.target = replace(setup.lookup.target, id=ADMIN_ID)
    setup.lookup.admin = replace(setup.lookup.admin, id=ADMIN_ID)
    setup.service.user_lookup.lookup_by_id = (  # type: ignore[method-assign]
        lambda **_kwargs: setup.lookup.target
    )
    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, intent("license_assign"))
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED


def test_unavailable_product_read_fails_closed(db_session: Session) -> None:
    setup = setup_service(db_session)
    setup.factory.get_error = http_error(400)
    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, intent("license_assign"))
    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_PRODUCT_NOT_AVAILABLE


def test_first_sku_forbidden_means_product_not_available(db_session: Session) -> None:
    setup = setup_service(db_session)
    setup.state.errors[(PRODUCT, PRODUCT_SKUS[0])] = http_error(403, "forbidden")
    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, intent("license_assign"))
    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_PRODUCT_NOT_AVAILABLE


def test_later_sku_400_is_not_held_and_the_change_proceeds(db_session: Session) -> None:
    """A Business tenant gets 400 for legacy/education SKUs of Google-Apps: not held."""

    setup = setup_service(db_session, held={(PRODUCT, STARTER)})
    later = [sku for sku in PRODUCT_SKUS[1:] if sku not in {STARTER, STANDARD}]
    for sku in later[:3]:
        setup.state.errors[(PRODUCT, sku)] = http_error(400, "invalid")
    values = intent("license_reassign", STARTER, STANDARD)
    result = preview(setup, values)
    setup.factory.write_response = {"productId": PRODUCT, "skuId": STANDARD, "userId": TARGET_EMAIL}

    execute(setup, result, values)

    assert [call["method"] for call in setup.factory.write_calls()] == ["patch"]
    assert confirmation(db_session).status == "succeeded"


def test_later_sku_403_fails_closed_as_incomplete(db_session: Session) -> None:
    setup = setup_service(db_session, held={(PRODUCT, STARTER)})
    setup.state.errors[(PRODUCT, PRODUCT_SKUS[-1])] = http_error(403, "forbidden")
    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, intent("license_remove", STARTER))
    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_STATE_INCOMPLETE
    assert setup.factory.write_calls() == []


def test_state_read_over_budget_is_incomplete(db_session: Session) -> None:
    setup = setup_service(db_session)
    ticks = iter([0.0, *([100.0] * 50)])
    setup.service.monotonic = lambda: next(ticks)
    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, intent("license_assign"))
    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_STATE_INCOMPLETE


def test_state_read_is_one_batch_round_trip_for_the_whole_product(db_session: Session) -> None:
    setup = setup_service(db_session, held={(PRODUCT, STARTER)})
    preview(setup, intent("license_remove", STARTER))
    read_clients = [client for client in setup.factory.clients if client.calls]
    assert len(read_clients) == 1
    assert read_clients[0].batch_executions == 1
    assert sorted(call["kwargs"]["skuId"] for call in read_clients[0].calls) == sorted(PRODUCT_SKUS)


@pytest.mark.parametrize("status", [429, 500, 503])
def test_later_sku_transient_item_error_is_incomplete(db_session: Session, status: int) -> None:
    setup = setup_service(db_session)
    setup.state.errors[(PRODUCT, PRODUCT_SKUS[-1])] = http_error(status)
    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, intent("license_assign"))
    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_STATE_INCOMPLETE
    assert db_session.scalar(select(GoogleWorkspaceLicenseChangeConfirmation)) is None
    assert setup.factory.write_factory_calls == []


def test_later_sku_404_is_not_held(db_session: Session) -> None:
    setup = setup_service(db_session)
    setup.state.errors[(PRODUCT, PRODUCT_SKUS[-1])] = http_error(404)
    result = preview(setup, intent("license_assign"))
    assert result.confirmation_token


def test_missing_batch_item_fails_closed(db_session: Session) -> None:
    setup = setup_service(db_session)
    setup.factory.drop_request_ids = {"1"}
    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, intent("license_assign"))
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_API_ERROR
    assert db_session.scalar(select(GoogleWorkspaceLicenseChangeConfirmation)) is None


def test_batch_level_failure_fails_closed(db_session: Session) -> None:
    setup = setup_service(db_session)
    setup.factory.batch_error = http_error(503)
    with pytest.raises(GoogleWorkspaceError):
        preview(setup, intent("license_assign"))
    assert db_session.scalar(select(GoogleWorkspaceLicenseChangeConfirmation)) is None
    assert setup.factory.write_factory_calls == []


def test_incomplete_state_at_execute_refuses_without_write(db_session: Session) -> None:
    setup = setup_service(db_session, held={(PRODUCT, STARTER)})
    values = intent("license_remove", STARTER)
    result = preview(setup, values)
    setup.state.errors[(PRODUCT, PRODUCT_SKUS[-1])] = http_error(403, "forbidden")

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, result, values)

    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_STATE_INCOMPLETE
    assert setup.factory.write_calls() == []
    assert setup.factory.write_factory_calls == []
    # Never consumed: incomplete evidence is a transient read failure before the write.
    assert confirmation(db_session).status == "pending"


# --- bindings ------------------------------------------------------------------------------


def test_state_change_after_preview_rejects_without_write(db_session: Session) -> None:
    setup = setup_service(db_session)
    values = intent("license_assign")
    result = preview(setup, values)
    setup.state.held.add(("Google-Apps", STANDARD))

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, result, values)

    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_STATE_CHANGED
    assert setup.factory.write_calls() == []
    assert setup.factory.write_factory_calls == []
    assert confirmation(db_session).status == "rejected"


def test_duplicate_execute_never_overwrites_a_consumed_confirmation(
    db_session: Session,
) -> None:
    """Two executes read the row as pending; the first consumes it and ends unknown. The
    second's fingerprint check then fails, and its rejection must not overwrite unknown."""

    setup = setup_service(db_session)
    values = intent("license_assign")
    result = preview(setup, values)
    row_id = confirmation(db_session).id
    original_read = setup.service._read_product_state

    def concurrent_first_execute(*args: Any, **kwargs: Any) -> tuple[str, ...]:
        db_session.execute(
            update(GoogleWorkspaceLicenseChangeConfirmation)
            .where(GoogleWorkspaceLicenseChangeConfirmation.id == row_id)
            .values(status="unknown")
        )
        db_session.commit()
        setup.state.held.add((PRODUCT, STARTER))
        return original_read(*args, **kwargs)

    setup.service._read_product_state = concurrent_first_execute  # type: ignore[method-assign]
    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, result, values)

    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_STATE_CHANGED
    assert setup.factory.write_calls() == []
    db_session.expire_all()
    assert confirmation(db_session).status == "unknown"


@pytest.mark.parametrize("status", ["executing", "unknown", "succeeded", "failed"])
def test_kernel_rejection_only_applies_to_pending_rows(db_session: Session, status: str) -> None:
    setup = setup_service(db_session)
    preview(setup, intent("license_assign"))
    row = confirmation(db_session)
    row.status = status
    db_session.commit()
    digest = row.token_digest

    applied = reject_pending_confirmation(
        db_session,
        GoogleWorkspaceLicenseChangeConfirmation,
        row.id,
        "rejected",
        token_digest=digest,
    )
    set_confirmation_status(
        db_session,
        GoogleWorkspaceLicenseChangeConfirmation,
        row.id,
        "expired",
        token_digest=digest,
    )

    assert applied is False
    db_session.expire_all()
    assert confirmation(db_session).status == status


def test_kernel_conditional_transition_applies_from_expected_status(db_session: Session) -> None:
    setup = setup_service(db_session)
    preview(setup, intent("license_assign"))
    row = confirmation(db_session)
    row_id, digest = row.id, row.token_digest

    assert reject_pending_confirmation(
        db_session,
        GoogleWorkspaceLicenseChangeConfirmation,
        row_id,
        "rejected",
        token_digest=digest,
    )
    assert not transition_confirmation_status(
        db_session,
        GoogleWorkspaceLicenseChangeConfirmation,
        row_id,
        token_digest=digest,
        expected=("executing",),
        status="succeeded",
    )
    db_session.expire_all()
    assert confirmation(db_session).status == "rejected"


def test_session_change_rejects_before_any_google_client(db_session: Session) -> None:
    setup = setup_service(db_session)
    values = intent("license_assign")
    result = preview(setup, values)
    reads_before = len(setup.factory.read_calls)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, result, values, session=OTHER_SESSION)

    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_STATE_CHANGED
    assert len(setup.factory.read_calls) == reads_before
    assert setup.factory.write_calls() == []
    assert confirmation(db_session).status == "rejected"


def test_connector_revision_change_rejects_before_any_google_client(db_session: Session) -> None:
    setup = setup_service(db_session, {(PRODUCT, STARTER)})
    values = intent("license_remove")
    result = preview(setup, values)
    setup.connector.connection_config_revision += 1
    db_session.commit()
    reads_before = len(setup.factory.read_calls)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, result, values)

    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_STATE_CHANGED
    assert len(setup.factory.read_calls) == reads_before
    assert setup.factory.write_calls() == []


def test_intent_mismatch_and_expiry_never_write(db_session: Session) -> None:
    setup = setup_service(db_session)
    values = intent("license_assign")
    result = preview(setup, values)

    with pytest.raises(GoogleWorkspaceError) as mismatch:
        execute(setup, result, intent("license_assign", sku=STANDARD))
    assert mismatch.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_INVALID

    row = confirmation(db_session)
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as expired:
        execute(setup, result, values)
    assert expired.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_EXPIRED
    assert confirmation(db_session).status == "expired"
    assert setup.factory.write_calls() == []


def test_unresolved_change_blocks_a_new_preview(db_session: Session) -> None:
    setup = setup_service(db_session)
    values = intent("license_assign")
    result = preview(setup, values)
    setup.factory.write_response = TimeoutError("timed out")
    with pytest.raises(LicenseChangeAmbiguousError):
        execute(setup, result, values)

    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, values)

    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_UNRESOLVED


def test_pending_user_lifecycle_change_blocks_license_preview(db_session: Session) -> None:
    setup = setup_service(db_session)
    grant = issue_confirmation()
    db_session.add(
        GoogleWorkspaceUserUpdateConfirmation(
            organization_id=setup.organization.id,
            customer_id=setup.organization.customer_id,
            connector_config_id=setup.connector.id,
            connector_config_revision=setup.connector.connection_config_revision,
            actor_user_id=setup.actor.id,
            google_customer_id="C0synthetic",
            target_google_id=TARGET_ID,
            expected_primary_email=TARGET_EMAIL,
            operation="profile_update",
            changed_fields="[]",
            requested_changes_digest="0" * 64,
            state_fingerprint="0" * 64,
            token_digest=grant.token_digest,
            status="pending",
            expires_at=grant.expires_at,
        )
    )
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, intent("license_assign"))

    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_USED


# --- reconciliation ------------------------------------------------------------------------


def _unknown(setup: Setup, values: dict[str, Any]) -> LicenseChangePreview:
    result = preview(setup, values)
    setup.factory.write_response = TimeoutError("timed out")
    with pytest.raises(LicenseChangeAmbiguousError):
        execute(setup, result, values)
    return result


def test_reconcile_observes_applied_state_without_writing(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = _unknown(setup, intent("license_assign"))
    setup.state.held.add((PRODUCT, STARTER))

    outcome = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=result.confirmation_token,
    )

    assert outcome.status == "observed_applied_unattributed"
    assert outcome.resolved_by_original_actor is True
    assert confirmation(db_session).status == "reconciled"
    assert len(setup.factory.write_calls()) == 1


def test_reconcile_concludes_not_applied_after_the_window(db_session: Session) -> None:
    setup = setup_service(db_session, {(PRODUCT, STARTER)})
    result = _unknown(setup, intent("license_reassign", new_sku=STANDARD))

    outcome = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=result.confirmation_token,
    )

    assert outcome.status == "observed_not_applied"
    assert outcome.attempts == 2
    assert confirmation(db_session).status == "failed"
    assert len(setup.factory.write_calls()) == 1
    with pytest.raises(GoogleWorkspaceError) as again:
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=result.confirmation_token,
        )
    assert again.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_RECONCILIATION_NOT_AVAILABLE


def test_reconcile_without_observation_stays_unknown(db_session: Session) -> None:
    setup = setup_service(db_session, {(PRODUCT, STARTER)})
    result = _unknown(setup, intent("license_remove"))
    setup.factory.get_error = http_error(503)

    outcome = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=result.confirmation_token,
    )

    assert outcome.status == "unknown"
    assert confirmation(db_session).status == "unknown"


def test_resolve_unknown_by_another_customer_admin_with_one_read(db_session: Session) -> None:
    setup = setup_service(db_session, {(PRODUCT, STARTER)})
    _unknown(setup, intent("license_remove"))
    row = confirmation(db_session)
    other = add_user(db_session, "license-resolver@example.test")
    add_membership(db_session, other, str(setup.organization.customer_id), "customer_admin")
    setup.state.held.clear()

    with pytest.raises(GoogleWorkspaceError) as typed:
        setup.service.resolve_unknown(
            actor=other,
            organization_id=setup.organization.id,
            correlation_id=row.id,
            typed_acknowledgement="yes",
        )
    assert typed.value.code == GoogleWorkspaceErrorCode.LICENSE_CHANGE_RECONCILIATION_NOT_AVAILABLE

    gets_before = len(setup.factory.get_calls())
    outcome = setup.service.resolve_unknown(
        actor=other,
        organization_id=setup.organization.id,
        correlation_id=row.id,
        typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
    )

    assert outcome.status == "observed_applied_unattributed"
    assert outcome.resolved_by_original_actor is False
    assert len(setup.factory.get_calls()) == gets_before + 1
    assert confirmation(db_session).status == "reconciled"
    assert len(setup.factory.write_calls()) == 1


def test_resolve_unknown_handles_stale_executing_but_not_live_ones(db_session: Session) -> None:
    setup = setup_service(db_session)
    preview(setup, intent("license_assign"))
    row = confirmation(db_session)
    row.status = "executing"
    row.consumed_at = datetime.now(UTC)
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError):
        setup.service.resolve_unknown(
            actor=setup.actor,
            organization_id=setup.organization.id,
            correlation_id=row.id,
            typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
        )

    row.consumed_at = datetime.now(UTC) - EXECUTION_LEASE - timedelta(seconds=1)
    db_session.commit()
    outcome = setup.service.resolve_unknown(
        actor=setup.actor,
        organization_id=setup.organization.id,
        correlation_id=row.id,
        typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
    )
    assert outcome.previous_status == "executing"
    assert outcome.status == "observed_not_applied"
    assert confirmation(db_session).status == "failed"


def test_customer_user_cannot_use_the_service(db_session: Session) -> None:
    setup = setup_service(db_session)
    operator = add_user(db_session, "license-operator@example.test")
    add_membership(db_session, operator, str(setup.organization.customer_id), "customer_user")

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.preview(
            actor=operator,
            organization_id=setup.organization.id,
            target_google_id=TARGET_ID,
            impact_acknowledged=True,
            reauthentication_token=None,
            session_binding=SESSION,
            **intent("license_assign"),
        )
    assert raised.value.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED
    assert setup.factory.read_calls == []


# --- HTTP layer ----------------------------------------------------------------------------

BASE = "/api/v1/organizations/{org}/google-workspace/users/licenses/changes"


def test_preview_and_execute_endpoints_bind_the_bearer_session_and_audit_ids_only(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    setup = setup_service(db_session)
    setup.factory.write_response = {"productId": PRODUCT, "skuId": STARTER}
    body = {**intent("license_assign"), "target_google_id": TARGET_ID}
    headers = login_headers(client, setup.actor.email, DEMO_PASSWORD)

    with patch(
        "app.api.v1.license_changes.GoogleWorkspaceLicenseChangeService.from_settings",
        return_value=setup.service,
    ):
        previewed = client.post(
            BASE.format(org=setup.organization.id) + "/preview",
            json={**body, "impact_acknowledged": True},
            headers=headers,
        )
        assert previewed.status_code == 200, previewed.text
        assert previewed.headers["cache-control"] == "no-store, max-age=0"
        token = previewed.json()["confirmation_token"]
        # The same bearer token, but a different session binding (as after a new sign-in).
        app.dependency_overrides[get_current_session_binding] = lambda: OTHER_SESSION
        try:
            other_session = client.post(
                BASE.format(org=setup.organization.id) + "/execute",
                json={
                    **intent("license_assign"),
                    "confirmation_token": token,
                    "impact_acknowledged": True,
                },
                headers=headers,
            )
        finally:
            app.dependency_overrides.pop(get_current_session_binding, None)

    assert other_session.status_code == 409
    assert other_session.json()["detail"]["code"] == "license_change_state_changed"
    assert other_session.headers["cache-control"] == "no-store, max-age=0"
    assert setup.factory.write_calls() == []
    events = db_session.scalars(
        select(AuditEvent).where(AuditEvent.action.like("google_workspace.license_change.%"))
    ).all()
    assert {event.action for event in events} == {
        "google_workspace.license_change.previewed",
        "google_workspace.license_change.executed",
    }
    for event in events:
        assert token not in str(event.metadata_json)
        assert TARGET_EMAIL not in str(event.metadata_json)
        assert event.metadata_json["product_id"] == PRODUCT
    _ = auth_headers


def test_execute_endpoint_reports_ambiguous_outcome_with_correlation(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization = create_organization(client, auth_headers, None, "License Unknown Org")
    correlation = uuid4()

    def raise_ambiguous(self: Any, **kwargs: Any) -> None:
        raise LicenseChangeAmbiguousError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, correlation)

    fake = type("FakeService", (), {"execute": raise_ambiguous})()
    with patch(
        "app.api.v1.license_changes.GoogleWorkspaceLicenseChangeService.from_settings",
        return_value=fake,
    ):
        response = client.post(
            BASE.format(org=organization["id"]) + "/execute",
            json={
                **intent("license_remove"),
                "confirmation_token": "x" * 40,
                "typed_confirmation": f"REMOVE LICENSE {TARGET_EMAIL}",
                "impact_acknowledged": True,
            },
            headers=auth_headers,
        )

    assert response.status_code == 504
    assert response.json()["detail"]["reconciliation_available"] is True
    assert response.json()["detail"]["correlation_id"] == str(correlation)
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.license_change.executed")
    )
    assert event is not None and event.outcome == "unknown"
    assert event.metadata_json["correlation_id"] == str(correlation)


@pytest.mark.parametrize(
    "path, method, body",
    [
        ("/catalogue", "get", None),
        (
            "/reauthenticate",
            "post",
            {**intent("license_remove"), "target_google_id": TARGET_ID, "password": "x"},
        ),
        (
            "/preview",
            "post",
            {
                **intent("license_assign"),
                "target_google_id": TARGET_ID,
                "impact_acknowledged": True,
            },
        ),
        (
            "/execute",
            "post",
            {
                **intent("license_assign"),
                "confirmation_token": "x" * 40,
                "impact_acknowledged": True,
            },
        ),
        ("/reconcile", "post", {"confirmation_token": "x" * 40}),
        (
            "/resolve-unknown",
            "post",
            {"correlation_id": str(uuid4()), "typed_acknowledgement": TYPED_ACKNOWLEDGEMENT},
        ),
    ],
)
def test_license_change_endpoints_require_customer_admin(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
    path: str,
    method: str,
    body: dict[str, Any] | None,
) -> None:
    customer = create_customer(client, auth_headers, f"License RBAC {path.strip('/')}")
    organization = create_organization(client, auth_headers, customer["id"], "License RBAC")
    operator = add_user(db_session, f"license-operator{path.replace('/', '-')}@example.test")
    add_membership(db_session, operator, customer["id"], "customer_user")
    url = BASE.format(org=organization["id"]) + path
    if path == "/catalogue":
        url = (
            f"/api/v1/organizations/{organization['id']}"
            "/google-workspace/licenses/changes/catalogue"
        )

    with patch(
        "app.api.v1.license_changes.GoogleWorkspaceLicenseChangeService.from_settings"
    ) as from_settings:
        headers = login_headers(client, operator.email)
        response = (
            client.get(url, headers=headers)
            if method == "get"
            else client.post(url, json=body, headers=headers)
        )

    assert response.status_code == 403
    from_settings.assert_not_called()
    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.actor_user_id == operator.id, AuditEvent.outcome == "rejected"
        )
    )
    assert event is not None


def test_catalogue_endpoint_lists_only_writable_skus(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    organization = create_organization(client, auth_headers, None, "License Catalogue Org")
    response = client.get(
        f"/api/v1/organizations/{organization['id']}/google-workspace/licenses/changes/catalogue",
        headers=auth_headers,
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, max-age=0"
    products = response.json()["products"]
    assert {product["product_id"] for product in products} == set(WRITABLE_SKUS)


def test_reauthentication_validation_never_reflects_password(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    organization = create_organization(client, auth_headers, None, "License Validation Org")
    marker = "fictional-license-password-marker"
    response = client.post(
        BASE.format(org=organization["id"]) + "/reauthenticate",
        json={**intent("license_remove"), "target_google_id": TARGET_ID, "password": {"n": marker}},
        headers=auth_headers,
    )
    assert response.status_code == 422
    assert marker not in response.text


# --- write client factory ------------------------------------------------------------------


def test_write_client_factory_requires_customer_admin_not_operator(db_session: Session) -> None:
    organization, _, actor = create_tenant_data(db_session)
    builder_calls: list[tuple[tuple, dict]] = []

    def client_builder(*args: Any, **kwargs: Any) -> object:
        builder_calls.append((args, kwargs))
        return object()

    factory = GoogleWorkspaceClientFactory(
        db_session,
        CredentialProviderRegistry([InMemoryCredentialProvider()]),
        client_builder=client_builder,
    )
    with patch(
        "app.connectors.google_workspace_credentials."
        "service_account.Credentials.from_service_account_info",
        side_effect=[FakeBaseCredentials()],
    ) as constructor:
        factory.for_licensing_writes(
            actor=actor, organization_id=organization.id, scopes=(LICENSING_SCOPE,)
        )
    assert [call[0] for call in builder_calls] == [("licensing", "v1")]
    assert constructor.call_args_list[0].kwargs["scopes"] == (LICENSING_SCOPE,)

    membership = db_session.scalars(
        select(CustomerMembership).where(CustomerMembership.user_id == actor.id)
    ).one()
    membership.role = "customer_user"
    db_session.commit()
    db_session.refresh(actor)
    with pytest.raises(GoogleWorkspaceError) as denied:
        factory.for_licensing_writes(
            actor=actor, organization_id=organization.id, scopes=(LICENSING_SCOPE,)
        )
    assert denied.value.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED
    # The read factory still serves a connector operator.
    with patch(
        "app.connectors.google_workspace_credentials."
        "service_account.Credentials.from_service_account_info",
        side_effect=[FakeBaseCredentials()],
    ):
        factory.for_licensing_reads(
            actor=actor, organization_id=organization.id, scopes=(LICENSING_SCOPE,)
        )
    assert len(builder_calls) == 2
