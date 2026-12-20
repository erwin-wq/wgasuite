"""DIR-001.4 read-only user security overview. All Google clients are mocked; no live calls."""

from __future__ import annotations

import ast
import inspect
import json
import logging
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

from app.api.v1 import user_security as user_security_api
from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import (
    DIRECTORY_USER_READONLY_SCOPE,
    DIRECTORY_USER_SECURITY_SCOPE,
    DIRECTORY_USER_WRITE_SCOPE,
    CredentialProviderRegistry,
    DelegatedCredentialFactory,
    FileCredentialProvider,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import AuditEvent
from app.services import google_workspace_user_security as security_module
from app.services.google_workspace_user_lookup import (
    USER_LOOKUP_FIELDS,
    GoogleWorkspaceUserLookup,
    GoogleWorkspaceUserLookupResult,
)
from app.services.google_workspace_user_security import (
    ALLOWED_GOOGLE_METHODS,
    MAX_TOKENS,
    GoogleWorkspaceUserSecurity,
)
from tests.test_customer_data_scoping import add_membership, add_user, login_headers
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
USER_ID = "100000000000000000001"
USER_EMAIL = "synthetic.user@example.com"
# Synthetic backup-code values. They must never appear in a response, log line or audit event.
SECRET_CODES = ("11112222", "33334444", "55556666", "77778888")
SECURITY_URL = "/api/v1/organizations/{}/google-workspace/users/security"
FORBIDDEN_METHOD_NAMES = frozenset(
    {
        "delete",
        "insert",
        "invalidate",
        "generate",
        "signOut",
        "update",
        "patch",
        "turnOff",
        "undelete",
        "makeAdmin",
    }
)


def http_error(status: int, reason: str | None = None) -> HttpError:
    content = json.dumps({"error": {"errors": [{"reason": reason}]}}).encode() if reason else b"{}"
    return HttpError(Response({"status": str(status)}), content)


def token_item(client_id: str = "123-synthetic.apps.googleusercontent.com") -> dict[str, Any]:
    return {
        "clientId": client_id,
        "displayText": "Synthetic Calendar Sync",
        "anonymous": False,
        "nativeApp": True,
        "scopes": [
            "https://www.googleapis.com/auth/calendar.readonly",
            "openid",
        ],
        # Fields outside the allowlist must never be passed through.
        "userKey": USER_ID,
        "etag": '"synthetic-etag"',
        "kind": "admin#directory#token",
    }


def default_responses() -> dict[str, object]:
    return {
        "tokens": {"items": [token_item()]},
        "asps": {
            "items": [
                {
                    "codeId": 42,
                    "name": "Synthetic mail client",
                    "creationTime": "1767225600000",
                    "lastTimeUsed": "0",
                    "userKey": USER_ID,
                }
            ]
        },
        # A misbehaving upstream that ignores the field mask still must not leak code values.
        "verification_codes": {
            "items": [
                {
                    "verificationCode": code,
                    "userId": USER_ID,
                    "kind": "admin#directory#verificationCode",
                }
                for code in SECRET_CODES
            ]
        },
    }


class FakeRequest:
    def __init__(self, section: str, method: str, kwargs: dict[str, Any]) -> None:
        self.section = section
        self.method = method
        self.kwargs = kwargs

    def execute(self, **kwargs: Any) -> object:  # pragma: no cover - batch-only in this module
        raise AssertionError("security list calls must be sent in the batch")


class RecordingResource:
    """Records every method name looked up on a resource; only ``list`` returns a request."""

    def __init__(self, client: FakeSecurityClient, name: str, section: str) -> None:
        self._client = client
        self._name = name
        self._section = section

    def __getattr__(self, method: str) -> Any:
        self._client.method_lookups.append(f"{self._name}.{method}")

        def call(**kwargs: Any) -> FakeRequest:
            self._client.method_calls.append((f"{self._name}.{method}", kwargs))
            return FakeRequest(self._section, method, kwargs)

        return call


class FakeBatch:
    def __init__(self, client: FakeSecurityClient, callback: Any) -> None:
        self.client = client
        self.callback = callback
        self.items: list[tuple[str, FakeRequest]] = []

    def add(
        self, request: FakeRequest, callback: Any = None, request_id: str | None = None
    ) -> None:
        assert callback is None
        assert request_id is not None
        self.items.append((request_id, request))

    def execute(self, http: Any = None) -> None:
        self.client.batch_executions += 1
        if self.client.batch_error is not None:
            raise self.client.batch_error
        for request_id, _request in self.items:
            if request_id in self.client.drop:
                continue
            response = self.client.responses[request_id]
            if isinstance(response, Exception):
                self.callback(request_id, None, response)
            else:
                self.callback(request_id, response, None)


class FakeSecurityClient:
    def __init__(self, responses: dict[str, object] | None = None) -> None:
        self.responses = responses or default_responses()
        self.method_lookups: list[str] = []
        self.method_calls: list[tuple[str, dict[str, Any]]] = []
        self.batches: list[FakeBatch] = []
        self.batch_error: Exception | None = None
        self.batch_executions = 0
        self.drop: set[str] = set()
        self.closed = False

    def new_batch_http_request(self, callback: Any = None) -> FakeBatch:
        batch = FakeBatch(self, callback)
        self.batches.append(batch)
        return batch

    def tokens(self) -> RecordingResource:
        return RecordingResource(self, "tokens", "tokens")

    def asps(self) -> RecordingResource:
        return RecordingResource(self, "asps", "asps")

    def verificationCodes(self) -> RecordingResource:  # noqa: N802 - Google client
        return RecordingResource(self, "verificationCodes", "verification_codes")

    def close(self) -> None:
        self.closed = True


class FakeFactory:
    def __init__(self, client: Any, error: Exception | None = None) -> None:
        self.client = client
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def for_user_security_reads(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.client


def lookup_result(
    *, enrolled: bool | None = True, enforced: bool | None = False
) -> GoogleWorkspaceUserLookupResult:
    return GoogleWorkspaceUserLookupResult(
        id=USER_ID,
        customer_id=CUSTOMER_ID,
        full_name="Synthetic User",
        primary_email=USER_EMAIL,
        aliases=[],
        non_editable_aliases=[],
        suspended=False,
        archived=False,
        org_unit_path="/",
        is_mailbox_setup=True,
        matched_by="immutable_id",
        is_enrolled_in_2sv=enrolled,
        is_enforced_in_2sv=enforced,
    )


class FakeLookup:
    def __init__(self, result: GoogleWorkspaceUserLookupResult | None = None) -> None:
        self.result = result or lookup_result()
        self.error: Exception | None = None
        self.calls: list[dict[str, Any]] = []

    def lookup_by_id(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.result


def security_service(
    client: Any | None = None,
    *,
    factory_error: Exception | None = None,
    lookup: FakeLookup | None = None,
) -> tuple[GoogleWorkspaceUserSecurity, FakeFactory, FakeLookup]:
    factory = FakeFactory(client if client is not None else FakeSecurityClient(), factory_error)
    lookup = lookup or FakeLookup()
    service = GoogleWorkspaceUserSecurity(factory, lookup)  # type: ignore[arg-type]
    return service, factory, lookup


def read(service: GoogleWorkspaceUserSecurity, user_id: str = USER_ID) -> Any:
    return service.read(actor=MagicMock(), organization_id=uuid4(), user_id=user_id)


# --- credentials / client factory ---------------------------------------------------------


def test_user_security_credentials_accept_only_the_isolated_security_scope(
    tmp_path: Path,
) -> None:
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
        delegated, scopes = factory.create_for_user_security(
            connector_config(organization_id), [DIRECTORY_USER_SECURITY_SCOPE]
        )
    assert delegated is base_credentials
    assert base_credentials.subject == "admin@example.com"
    assert scopes == (DIRECTORY_USER_SECURITY_SCOPE,)


@pytest.mark.parametrize(
    "scopes",
    [
        [DIRECTORY_USER_READONLY_SCOPE],
        [DIRECTORY_USER_WRITE_SCOPE],
        [DIRECTORY_USER_SECURITY_SCOPE, DIRECTORY_USER_READONLY_SCOPE],
        ["https://www.googleapis.com/auth/admin.directory.user.security.readonly"],
    ],
)
def test_user_security_credentials_reject_other_or_combined_scopes(
    tmp_path: Path, scopes: list[str]
) -> None:
    factory = DelegatedCredentialFactory(
        CredentialProviderRegistry([FileCredentialProvider(tmp_path)])
    )
    with pytest.raises(GoogleWorkspaceError) as error:
        factory.create_for_user_security(connector_config(uuid4()), scopes)
    assert error.value.code == GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION


def test_directory_user_factory_does_not_accept_the_security_scope(tmp_path: Path) -> None:
    factory = DelegatedCredentialFactory(
        CredentialProviderRegistry([FileCredentialProvider(tmp_path)])
    )
    with pytest.raises(GoogleWorkspaceError) as error:
        factory.create_for_directory_users(
            connector_config(uuid4()), [DIRECTORY_USER_SECURITY_SCOPE]
        )
    assert error.value.code == GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION


def test_client_factory_builds_security_client_for_customer_admin_only(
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
    operator = add_user(db_session, f"security-operator-{uuid4().hex}@example.local")
    add_membership(db_session, operator, str(organization.customer_id), "customer_user")
    with patch(
        "app.connectors.google_workspace_credentials."
        "service_account.Credentials.from_service_account_info",
        side_effect=[FakeBaseCredentials()],
    ) as constructor:
        factory.for_user_security_reads(
            actor=actor,
            organization_id=organization.id,
            scopes=(DIRECTORY_USER_SECURITY_SCOPE,),
            request_timeout_seconds=10.0,
        )
        with pytest.raises(GoogleWorkspaceError) as other_tenant:
            factory.for_user_security_reads(
                actor=actor,
                organization_id=other_organization.id,
                scopes=(DIRECTORY_USER_SECURITY_SCOPE,),
            )
        with pytest.raises(GoogleWorkspaceError) as non_admin:
            factory.for_user_security_reads(
                actor=operator,
                organization_id=organization.id,
                scopes=(DIRECTORY_USER_SECURITY_SCOPE,),
            )

    assert other_tenant.value.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED
    assert non_admin.value.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED
    assert [call[0] for call in builder_calls] == [("admin", "directory_v1")]
    assert builder_calls[0][1]["cache_discovery"] is False
    assert builder_calls[0][1]["http"].http.timeout == 10.0
    assert constructor.call_count == 1
    assert constructor.call_args_list[0].kwargs["scopes"] == (DIRECTORY_USER_SECURITY_SCOPE,)


# --- 2SV fields in the shared lookup ------------------------------------------------------


def test_lookup_requests_2sv_fields_and_treats_absent_as_false() -> None:
    assert "isEnrolledIn2Sv" in USER_LOOKUP_FIELDS
    assert "isEnforcedIn2Sv" in USER_LOOKUP_FIELDS
    base = {"id": USER_ID, "primaryEmail": USER_EMAIL, "customerId": CUSTOMER_ID}
    absent = GoogleWorkspaceUserLookup._to_result(base, None)
    assert absent.is_enrolled_in_2sv is False
    assert absent.is_enforced_in_2sv is False
    present = GoogleWorkspaceUserLookup._to_result(
        {**base, "isEnrolledIn2Sv": True, "isEnforcedIn2Sv": True}, None
    )
    assert present.is_enrolled_in_2sv is True
    assert present.is_enforced_in_2sv is True
    malformed = GoogleWorkspaceUserLookup._to_result({**base, "isEnrolledIn2Sv": "yes"}, None)
    assert malformed.is_enrolled_in_2sv is None


# --- service ------------------------------------------------------------------------------


def test_read_verifies_user_and_batches_three_allowlisted_list_calls() -> None:
    client = FakeSecurityClient()
    service, factory, lookup = security_service(client)

    result = read(service)

    assert lookup.calls[0]["user_id"] == USER_ID
    assert factory.calls[0]["scopes"] == (DIRECTORY_USER_SECURITY_SCOPE,)
    assert len(client.batches) == 1
    assert client.batch_executions == 1
    assert [request_id for request_id, _ in client.batches[0].items] == [
        "tokens",
        "asps",
        "verification_codes",
    ]
    assert dict(client.method_calls) == {
        "tokens.list": {"userKey": USER_ID, "fields": security_module.TOKEN_FIELDS},
        "asps.list": {"userKey": USER_ID, "fields": security_module.ASP_FIELDS},
        "verificationCodes.list": {
            "userKey": USER_ID,
            "fields": security_module.VERIFICATION_CODE_FIELDS,
        },
    }
    # Google is asked not to send code values at all.
    assert security_module.VERIFICATION_CODE_FIELDS == "items(kind)"
    assert "userKey" not in security_module.TOKEN_FIELDS
    assert "userKey" not in security_module.ASP_FIELDS
    assert client.closed is True

    assert result.user.id == USER_ID
    assert result.two_step_verification.status == "ok"
    assert result.two_step_verification.enrolled is True
    assert result.two_step_verification.enforced is False
    token = result.oauth_tokens.items[0]
    assert result.oauth_tokens.status == "ok"
    assert token.client_id == "123-synthetic.apps.googleusercontent.com"
    assert token.display_text == "Synthetic Calendar Sync"
    assert token.native_app is True
    assert token.anonymous is False
    assert token.scopes == ("https://www.googleapis.com/auth/calendar.readonly", "openid")
    asp = result.app_passwords.items[0]
    assert asp.code_id == 42
    assert asp.name == "Synthetic mail client"
    assert asp.creation_time is not None
    assert asp.creation_time.isoformat() == "2026-01-01T00:00:00+00:00"
    assert asp.last_time_used is None
    assert result.backup_codes.status == "ok"
    assert result.backup_codes.available_count == len(SECRET_CODES)
    assert result.google_request_count == 3


def test_read_only_guard_never_invokes_a_write_method() -> None:
    client = FakeSecurityClient()
    service, _, _ = security_service(client)
    read(service)
    called = set(client.method_lookups)
    assert called == set(ALLOWED_GOOGLE_METHODS)
    assert not {name.split(".")[1] for name in called} & FORBIDDEN_METHOD_NAMES


def test_read_only_guard_module_source_names_no_write_method() -> None:
    """Static guard: the service module never references a write method of the client."""

    tree = ast.parse(inspect.getsource(security_module))
    attribute_calls = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert not attribute_calls & FORBIDDEN_METHOD_NAMES
    assert ALLOWED_GOOGLE_METHODS == {"tokens.list", "asps.list", "verificationCodes.list"}


def test_empty_lists_are_ok_sections() -> None:
    client = FakeSecurityClient({"tokens": {}, "asps": {"items": []}, "verification_codes": {}})
    service, _, _ = security_service(client)
    result = read(service)
    assert result.oauth_tokens.status == "ok"
    assert result.oauth_tokens.items == ()
    assert result.app_passwords.items == ()
    assert result.backup_codes.available_count == 0


def test_missing_dwd_scope_marks_each_security_section_scope_missing() -> None:
    client = FakeSecurityClient()
    client.batch_error = RefreshError(
        "unauthorized_client: Client is unauthorized", {"error": "unauthorized_client"}
    )
    service, _, _ = security_service(client)

    result = read(service)

    assert result.two_step_verification.status == "ok"
    for section in (result.oauth_tokens, result.app_passwords, result.backup_codes):
        assert section.status == "unavailable"
        assert section.reason == "scope_missing"
    assert result.backup_codes.available_count is None
    assert client.closed is True


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (http_error(403, "insufficientPermissions"), "scope_missing"),
        (http_error(401), "scope_missing"),
        (http_error(403), "forbidden"),
        (http_error(429), "rate_limited"),
        (http_error(503), "temporarily_unavailable"),
        (http_error(404), "error"),
        (http_error(400), "error"),
    ],
)
def test_each_section_fails_independently(error: Exception, reason: str) -> None:
    responses = default_responses()
    responses["asps"] = error
    service, _, _ = security_service(FakeSecurityClient(responses))

    result = read(service)

    assert result.app_passwords.status == "unavailable"
    assert result.app_passwords.reason == reason
    assert result.oauth_tokens.status == "ok"
    assert result.backup_codes.status == "ok"
    assert result.two_step_verification.status == "ok"


def test_batch_transport_failure_is_temporarily_unavailable() -> None:
    client = FakeSecurityClient()
    client.batch_error = TimeoutError("timed out")
    service, _, _ = security_service(client)
    result = read(service)
    reasons = {
        result.oauth_tokens.reason,
        result.app_passwords.reason,
        result.backup_codes.reason,
    }
    assert reasons == {"temporarily_unavailable"}


def test_item_without_batch_callback_is_invalid_response() -> None:
    client = FakeSecurityClient()
    client.drop = {"tokens"}
    service, _, _ = security_service(client)
    result = read(service)
    assert result.oauth_tokens.status == "unavailable"
    assert result.oauth_tokens.reason == "invalid_response"
    assert result.app_passwords.status == "ok"


@pytest.mark.parametrize(
    ("section", "response"),
    [
        ("tokens", []),
        ("tokens", {"items": "nope"}),
        ("tokens", {"items": [{"displayText": "no client id"}]}),
        ("tokens", {"items": [{"clientId": "c", "scopes": "openid"}]}),
        ("tokens", {"items": [{"clientId": "c", "nativeApp": "yes"}]}),
        ("asps", {"items": [{"codeId": "42"}]}),
        ("asps", {"items": [{"codeId": True}]}),
        ("asps", {"items": [{"codeId": 1, "creationTime": "not-a-time"}]}),
        ("verification_codes", {"items": {"verificationCode": "x"}}),
        ("verification_codes", "garbage"),
    ],
)
def test_malformed_sections_fail_closed_without_affecting_others(
    section: str, response: object
) -> None:
    responses = default_responses()
    responses[section] = response
    service, _, _ = security_service(FakeSecurityClient(responses))
    result = read(service)
    sections = {
        "tokens": result.oauth_tokens,
        "asps": result.app_passwords,
        "verification_codes": result.backup_codes,
    }
    assert sections.pop(section).reason == "invalid_response"
    assert all(other.status == "ok" for other in sections.values())


def test_token_list_is_capped_and_reported_truncated() -> None:
    responses = default_responses()
    items = [token_item(f"client-{index}") for index in range(MAX_TOKENS + 3)]
    responses["tokens"] = {"items": items}
    service, _, _ = security_service(FakeSecurityClient(responses))
    result = read(service)
    assert len(result.oauth_tokens.items) == MAX_TOKENS
    assert result.oauth_tokens.truncated is True


def test_malformed_2sv_state_is_unavailable_but_other_sections_load() -> None:
    service, _, _ = security_service(lookup=FakeLookup(lookup_result(enrolled=None)))
    result = read(service)
    assert result.two_step_verification.status == "unavailable"
    assert result.two_step_verification.reason == "invalid_response"
    assert result.oauth_tokens.status == "ok"


def test_client_scope_rejection_becomes_section_state() -> None:
    service, _, _ = security_service(
        factory_error=GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
    )
    result = read(service)
    assert result.oauth_tokens.reason == "scope_missing"
    assert result.backup_codes.reason == "scope_missing"
    assert result.google_request_count == 0


@pytest.mark.parametrize(
    "code",
    [
        GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED,
        GoogleWorkspaceErrorCode.TENANT_LIFECYCLE_BLOCKED,
        GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED,
    ],
)
def test_tenant_context_failures_are_never_downgraded(code: GoogleWorkspaceErrorCode) -> None:
    service, _, _ = security_service(factory_error=GoogleWorkspaceError(code))
    with pytest.raises(GoogleWorkspaceError) as raised:
        read(service)
    assert raised.value.code == code


def test_lookup_failure_fails_the_request_before_security_reads() -> None:
    lookup = FakeLookup()
    lookup.error = GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND)
    service, factory, _ = security_service(lookup=lookup)
    with pytest.raises(GoogleWorkspaceError) as raised:
        read(service)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND
    assert factory.calls == []


def test_non_numeric_user_id_is_rejected_before_google() -> None:
    service, factory, lookup = security_service()
    with pytest.raises(GoogleWorkspaceError) as raised:
        read(service, user_id=USER_EMAIL)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID
    assert lookup.calls == []
    assert factory.calls == []


class DirectoryBatchHttp:
    """Offline httplib2 stand-in answering one Directory batch POST (no network)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, list[str]]] = []

    def close(self) -> None:
        return None

    def request(self, uri: str, method: str = "GET", body: Any = None, **_: Any) -> Any:
        content_ids = re.findall(r"Content-ID: <([^>]+)>", body)
        urls = re.findall(r"GET (\S+) HTTP/1.1", body)
        self.calls.append((uri, method, urls))
        parts = []
        for content_id, url in zip(content_ids, urls, strict=True):
            if "/tokens" in url:
                payload: dict[str, Any] = {"items": [token_item()]}
            elif "/asps" in url:
                payload = {"items": [{"codeId": 7, "name": "Synthetic"}]}
            else:
                payload = {"items": [{"kind": "admin#directory#verificationCode"}] * 3}
            parts.append(
                f"--B\r\nContent-Type: application/http\r\nContent-ID: <response-{content_id}>"
                f"\r\n\r\nHTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n"
                f"{json.dumps(payload)}\r\n"
            )
        headers = {"status": "200", "content-type": "multipart/mixed; boundary=B"}
        return Response(headers), ("".join(parts) + "--B--").encode()


def test_read_uses_the_real_directory_batch_endpoint_and_list_urls() -> None:
    http = DirectoryBatchHttp()
    client = build("admin", "directory_v1", http=http, cache_discovery=False, static_discovery=True)
    service, _, _ = security_service(client)

    result = read(service)

    assert len(http.calls) == 1
    uri, method, urls = http.calls[0]
    # The bundled directory_v1 discovery document's batchPath ("batch") on the API host.
    assert uri == "https://admin.googleapis.com/batch"
    assert method == "POST"
    paths = [url.split("?")[0] for url in urls]
    assert paths == [
        f"/admin/directory/v1/users/{USER_ID}/tokens",
        f"/admin/directory/v1/users/{USER_ID}/asps",
        f"/admin/directory/v1/users/{USER_ID}/verificationCodes",
    ]
    assert "fields=items%28kind%29" in urls[2]
    assert result.oauth_tokens.items[0].display_text == "Synthetic Calendar Sync"
    assert result.app_passwords.items[0].code_id == 7
    assert result.backup_codes.available_count == 3


# --- API ----------------------------------------------------------------------------------


def patched_service(client: FakeSecurityClient | None = None) -> GoogleWorkspaceUserSecurity:
    service, _, _ = security_service(client)
    return service


def test_endpoint_returns_allowlisted_sections_no_store_and_counts_only_audit(
    client: TestClient,
    db_session: Session,
    auth_headers: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    connector, _ = create_connector(db_session)
    caplog.set_level(logging.DEBUG)
    with patch.object(
        user_security_api.GoogleWorkspaceUserSecurity,
        "from_settings",
        return_value=patched_service(),
    ):
        response = client.post(
            SECURITY_URL.format(connector.organization_id),
            json={"user_id": USER_ID},
            headers=auth_headers,
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, max-age=0"
    body = response.json()
    assert body["read_only"] is True
    assert body["required_scope"] == DIRECTORY_USER_SECURITY_SCOPE
    assert body["two_step_verification"] == {
        "status": "ok",
        "reason": None,
        "enrolled": True,
        "enforced": False,
    }
    assert set(body["oauth_tokens"]["items"][0]) == {
        "client_id",
        "display_text",
        "anonymous",
        "native_app",
        "scopes",
    }
    assert set(body["app_passwords"]["items"][0]) == {
        "code_id",
        "name",
        "creation_time",
        "last_time_used",
    }
    assert body["backup_codes"] == {"status": "ok", "reason": None, "available_count": 4}
    assert "userKey" not in response.text
    assert "etag" not in response.text

    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.user_security.viewed")
    )
    assert event is not None
    assert event.outcome == "success"
    assert event.metadata_json["connected_app_count"] == 1
    assert event.metadata_json["asp_count"] == 1
    assert event.metadata_json["backup_codes_status"] == "ok"
    assert event.metadata_json["read_only"] is True
    audit_text = json.dumps(event.metadata_json)
    assert "synthetic.apps.googleusercontent.com" not in audit_text
    assert "Synthetic" not in audit_text
    assert USER_EMAIL not in audit_text


def test_backup_code_values_never_appear_in_response_logs_or_audit(
    client: TestClient,
    db_session: Session,
    auth_headers: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    connector, _ = create_connector(db_session)
    caplog.set_level(logging.DEBUG)
    responses = default_responses()
    # Also hide a code in an otherwise-ignored token field to prove nothing is passed through.
    responses["tokens"] = {"items": [{**token_item(), "verificationCode": SECRET_CODES[0]}]}
    with patch.object(
        user_security_api.GoogleWorkspaceUserSecurity,
        "from_settings",
        return_value=patched_service(FakeSecurityClient(responses)),
    ):
        response = client.post(
            SECURITY_URL.format(connector.organization_id),
            json={"user_id": USER_ID},
            headers=auth_headers,
        )

    assert response.status_code == 200
    assert response.json()["backup_codes"]["available_count"] == len(SECRET_CODES)
    audit_payloads = json.dumps(
        [
            {"metadata": event.metadata_json, "reason": event.reason}
            for event in db_session.scalars(select(AuditEvent)).all()
        ]
    )
    for code in SECRET_CODES:
        assert code not in response.text
        assert code not in caplog.text
        assert code not in audit_payloads
    assert "verificationCode" not in response.text


def test_endpoint_reports_scope_missing_per_section_with_200(
    client: TestClient, db_session: Session, auth_headers: dict[str, str]
) -> None:
    connector, _ = create_connector(db_session)
    fake = FakeSecurityClient()
    fake.batch_error = RefreshError("unauthorized_client", {"error": "unauthorized_client"})
    with patch.object(
        user_security_api.GoogleWorkspaceUserSecurity,
        "from_settings",
        return_value=patched_service(fake),
    ):
        response = client.post(
            SECURITY_URL.format(connector.organization_id),
            json={"user_id": USER_ID},
            headers=auth_headers,
        )
    assert response.status_code == 200
    body = response.json()
    assert body["oauth_tokens"] == {
        "status": "unavailable",
        "reason": "scope_missing",
        "items": [],
        "truncated": False,
    }
    assert body["backup_codes"]["available_count"] is None
    assert body["two_step_verification"]["status"] == "ok"
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.user_security.viewed")
    )
    assert event is not None
    assert event.metadata_json["connected_apps_reason"] == "scope_missing"


@pytest.mark.parametrize(
    ("code", "expected_status"),
    [
        (GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND, 404),
        (GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH, 502),
        (GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED, 409),
        (GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED, 429),
    ],
)
def test_endpoint_maps_request_failures_and_audits_them(
    client: TestClient,
    db_session: Session,
    auth_headers: dict[str, str],
    code: GoogleWorkspaceErrorCode,
    expected_status: int,
) -> None:
    connector, _ = create_connector(db_session)
    service = MagicMock()
    service.read.side_effect = GoogleWorkspaceError(code)
    with patch.object(
        user_security_api.GoogleWorkspaceUserSecurity, "from_settings", return_value=service
    ):
        response = client.post(
            SECURITY_URL.format(connector.organization_id),
            json={"user_id": USER_ID},
            headers=auth_headers,
        )
    assert response.status_code == expected_status
    assert response.json()["detail"]["code"] == code.value
    assert response.headers["cache-control"] == "no-store, max-age=0"
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.user_security.viewed")
    )
    assert event is not None
    assert event.outcome == "failure"
    assert event.reason == code.value


def test_endpoint_validates_user_id(
    client: TestClient, db_session: Session, auth_headers: dict[str, str]
) -> None:
    connector, _ = create_connector(db_session)
    with patch.object(user_security_api.GoogleWorkspaceUserSecurity, "from_settings") as factory:
        response = client.post(
            SECURITY_URL.format(connector.organization_id),
            json={"user_id": USER_EMAIL},
            headers=auth_headers,
        )
    assert response.status_code == 422
    factory.assert_not_called()


@pytest.mark.parametrize("membership_role", [None, "customer_user"])
def test_endpoint_requires_customer_admin_before_the_service(
    client: TestClient, db_session: Session, membership_role: str | None
) -> None:
    connector, _ = create_connector(db_session)
    email = f"security-{uuid4().hex}@example.local"
    user = add_user(db_session, email)
    if membership_role is not None:
        organization_customer: UUID | None = connector.organization.customer_id
        assert organization_customer is not None
        add_membership(db_session, user, str(organization_customer), membership_role)
    headers = login_headers(client, email)
    with patch.object(user_security_api.GoogleWorkspaceUserSecurity, "from_settings") as factory:
        response = client.post(
            SECURITY_URL.format(connector.organization_id),
            json={"user_id": USER_ID},
            headers=headers,
        )
    assert response.status_code == 403
    factory.assert_not_called()
    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "google_workspace.user_security.viewed",
            AuditEvent.outcome == "rejected",
        )
    )
    assert event is not None
