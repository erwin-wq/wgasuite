"""LIC-001.1 read-only license inventory. All Google clients are mocked; no live calls."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from google.auth.exceptions import RefreshError
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from httplib2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import (
    DIRECTORY_USER_READONLY_SCOPE,
    LICENSING_SCOPE,
    CredentialProviderRegistry,
    DelegatedCredentialFactory,
    FileCredentialProvider,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import AuditEvent
from app.services import google_workspace_licensing as licensing_module
from app.services.google_workspace_licensing import (
    LICENSE_CATALOGUE,
    GoogleWorkspaceLicensing,
    LicenseInventory,
    LicenseProductSummary,
    LicenseSkuSummary,
    LicenseUser,
    UserLicenseAssignment,
    UserLicenseInventory,
)
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult
from tests.test_customer_data_scoping import add_user, login_headers
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_foundation import (
    FakeBaseCredentials,
    InMemoryCredentialProvider,
    connector_config,
    create_tenant_data,
    fake_service_account_info,
    write_credential_file,
)

CUSTOMER_ID = "C0synthetic"
USER_EMAIL = "synthetic.user@example.com"


def http_error(status: int, reason: str | None = None) -> HttpError:
    content = json.dumps({"error": {"errors": [{"reason": reason}]}}).encode() if reason else b"{}"
    return HttpError(Response({"status": str(status)}), content)


class FakeRequest:
    def __init__(self, response: object) -> None:
        self.response = response
        self.execute_kwargs: dict[str, Any] | None = None

    def execute(self, **kwargs: Any) -> object:
        self.execute_kwargs = kwargs
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class FakeLicenseAssignments:
    """Responses are keyed by product (list) or (product, sku) (get)."""

    def __init__(
        self,
        pages: dict[str, list[object]] | None = None,
        assignments: dict[tuple[str, str], object] | None = None,
    ) -> None:
        self.pages = pages or {}
        self.assignments = assignments or {}
        self.list_calls: list[dict[str, Any]] = []
        self.get_calls: list[dict[str, Any]] = []
        self.requests: list[FakeRequest] = []

    def listForProduct(self, **kwargs: Any) -> FakeRequest:  # noqa: N802 - Google client
        self.list_calls.append(kwargs)
        queue = self.pages.get(kwargs["productId"], [{"items": []}])
        response = queue.pop(0) if len(queue) > 1 else queue[0]
        request = FakeRequest(response)
        self.requests.append(request)
        return request

    def get(self, **kwargs: Any) -> FakeRequest:
        self.get_calls.append(kwargs)
        response = self.assignments.get((kwargs["productId"], kwargs["skuId"]), http_error(404))
        request = FakeRequest(response)
        self.requests.append(request)
        return request


class FakeBatch:
    """Mimics googleapiclient BatchHttpRequest: one callback per item, in request order."""

    def __init__(self, client: FakeLicensingClient, callback: Any) -> None:
        self.client = client
        self.callback = callback
        self.items: list[tuple[str, FakeRequest]] = []
        self.executed = 0

    def add(
        self, request: FakeRequest, callback: Any = None, request_id: str | None = None
    ) -> None:
        assert callback is None
        assert request_id is not None
        self.items.append((request_id, request))

    def execute(self, http: Any = None) -> None:
        self.executed += 1
        if self.client.batch_error is not None:
            raise self.client.batch_error
        for request_id, request in self.items:
            if request_id in self.client.drop_request_ids:
                continue
            if isinstance(request.response, Exception):
                self.callback(request_id, None, request.response)
            else:
                self.callback(request_id, request.response, None)


class FakeLicensingClient:
    def __init__(self, resource: FakeLicenseAssignments) -> None:
        self.resource = resource
        self.closed = False
        self.batches: list[FakeBatch] = []
        self.batch_error: Exception | None = None
        self.drop_request_ids: set[str] = set()

    def new_batch_http_request(self, callback: Any = None) -> FakeBatch:
        batch = FakeBatch(self, callback)
        self.batches.append(batch)
        return batch

    def licenseAssignments(self) -> FakeLicenseAssignments:  # noqa: N802 - Google client
        return self.resource

    def close(self) -> None:
        self.closed = True


class FakeFactory:
    def __init__(self, client: FakeLicensingClient, error: Exception | None = None) -> None:
        self.client = client
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def for_licensing_reads(self, **kwargs: Any) -> FakeLicensingClient:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.client


def lookup_result(
    *, user_id: str = "100000000000000000001", email: str = USER_EMAIL
) -> GoogleWorkspaceUserLookupResult:
    return GoogleWorkspaceUserLookupResult(
        id=user_id,
        customer_id=CUSTOMER_ID,
        full_name="Synthetic User",
        primary_email=email,
        aliases=[],
        non_editable_aliases=[],
        suspended=False,
        archived=False,
        org_unit_path="/",
        is_mailbox_setup=True,
        matched_by="id",
    )


class FakeLookup:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.by_id_calls: list[dict[str, Any]] = []

    def lookup(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        self.calls.append(kwargs)
        return lookup_result(email="admin@example.com")

    def lookup_by_id(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        self.by_id_calls.append(kwargs)
        return lookup_result(user_id=kwargs["user_id"])


class FakeClock:
    def __init__(self, step: float = 0.0) -> None:
        self.value = 0.0
        self.step = step

    def __call__(self) -> float:
        current = self.value
        self.value += self.step
        return current


def licensing_service(
    db_session: Session,
    resource: FakeLicenseAssignments,
    *,
    factory_error: Exception | None = None,
    clock: FakeClock | None = None,
) -> tuple[GoogleWorkspaceLicensing, FakeFactory, FakeLookup, UUID, Any]:
    connector, actor = create_connector(db_session)
    factory = FakeFactory(FakeLicensingClient(resource), factory_error)
    lookup = FakeLookup()
    service = GoogleWorkspaceLicensing(
        db_session,
        factory,  # type: ignore[arg-type]
        lookup,  # type: ignore[arg-type]
        monotonic=clock or FakeClock(),
    )
    return service, factory, lookup, connector.organization_id, actor


def item(product_id: str, sku_id: str, sku_name: str | None = None) -> dict[str, str]:
    value = {"productId": product_id, "skuId": sku_id}
    if sku_name is not None:
        value["skuName"] = sku_name
    return value


# --- catalogue ----------------------------------------------------------------------------


def test_catalogue_is_bounded_unique_and_well_formed() -> None:
    product_ids = [product.product_id for product in LICENSE_CATALOGUE]
    assert len(product_ids) == len(set(product_ids))
    assert len(LICENSE_CATALOGUE) <= 25
    total_skus = 0
    for product in LICENSE_CATALOGUE:
        sku_ids = [sku.sku_id for sku in product.skus]
        assert sku_ids, product.product_id
        assert len(sku_ids) == len(set(sku_ids)), product.product_id
        total_skus += len(sku_ids)
        for value in [product.product_id, *sku_ids]:
            assert licensing_module.IDENTIFIER_PATTERN.fullmatch(value)
    # The per-user lookup issues at most one get per catalogued SKU.
    assert total_skus <= licensing_module.MAX_USER_LOOKUP_REQUESTS
    workspace = next(
        product for product in LICENSE_CATALOGUE if product.product_id == "Google-Apps"
    )
    assert {"1010020027", "1010020028", "1010020025", "1010020026", "1010020020"} <= {
        sku.sku_id for sku in workspace.skus
    }
    # Device/domain-wide SKUs are not per-user license assignments.
    assert "Google-Chrome-Device-Management" not in product_ids


def test_product_filter_rejects_uncatalogued_products() -> None:
    with pytest.raises(GoogleWorkspaceError) as error:
        GoogleWorkspaceLicensing.select_products(["Google-Apps", "not-a-product"])
    assert error.value.code == GoogleWorkspaceErrorCode.LICENSING_PRODUCT_UNSUPPORTED
    selected = GoogleWorkspaceLicensing.select_products(["Google-Vault", "Google-Apps"])
    assert [product.product_id for product in selected] == ["Google-Apps", "Google-Vault"]


# --- credentials / client factory ---------------------------------------------------------


def test_licensing_credentials_accept_only_the_isolated_licensing_scope(tmp_path: Path) -> None:
    organization_id = uuid4()
    write_credential_file(tmp_path, organization_id, fake_service_account_info())
    factory = DelegatedCredentialFactory(
        CredentialProviderRegistry([FileCredentialProvider(tmp_path)])
    )
    base_credentials = FakeBaseCredentials()
    with patch(
        "app.connectors.google_workspace_credentials."
        "service_account.Credentials.from_service_account_info",
        return_value=base_credentials,
    ):
        delegated, scopes = factory.create_for_licensing(
            connector_config(organization_id), [LICENSING_SCOPE]
        )
    assert delegated is base_credentials
    assert base_credentials.subject == "admin@example.com"
    assert scopes == (LICENSING_SCOPE,)


@pytest.mark.parametrize(
    "scopes",
    [
        [DIRECTORY_USER_READONLY_SCOPE],
        [LICENSING_SCOPE, DIRECTORY_USER_READONLY_SCOPE],
        ["https://www.googleapis.com/auth/apps.licensing.readonly"],
    ],
)
def test_licensing_credentials_reject_other_or_combined_scopes(
    tmp_path: Path, scopes: list[str]
) -> None:
    factory = DelegatedCredentialFactory(
        CredentialProviderRegistry([FileCredentialProvider(tmp_path)])
    )
    with pytest.raises(GoogleWorkspaceError) as error:
        factory.create_for_licensing(connector_config(uuid4()), scopes)
    assert error.value.code == GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION


def test_client_factory_builds_fresh_licensing_v1_client_for_tenant_operator(
    db_session: Session,
) -> None:
    organization, other_organization, actor = create_tenant_data(db_session)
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
        factory.for_licensing_reads(
            actor=actor,
            organization_id=organization.id,
            scopes=(LICENSING_SCOPE,),
            request_timeout_seconds=10.0,
        )
        with pytest.raises(GoogleWorkspaceError) as error:
            factory.for_licensing_reads(
                actor=actor, organization_id=other_organization.id, scopes=(LICENSING_SCOPE,)
            )

    assert error.value.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED
    assert [call[0] for call in builder_calls] == [("licensing", "v1")]
    assert builder_calls[0][1]["cache_discovery"] is False
    assert builder_calls[0][1]["http"].http.timeout == 10.0
    assert constructor.call_args_list[0].kwargs["scopes"] == (LICENSING_SCOPE,)


# --- tenant summary -----------------------------------------------------------------------


def test_summary_paginates_counts_per_sku_and_uses_read_only_calls(db_session: Session) -> None:
    resource = FakeLicenseAssignments(
        pages={
            "Google-Apps": [
                {
                    "items": [
                        item("Google-Apps", "1010020028", "Google Workspace Business Standard"),
                        item("Google-Apps", "1010020028"),
                    ],
                    "nextPageToken": "opaque-page-2",
                },
                {
                    "items": [
                        item("Google-Apps", "1010020025"),
                        item("Google-Apps", "9999999999", "New Edition\n"),
                    ]
                },
            ],
            "Google-Vault": [{}],
        }
    )
    service, factory, lookup, organization_id, actor = licensing_service(db_session, resource)

    result = service.summarize(
        actor=actor, organization_id=organization_id, product_ids=["Google-Apps", "Google-Vault"]
    )

    workspace, vault = result.products
    assert workspace.availability == "available"
    assert workspace.assigned_count == 4
    counts = {sku.sku_id: sku.assigned_count for sku in workspace.skus}
    assert counts["1010020028"] == 2
    assert counts["1010020025"] == 1
    assert counts["1010020027"] == 0
    unknown = [sku for sku in workspace.skus if not sku.catalogued]
    assert unknown == [LicenseSkuSummary("9999999999", "New Edition", False, 1)]
    assert vault.availability == "available"
    assert vault.assigned_count == 0
    assert result.incomplete is False
    assert result.google_request_count == 3
    assert lookup.calls[0]["email"] == "admin@example.com"
    assert factory.calls == [
        {
            "actor": actor,
            "organization_id": organization_id,
            "scopes": (LICENSING_SCOPE,),
            "request_timeout_seconds": licensing_module.REQUEST_TIMEOUT_SECONDS,
        }
    ]
    first, second = resource.list_calls[:2]
    assert first == {
        "productId": "Google-Apps",
        "customerId": CUSTOMER_ID,
        "maxResults": 1000,
        "fields": licensing_module.LIST_FIELDS,
    }
    assert second["pageToken"] == "opaque-page-2"
    assert "userId" not in licensing_module.LIST_FIELDS
    assert all(request.execute_kwargs == {"num_retries": 0} for request in resource.requests)
    assert resource.get_calls == []
    assert factory.client.closed is True


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (http_error(404), "not_found"),
        (http_error(400), "not_found"),
        (http_error(403, "forbidden"), "forbidden"),
    ],
)
def test_summary_reports_products_the_tenant_lacks_as_not_available(
    db_session: Session, error: HttpError, reason: str
) -> None:
    resource = FakeLicenseAssignments(
        pages={"Google-Apps": [{"items": [item("Google-Apps", "1010020027")]}], "101033": [error]}
    )
    service, _, _, organization_id, actor = licensing_service(db_session, resource)

    result = service.summarize(
        actor=actor, organization_id=organization_id, product_ids=["Google-Apps", "101033"]
    )

    assert result.products[0].assigned_count == 1
    assert result.products[1] == LicenseProductSummary(
        product_id="101033",
        product_name="Google Voice",
        availability="not_available",
        unavailable_reason=reason,
        assigned_count=None,
        skus=(),
    )
    assert result.incomplete is False


def test_summary_marks_product_incomplete_when_page_budget_is_exhausted(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(licensing_module, "MAX_PAGES_PER_PRODUCT", 2)
    endless = {"items": [item("Google-Apps", "1010020027")], "nextPageToken": "more"}
    resource = FakeLicenseAssignments(pages={"Google-Apps": [endless]})
    service, _, _, organization_id, actor = licensing_service(db_session, resource)

    result = service.summarize(
        actor=actor, organization_id=organization_id, product_ids=["Google-Apps"]
    )

    assert result.products[0].availability == "incomplete"
    assert result.products[0].assigned_count == 2  # lower bound, not a total
    assert result.incomplete is True
    assert len(resource.list_calls) == 2


def test_summary_marks_remaining_products_not_checked_after_request_budget(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(licensing_module, "MAX_SUMMARY_REQUESTS", 1)
    service, _, _, organization_id, actor = licensing_service(db_session, FakeLicenseAssignments())

    result = service.summarize(
        actor=actor, organization_id=organization_id, product_ids=["Google-Apps", "Google-Vault"]
    )

    assert [product.availability for product in result.products] == ["available", "not_checked"]
    assert result.incomplete is True
    assert result.google_request_count == 1


def test_summary_stops_at_the_time_budget(db_session: Session) -> None:
    clock = FakeClock(step=licensing_module.MAX_SUMMARY_SECONDS)
    service, _, _, organization_id, actor = licensing_service(
        db_session, FakeLicenseAssignments(), clock=clock
    )

    result = service.summarize(
        actor=actor, organization_id=organization_id, product_ids=["Google-Apps"]
    )

    assert result.products[0].availability in {"not_checked", "incomplete"}
    assert result.incomplete is True


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            RefreshError("unauthorized_client", {"error": "unauthorized_client"}),
            GoogleWorkspaceErrorCode.LICENSING_SCOPE_NOT_GRANTED,
        ),
        (
            http_error(403, "insufficientPermissions"),
            GoogleWorkspaceErrorCode.LICENSING_SCOPE_NOT_GRANTED,
        ),
        (http_error(401), GoogleWorkspaceErrorCode.LICENSING_SCOPE_NOT_GRANTED),
        (
            http_error(403, "accessNotConfigured"),
            GoogleWorkspaceErrorCode.LICENSING_API_NOT_ENABLED,
        ),
        (http_error(429), GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED),
        (http_error(503), GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE),
        (TimeoutError(), GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT),
    ],
)
def test_summary_maps_scope_api_and_transport_failures_without_retry(
    db_session: Session, error: Exception, expected: GoogleWorkspaceErrorCode
) -> None:
    resource = FakeLicenseAssignments(pages={"Google-Apps": [error]})
    service, factory, _, organization_id, actor = licensing_service(db_session, resource)

    with pytest.raises(GoogleWorkspaceError) as raised:
        service.summarize(actor=actor, organization_id=organization_id)

    assert raised.value.code == expected
    assert len(resource.list_calls) == 1
    assert factory.client.closed is True


@pytest.mark.parametrize(
    "response",
    [
        [],
        {"items": "not-a-list"},
        {"items": [item("Google-Vault", "Google-Vault")]},
        {"items": [{"productId": "Google-Apps", "skuId": "bad sku id"}]},
        {"items": [], "nextPageToken": 12},
    ],
)
def test_summary_fails_closed_on_malformed_or_cross_product_responses(
    db_session: Session, response: object
) -> None:
    resource = FakeLicenseAssignments(pages={"Google-Apps": [response]})
    service, _, _, organization_id, actor = licensing_service(db_session, resource)

    with pytest.raises(GoogleWorkspaceError) as raised:
        service.summarize(actor=actor, organization_id=organization_id, product_ids=["Google-Apps"])

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_API_ERROR


def test_summary_maps_client_construction_scope_failure(db_session: Session) -> None:
    service, _, _, organization_id, actor = licensing_service(
        db_session,
        FakeLicenseAssignments(),
        factory_error=GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION),
    )
    with pytest.raises(GoogleWorkspaceError) as raised:
        service.summarize(actor=actor, organization_id=organization_id)
    assert raised.value.code == GoogleWorkspaceErrorCode.LICENSING_SCOPE_NOT_GRANTED


# --- per-user lookup ----------------------------------------------------------------------


def test_user_lookup_verifies_user_and_batches_each_catalogued_sku(db_session: Session) -> None:
    resource = FakeLicenseAssignments(
        assignments={
            ("Google-Apps", "1010020028"): {
                "productId": "Google-Apps",
                "skuId": "1010020028",
                "skuName": "Google Workspace Business Standard",
                "userId": USER_EMAIL.upper(),
            },
            ("Google-Vault", "Google-Vault"): http_error(403, "forbidden"),
        }
    )
    service, factory, lookup, organization_id, actor = licensing_service(db_session, resource)

    result = service.list_user_licenses(
        actor=actor,
        organization_id=organization_id,
        user_id="100000000000000000001",
        product_ids=["Google-Apps", "Google-Vault"],
    )

    assert lookup.by_id_calls[0]["user_id"] == "100000000000000000001"
    assert result.user == LicenseUser("100000000000000000001", USER_EMAIL, "Synthetic User")
    assert result.assignments == (
        UserLicenseAssignment(
            "Google-Apps", "Google Workspace", "1010020028", "Google Workspace Business Standard"
        ),
    )
    assert result.unavailable_product_ids == ("Google-Vault",)
    workspace_skus = len(LICENSE_CATALOGUE[0].skus)
    # Vault stops after its first SKU is forbidden.
    assert result.google_request_count == workspace_skus + 1
    assert result.incomplete is False
    assert result.checked_product_count == 2
    assert all(call["userId"] == USER_EMAIL for call in resource.get_calls)
    # Gets are only sent inside batches (phase 1: first SKUs, phase 2: the rest of Google-Apps).
    assert all(request.execute_kwargs is None for request in resource.requests)
    client = factory.client
    assert [len(batch.items) for batch in client.batches] == [2, workspace_skus - 1]
    assert all(batch.executed == 1 for batch in client.batches)
    assert factory.calls[0]["request_timeout_seconds"] == (
        licensing_module.USER_LOOKUP_BATCH_TIMEOUT_SECONDS
    )
    assert resource.list_calls == []


def test_user_lookup_rejects_assignment_for_another_user(db_session: Session) -> None:
    resource = FakeLicenseAssignments(
        assignments={
            ("Google-Vault", "Google-Vault"): {
                "productId": "Google-Vault",
                "skuId": "Google-Vault",
                "userId": "someone.else@example.com",
            }
        }
    )
    service, _, _, organization_id, actor = licensing_service(db_session, resource)
    with pytest.raises(GoogleWorkspaceError) as raised:
        service.list_user_licenses(
            actor=actor, organization_id=organization_id, user_id="1", product_ids=["Google-Vault"]
        )
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_API_ERROR


def test_user_lookup_reports_incomplete_when_request_budget_is_exhausted(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(licensing_module, "MAX_USER_LOOKUP_REQUESTS", 3)
    service, _, _, organization_id, actor = licensing_service(db_session, FakeLicenseAssignments())
    result = service.list_user_licenses(
        actor=actor, organization_id=organization_id, user_id="1", product_ids=["Google-Apps"]
    )
    assert result.incomplete is True
    assert result.unchecked_sku_count == len(LICENSE_CATALOGUE[0].skus) - 3
    assert result.checked_product_count == 0


def user_lookup(service: GoogleWorkspaceLicensing, organization_id: UUID, actor: Any, **kw: Any):
    return service.list_user_licenses(
        actor=actor, organization_id=organization_id, user_id="1", **kw
    )


def test_user_lookup_full_catalogue_needs_two_round_trips(db_session: Session) -> None:
    service, factory, _, organization_id, actor = licensing_service(
        db_session, FakeLicenseAssignments()
    )
    result = user_lookup(service, organization_id, actor)

    total_skus = sum(len(product.skus) for product in LICENSE_CATALOGUE)
    # Before batching this was one HTTP round trip per SKU (70); now one batch for the first
    # SKU of every product and one for the remaining SKUs.
    assert [len(batch.items) for batch in factory.client.batches] == [
        len(LICENSE_CATALOGUE),
        total_skus - len(LICENSE_CATALOGUE),
    ]
    assert all(
        len(batch.items) <= licensing_module.USER_LOOKUP_BATCH_SIZE
        for batch in factory.client.batches
    )
    assert result.google_request_count == total_skus
    assert result.incomplete is False
    assert result.unchecked_sku_count == 0
    assert result.checked_product_count == len(LICENSE_CATALOGUE)
    assert result.assignments == ()
    assert result.unavailable_product_ids == ()


def test_user_lookup_splits_batches_at_the_batch_size(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(licensing_module, "USER_LOOKUP_BATCH_SIZE", 8)
    service, factory, _, organization_id, actor = licensing_service(
        db_session, FakeLicenseAssignments()
    )
    result = user_lookup(service, organization_id, actor, product_ids=["Google-Apps"])
    assert [len(batch.items) for batch in factory.client.batches] == [1, 8, 8, 5]
    assert result.incomplete is False


def test_user_lookup_prunes_unavailable_products_after_their_first_sku(
    db_session: Session,
) -> None:
    resource = FakeLicenseAssignments(
        assignments={
            ("101033", "1010330003"): http_error(400, "invalid"),
            ("101038", "1010380001"): http_error(403, "forbidden"),
            # A 400 on a later SKU of an available product only means "not assigned".
            ("Google-Vault", "Google-Vault-Former-Employee"): http_error(400, "invalid"),
            # A 403 on a later SKU may be a permission problem: unchecked, never "not assigned".
            ("101043", "1010430003"): http_error(403, "forbidden"),
            ("Google-Vault", "Google-Vault"): {
                "productId": "Google-Vault",
                "skuId": "Google-Vault",
                "userId": USER_EMAIL,
            },
        }
    )
    service, factory, _, organization_id, actor = licensing_service(db_session, resource)
    result = user_lookup(
        service,
        organization_id,
        actor,
        product_ids=["101033", "101038", "Google-Vault", "101043"],
    )

    assert result.unavailable_product_ids == ("101033", "101038")
    assert [(a.product_id, a.sku_id) for a in result.assignments] == [
        ("Google-Vault", "Google-Vault")
    ]
    requested = [(call["productId"], call["skuId"]) for call in resource.get_calls]
    assert [key for key in requested if key[0] in {"101033", "101038"}] == [
        ("101033", "1010330003"),
        ("101038", "1010380001"),
    ]
    assert [len(batch.items) for batch in factory.client.batches] == [4, 3]
    assert result.google_request_count == 7
    # 101043 has an unchecked SKU, so only the other three products count as checked.
    assert result.checked_product_count == 3
    assert result.unavailable_product_ids == ("101033", "101038")
    assert result.incomplete is True
    assert result.unchecked_sku_count == 1


@pytest.mark.parametrize(
    "error",
    [
        http_error(503),
        http_error(429, "rateLimitExceeded"),
        http_error(403, "userRateLimitExceeded"),
    ],
)
def test_user_lookup_marks_transiently_failed_items_unchecked(
    db_session: Session, error: HttpError
) -> None:
    resource = FakeLicenseAssignments(
        assignments={
            ("Google-Vault", "Google-Vault"): error,
            ("Google-Vault", "Google-Vault-Former-Employee"): {
                "productId": "Google-Vault",
                "skuId": "Google-Vault-Former-Employee",
                "userId": USER_EMAIL,
            },
        }
    )
    service, factory, _, organization_id, actor = licensing_service(db_session, resource)
    result = user_lookup(service, organization_id, actor, product_ids=["Google-Vault", "101001"])

    # Nothing is retried: each get is sent exactly once.
    assert len(resource.get_calls) == 3
    assert all(batch.executed == 1 for batch in factory.client.batches)
    assert result.incomplete is True
    assert result.unchecked_sku_count == 1
    assert result.checked_product_count == 1
    assert [a.sku_id for a in result.assignments] == ["Google-Vault-Former-Employee"]
    assert result.unavailable_product_ids == ()


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (http_error(403, "insufficientPermissions"), "LICENSING_SCOPE_NOT_GRANTED"),
        (http_error(401), "LICENSING_SCOPE_NOT_GRANTED"),
        (http_error(403, "accessNotConfigured"), "LICENSING_API_NOT_ENABLED"),
        (http_error(409), "GOOGLE_CONFLICT"),
    ],
)
def test_user_lookup_fails_closed_on_scope_api_and_unknown_item_errors(
    db_session: Session, error: HttpError, code: str
) -> None:
    resource = FakeLicenseAssignments(assignments={("Google-Vault", "Google-Vault"): error})
    service, factory, _, organization_id, actor = licensing_service(db_session, resource)
    with pytest.raises(GoogleWorkspaceError) as raised:
        user_lookup(service, organization_id, actor, product_ids=["Google-Vault"])
    assert raised.value.code == GoogleWorkspaceErrorCode[code]
    assert factory.client.closed is True


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (http_error(503), GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE),
        (TimeoutError("timed out"), GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT),
        (
            http_error(403, "accessNotConfigured"),
            GoogleWorkspaceErrorCode.LICENSING_API_NOT_ENABLED,
        ),
    ],
)
def test_user_lookup_fails_when_the_batch_itself_fails(
    db_session: Session, error: Exception, code: GoogleWorkspaceErrorCode
) -> None:
    service, factory, _, organization_id, actor = licensing_service(
        db_session, FakeLicenseAssignments()
    )
    factory.client.batch_error = error
    with pytest.raises(GoogleWorkspaceError) as raised:
        user_lookup(service, organization_id, actor, product_ids=["Google-Vault"])
    assert raised.value.code == code
    assert len(factory.client.batches) == 1
    assert factory.client.batches[0].executed == 1
    assert factory.client.closed is True


def test_user_lookup_fails_closed_when_a_batch_item_has_no_response(db_session: Session) -> None:
    service, factory, _, organization_id, actor = licensing_service(
        db_session, FakeLicenseAssignments()
    )
    factory.client.drop_request_ids = {"0"}
    with pytest.raises(GoogleWorkspaceError) as raised:
        user_lookup(service, organization_id, actor, product_ids=["Google-Vault"])
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_API_ERROR


def test_user_lookup_stops_at_the_time_budget(db_session: Session) -> None:
    # The first clock read sets the deadline; the second (before phase 1) is still inside it;
    # the third (before phase 2) is past it.
    clock = FakeClock(step=licensing_module.MAX_USER_LOOKUP_SECONDS / 1.5)
    service, factory, _, organization_id, actor = licensing_service(
        db_session, FakeLicenseAssignments(), clock=clock
    )
    result = user_lookup(service, organization_id, actor, product_ids=["Google-Apps", "101001"])
    assert len(factory.client.batches) == 1
    assert result.google_request_count == 2
    assert result.incomplete is True
    assert result.unchecked_sku_count == len(LICENSE_CATALOGUE[0].skus) - 1
    # Cloud Identity has a single SKU, answered in phase 1.
    assert result.checked_product_count == 1


class MultipartEchoHttp:
    """Offline httplib2 stand-in answering License Manager batch POSTs (no network)."""

    def __init__(self, assigned_sku: str) -> None:
        self.assigned_sku = assigned_sku
        self.calls: list[tuple[str, str, int]] = []

    def request(self, uri: str, method: str = "GET", body: Any = None, **_: Any) -> Any:
        content_ids = re.findall(r"Content-ID: <([^>]+)>", body)
        urls = re.findall(r"GET (\S+) HTTP/1.1", body)
        self.calls.append((uri, method, len(urls)))
        parts = []
        for content_id, url in zip(content_ids, urls, strict=True):
            sku_id = re.search(r"/sku/([^/]+)/user/", url).group(1)  # type: ignore[union-attr]
            if sku_id == self.assigned_sku:
                status = "200 OK"
                payload = {"productId": "Google-Apps", "skuId": sku_id, "userId": USER_EMAIL}
            else:
                status = "404 Not Found"
                payload = {"error": {"code": 404, "errors": [{"reason": "notFound"}]}}
            parts.append(
                f"--B\r\nContent-Type: application/http\r\nContent-ID: <response-{content_id}>"
                f"\r\n\r\nHTTP/1.1 {status}\r\nContent-Type: application/json\r\n\r\n"
                f"{json.dumps(payload)}\r\n"
            )
        headers = {"status": "200", "content-type": "multipart/mixed; boundary=B"}
        return Response(headers), ("".join(parts) + "--B--").encode()


def test_user_lookup_uses_the_real_client_batch_endpoint(db_session: Session) -> None:
    http = MultipartEchoHttp(assigned_sku="1010020027")
    client = build("licensing", "v1", http=http, cache_discovery=False, static_discovery=True)
    service, factory, _, organization_id, actor = licensing_service(
        db_session, FakeLicenseAssignments()
    )
    factory.client = client  # type: ignore[assignment]

    result = user_lookup(service, organization_id, actor, product_ids=["Google-Apps"])

    skus = len(LICENSE_CATALOGUE[0].skus)
    assert http.calls == [
        ("https://licensing.googleapis.com/batch", "POST", 1),
        ("https://licensing.googleapis.com/batch", "POST", skus - 1),
    ]
    assert [a.sku_id for a in result.assignments] == ["1010020027"]
    assert result.google_request_count == skus
    assert result.incomplete is False


def test_user_lookup_rejects_non_numeric_user_id_before_google(db_session: Session) -> None:
    service, factory, lookup, organization_id, actor = licensing_service(
        db_session, FakeLicenseAssignments()
    )
    with pytest.raises(GoogleWorkspaceError) as raised:
        service.list_user_licenses(
            actor=actor, organization_id=organization_id, user_id="user@example.com"
        )
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID
    assert lookup.by_id_calls == []
    assert factory.calls == []


# --- API ----------------------------------------------------------------------------------


SUMMARY_URL = "/api/v1/organizations/{}/google-workspace/licenses/summary"
USER_URL = "/api/v1/organizations/{}/google-workspace/users/licenses/list"


def test_summary_endpoint_returns_aggregates_no_store_and_audits_counts_only(
    client: TestClient, db_session: Session, auth_headers: dict[str, str]
) -> None:
    connector, _ = create_connector(db_session)
    service = MagicMock()
    service.summarize.return_value = LicenseInventory(
        products=(
            LicenseProductSummary(
                "Google-Apps",
                "Google Workspace",
                "available",
                None,
                3,
                (LicenseSkuSummary("1010020028", "Google Workspace Business Standard", True, 3),),
            ),
            LicenseProductSummary("101033", "Google Voice", "not_available", "not_found", None, ()),
            LicenseProductSummary("Google-Vault", "Google Vault", "not_checked", None, None, ()),
        ),
        incomplete=True,
        google_request_count=2,
    )
    with patch("app.api.v1.licensing.GoogleWorkspaceLicensing.from_settings", return_value=service):
        response = client.post(
            SUMMARY_URL.format(connector.organization_id), json={}, headers=auth_headers
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, max-age=0"
    body = response.json()
    assert body["total_assigned_count"] == 3
    assert body["available_product_count"] == 1
    assert body["read_only"] is True
    assert body["products"][1]["availability"] == "not_available"
    assert service.summarize.call_args.kwargs["product_ids"] == []
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.license_inventory.listed")
    )
    assert event is not None
    assert event.outcome == "success"
    assert event.metadata_json["total_assigned_count"] == 3
    assert event.metadata_json["not_available_product_count"] == 1
    assert event.metadata_json["incomplete"] is True
    assert event.metadata_json["read_only"] is True
    assert "1010020028" not in json.dumps(event.metadata_json)


@pytest.mark.parametrize(
    ("code", "expected_status"),
    [
        (GoogleWorkspaceErrorCode.LICENSING_SCOPE_NOT_GRANTED, 403),
        (GoogleWorkspaceErrorCode.LICENSING_API_NOT_ENABLED, 409),
        (GoogleWorkspaceErrorCode.LICENSING_PRODUCT_UNSUPPORTED, 422),
        (GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED, 429),
        (GoogleWorkspaceErrorCode.GOOGLE_API_ERROR, 502),
    ],
)
def test_summary_endpoint_maps_failures_and_audits_them(
    client: TestClient,
    db_session: Session,
    auth_headers: dict[str, str],
    code: GoogleWorkspaceErrorCode,
    expected_status: int,
) -> None:
    connector, _ = create_connector(db_session)
    service = MagicMock()
    service.summarize.side_effect = GoogleWorkspaceError(code)
    with patch("app.api.v1.licensing.GoogleWorkspaceLicensing.from_settings", return_value=service):
        response = client.post(
            SUMMARY_URL.format(connector.organization_id), json={}, headers=auth_headers
        )
    assert response.status_code == expected_status
    assert response.json()["detail"]["code"] == code.value
    assert response.headers["cache-control"] == "no-store, max-age=0"
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.license_inventory.listed")
    )
    assert event is not None
    assert event.outcome == "failure"
    assert event.reason == code.value


def test_license_endpoints_reject_outsiders_before_the_service(
    client: TestClient, db_session: Session
) -> None:
    connector, _ = create_connector(db_session)
    add_user(db_session, "license-outsider@example.local")
    headers = login_headers(client, "license-outsider@example.local")
    with patch("app.api.v1.licensing.GoogleWorkspaceLicensing.from_settings") as factory:
        summary = client.post(
            SUMMARY_URL.format(connector.organization_id), json={}, headers=headers
        )
        user = client.post(
            USER_URL.format(connector.organization_id), json={"user_id": "1"}, headers=headers
        )
    assert summary.status_code == 403
    assert user.status_code == 403
    factory.assert_not_called()
    rejected = db_session.scalars(select(AuditEvent).where(AuditEvent.outcome == "rejected")).all()
    assert {event.action for event in rejected} >= {
        "google_workspace.license_inventory.listed",
        "google_workspace.user_licenses.listed",
    }


def test_user_license_endpoint_returns_assignments_and_validates_input(
    client: TestClient, db_session: Session, auth_headers: dict[str, str]
) -> None:
    connector, _ = create_connector(db_session)
    service = MagicMock()
    service.list_user_licenses.return_value = UserLicenseInventory(
        user=LicenseUser("1", USER_EMAIL, "Synthetic User"),
        assignments=(
            UserLicenseAssignment(
                "Google-Apps",
                "Google Workspace",
                "1010020028",
                "Google Workspace Business Standard",
            ),
        ),
        unavailable_product_ids=("101033",),
        incomplete=False,
        unchecked_sku_count=0,
        checked_product_count=20,
        google_request_count=60,
    )
    with patch("app.api.v1.licensing.GoogleWorkspaceLicensing.from_settings", return_value=service):
        response = client.post(
            USER_URL.format(connector.organization_id),
            json={"user_id": "1"},
            headers=auth_headers,
        )
        invalid = client.post(
            USER_URL.format(connector.organization_id),
            json={"user_id": USER_EMAIL},
            headers=auth_headers,
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, max-age=0"
    body = response.json()
    assert body["user"] == {
        "id": "1",
        "primary_email": USER_EMAIL,
        "display_name": "Synthetic User",
    }
    assert body["assignments"][0]["sku_id"] == "1010020028"
    assert body["unavailable_product_ids"] == ["101033"]
    assert invalid.status_code == 422
    assert service.list_user_licenses.call_count == 1
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.user_licenses.listed")
    )
    assert event is not None
    assert event.metadata_json["assignment_count"] == 1
    assert USER_EMAIL not in json.dumps(event.metadata_json)
