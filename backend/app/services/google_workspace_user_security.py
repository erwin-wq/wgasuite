"""DIR-001.4 read-only security overview for one verified Directory user.

Reads, for one user identified by immutable ID:

* 2-Step Verification enrollment/enforcement from the existing read-only ``users.get`` lookup
  (``admin.directory.user.readonly``), which also verifies the user's identity and customer;
* connected OAuth apps (``tokens.list``), app-specific passwords (``asps.list``) and the number
  of available backup verification codes (``verificationCodes.list``), sent as one Directory
  batch request with the isolated ``admin.directory.user.security`` scope.

Google has no read-only variant of ``admin.directory.user.security``: the same grant authorizes
token revocation, ASP deletion and backup-code generation/invalidation. This module therefore only
ever calls the three ``list`` methods (guarded by tests), with retries disabled, and persists
nothing.

Backup verification codes are secrets. The request asks Google only for ``items(kind)`` so the
code values are not even sent over the wire, and the code below only counts items: no code value
is ever read, returned, logged or audited, even if Google ignored the field mask.

Each of the four sections is independent: a missing scope, a permission error or a transient
failure in one section yields an explicit ``unavailable`` state with a reason instead of failing
the whole response. Only failures that make the user or tenant unverifiable (lookup errors,
tenant-context failures) fail the request.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.orm import Session

from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import DIRECTORY_USER_SECURITY_SCOPE
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.models import User
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookup

logger = logging.getLogger(__name__)

# One batch of three list calls; small enough to finish well within one HTTP timeout.
SECURITY_BATCH_TIMEOUT_SECONDS = 20.0
# Google returns these lists unpaginated. A defensive cap keeps responses bounded; anything above
# it is reported as truncated rather than silently dropped.
MAX_TOKENS = 500
MAX_ASPS = 500
MAX_SCOPES_PER_TOKEN = 200
MAX_TEXT_LENGTH = 500

# Explicit response field masks. Token and ASP masks omit ``userKey`` echoes, etags and kinds.
# The verification-code mask asks only for ``kind`` so Google never sends the code values.
TOKEN_FIELDS = "items(clientId,displayText,anonymous,nativeApp,scopes)"
ASP_FIELDS = "items(codeId,name,creationTime,lastTimeUsed)"
VERIFICATION_CODE_FIELDS = "items(kind)"

# The only Google methods this module may call. Asserted by tests (dynamic and static guards).
ALLOWED_GOOGLE_METHODS = frozenset(
    {"tokens.list", "asps.list", "verificationCodes.list"}
)

SectionStatus = Literal["ok", "unavailable"]
UnavailableReason = Literal[
    "scope_missing",
    "forbidden",
    "rate_limited",
    "temporarily_unavailable",
    "invalid_response",
    "error",
]

_SECTION_IDS = ("tokens", "asps", "verification_codes")


@dataclass(frozen=True)
class SecurityUser:
    id: str
    primary_email: str
    full_name: str | None


@dataclass(frozen=True)
class TwoStepVerificationState:
    status: SectionStatus
    reason: UnavailableReason | None
    enrolled: bool | None
    enforced: bool | None


@dataclass(frozen=True)
class OAuthTokenGrant:
    client_id: str
    display_text: str | None
    anonymous: bool
    native_app: bool
    scopes: tuple[str, ...]


@dataclass(frozen=True)
class OAuthTokenSection:
    status: SectionStatus
    reason: UnavailableReason | None
    items: tuple[OAuthTokenGrant, ...]
    truncated: bool


@dataclass(frozen=True)
class AppPassword:
    code_id: int
    name: str | None
    creation_time: datetime | None
    last_time_used: datetime | None


@dataclass(frozen=True)
class AppPasswordSection:
    status: SectionStatus
    reason: UnavailableReason | None
    items: tuple[AppPassword, ...]
    truncated: bool


@dataclass(frozen=True)
class BackupCodeSection:
    """Only a count: backup code values are never read or returned."""

    status: SectionStatus
    reason: UnavailableReason | None
    available_count: int | None


@dataclass(frozen=True)
class UserSecurityOverview:
    user: SecurityUser
    two_step_verification: TwoStepVerificationState
    oauth_tokens: OAuthTokenSection
    app_passwords: AppPasswordSection
    backup_codes: BackupCodeSection
    google_request_count: int


class _InvalidSecurityResponse(Exception):
    """Raised by a parser for a malformed list response; never carries response content."""


class GoogleWorkspaceUserSecurity:
    """Read one verified user's security state without persisting or exposing secrets."""

    def __init__(
        self,
        client_factory: GoogleWorkspaceClientFactory,
        user_lookup: GoogleWorkspaceUserLookup,
    ) -> None:
        self.client_factory = client_factory
        self.user_lookup = user_lookup

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceUserSecurity:
        factory = GoogleWorkspaceClientFactory.from_settings(db)
        return cls(factory, GoogleWorkspaceUserLookup(factory))

    def read(self, *, actor: User, organization_id: UUID, user_id: str) -> UserSecurityOverview:
        normalized_id = user_id.strip()
        if not normalized_id.isdigit() or len(normalized_id) > 30:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID)
        # Verifies immutable ID and customer with the read-only user scope; any failure here
        # fails the whole request because the target is not proven to belong to the tenant.
        user = self.user_lookup.lookup_by_id(
            actor=actor, organization_id=organization_id, user_id=normalized_id
        )
        two_step = self._two_step_state(user.is_enrolled_in_2sv, user.is_enforced_in_2sv)

        outcomes: dict[str, tuple[Any, Exception | None]] = {}
        request_count = 0
        client: Any | None = None
        try:
            try:
                client = self.client_factory.for_user_security_reads(
                    actor=actor,
                    organization_id=organization_id,
                    scopes=(DIRECTORY_USER_SECURITY_SCOPE,),
                    request_timeout_seconds=SECURITY_BATCH_TIMEOUT_SECONDS,
                )
            except GoogleWorkspaceError as error:
                if not self._is_section_error(error):
                    raise
                section_failure: Exception = error
            else:
                request_count = len(_SECTION_IDS)
                section_failure = self._run_batch(client, normalized_id, outcomes)
        finally:
            self._close_client(client, organization_id)

        if section_failure is not None:
            for section_id in _SECTION_IDS:
                outcomes.setdefault(section_id, (None, section_failure))

        return UserSecurityOverview(
            user=SecurityUser(
                id=user.id, primary_email=user.primary_email, full_name=user.full_name
            ),
            two_step_verification=two_step,
            oauth_tokens=self._token_section(outcomes.get("tokens")),
            app_passwords=self._asp_section(outcomes.get("asps")),
            backup_codes=self._backup_code_section(outcomes.get("verification_codes")),
            google_request_count=request_count,
        )

    # --- Google calls ---------------------------------------------------------------------

    def _run_batch(
        self,
        client: Any,
        user_id: str,
        outcomes: dict[str, tuple[Any, Exception | None]],
    ) -> Exception | None:
        """Send the three list calls as one Directory batch. Returns a batch-level failure.

        Per-item failures are recorded per section. A failure of the batch HTTP request itself
        (transport, refresh/delegation rejection, batch status) applies to every section that
        has no outcome yet. Nothing is retried.
        """

        def record(request_id: str, response: Any, exception: Exception | None) -> None:
            if request_id in _SECTION_IDS and request_id not in outcomes:
                outcomes[request_id] = (response, exception)

        try:
            batch = client.new_batch_http_request(callback=record)
            batch.add(
                client.tokens().list(userKey=user_id, fields=TOKEN_FIELDS),
                request_id="tokens",
            )
            batch.add(
                client.asps().list(userKey=user_id, fields=ASP_FIELDS),
                request_id="asps",
            )
            batch.add(
                client.verificationCodes().list(
                    userKey=user_id, fields=VERIFICATION_CODE_FIELDS
                ),
                request_id="verification_codes",
            )
            batch.execute()
        except Exception as error:  # noqa: BLE001 - classified per section, never re-raised raw
            return error
        # A batch item without a callback is treated as an invalid response for that section.
        for section_id in _SECTION_IDS:
            outcomes.setdefault(section_id, (None, _InvalidSecurityResponse()))
        return None

    # --- section builders -----------------------------------------------------------------

    def _token_section(
        self, outcome: tuple[Any, Exception | None] | None
    ) -> OAuthTokenSection:
        response, reason = self._unwrap(outcome)
        if reason is not None:
            return OAuthTokenSection("unavailable", reason, (), False)
        try:
            raw_items = self._items(response)
            grants = tuple(self._token(item) for item in raw_items[:MAX_TOKENS])
        except _InvalidSecurityResponse:
            return OAuthTokenSection("unavailable", "invalid_response", (), False)
        return OAuthTokenSection("ok", None, grants, len(raw_items) > MAX_TOKENS)

    def _asp_section(self, outcome: tuple[Any, Exception | None] | None) -> AppPasswordSection:
        response, reason = self._unwrap(outcome)
        if reason is not None:
            return AppPasswordSection("unavailable", reason, (), False)
        try:
            raw_items = self._items(response)
            passwords = tuple(self._asp(item) for item in raw_items[:MAX_ASPS])
        except _InvalidSecurityResponse:
            return AppPasswordSection("unavailable", "invalid_response", (), False)
        return AppPasswordSection("ok", None, passwords, len(raw_items) > MAX_ASPS)

    def _backup_code_section(
        self, outcome: tuple[Any, Exception | None] | None
    ) -> BackupCodeSection:
        response, reason = self._unwrap(outcome)
        if reason is not None:
            return BackupCodeSection("unavailable", reason, None)
        try:
            # Count only. Never read, copy or format an item: the items are secrets.
            count = len(self._items(response))
        except _InvalidSecurityResponse:
            return BackupCodeSection("unavailable", "invalid_response", None)
        return BackupCodeSection("ok", None, count)

    @staticmethod
    def _two_step_state(enrolled: bool | None, enforced: bool | None) -> TwoStepVerificationState:
        if not isinstance(enrolled, bool) or not isinstance(enforced, bool):
            return TwoStepVerificationState("unavailable", "invalid_response", None, None)
        return TwoStepVerificationState("ok", None, enrolled, enforced)

    # --- parsing --------------------------------------------------------------------------

    def _unwrap(
        self, outcome: tuple[Any, Exception | None] | None
    ) -> tuple[Any, UnavailableReason | None]:
        if outcome is None:
            return None, "invalid_response"
        response, exception = outcome
        if exception is None:
            return response, None
        return None, self._reason(exception)

    @staticmethod
    def _items(response: Any) -> list[Any]:
        if not isinstance(response, dict):
            raise _InvalidSecurityResponse()
        items = response.get("items", [])
        if items is None:
            return []
        if not isinstance(items, list):
            raise _InvalidSecurityResponse()
        return items

    @classmethod
    def _token(cls, item: Any) -> OAuthTokenGrant:
        if not isinstance(item, dict):
            raise _InvalidSecurityResponse()
        client_id = cls._text(item.get("clientId"))
        if client_id is None:
            raise _InvalidSecurityResponse()
        scopes = item.get("scopes", [])
        if scopes is None:
            scopes = []
        if not isinstance(scopes, list) or not all(isinstance(scope, str) for scope in scopes):
            raise _InvalidSecurityResponse()
        anonymous = item.get("anonymous", False)
        native_app = item.get("nativeApp", False)
        if not isinstance(anonymous, bool) or not isinstance(native_app, bool):
            raise _InvalidSecurityResponse()
        return OAuthTokenGrant(
            client_id=client_id,
            display_text=cls._text(item.get("displayText")),
            anonymous=anonymous,
            native_app=native_app,
            scopes=tuple(scope[:MAX_TEXT_LENGTH] for scope in scopes[:MAX_SCOPES_PER_TOKEN]),
        )

    @classmethod
    def _asp(cls, item: Any) -> AppPassword:
        if not isinstance(item, dict):
            raise _InvalidSecurityResponse()
        code_id = item.get("codeId")
        if isinstance(code_id, bool) or not isinstance(code_id, int):
            raise _InvalidSecurityResponse()
        return AppPassword(
            code_id=code_id,
            name=cls._text(item.get("name")),
            creation_time=cls._epoch_millis(item.get("creationTime")),
            last_time_used=cls._epoch_millis(item.get("lastTimeUsed")),
        )

    @staticmethod
    def _text(value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise _InvalidSecurityResponse()
        stripped = value.strip()
        return stripped[:MAX_TEXT_LENGTH] if stripped else None

    @staticmethod
    def _epoch_millis(value: Any) -> datetime | None:
        """Google encodes ASP times as int64 milliseconds (JSON string); 0 means never."""

        if value is None:
            return None
        if isinstance(value, bool):
            raise _InvalidSecurityResponse()
        try:
            millis = int(value)
        except (TypeError, ValueError):
            raise _InvalidSecurityResponse() from None
        if millis <= 0:
            return None
        try:
            return datetime.fromtimestamp(millis / 1000, tz=UTC)
        except (OverflowError, OSError, ValueError):
            raise _InvalidSecurityResponse() from None

    # --- error classification -------------------------------------------------------------

    @staticmethod
    def _is_section_error(error: GoogleWorkspaceError) -> bool:
        """Client-construction errors that only affect the security sections.

        Tenant-context failures (access denied, recovery lockdown, lifecycle block, missing
        connector) are never downgraded to a section state.
        """

        return error.code in {
            GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION,
            GoogleWorkspaceErrorCode.DELEGATION_REJECTED,
            GoogleWorkspaceErrorCode.GOOGLE_UNAUTHORIZED,
        }

    @staticmethod
    def _reason(error: Exception) -> UnavailableReason:
        if isinstance(error, _InvalidSecurityResponse):
            return "invalid_response"
        # A 404 maps to a generic code and ends up as "error": the user was verified a moment
        # ago, so a missing resource here is not something to explain by guessing.
        code = map_google_api_error(error).code
        if code in {
            GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION,
            GoogleWorkspaceErrorCode.DELEGATION_REJECTED,
            GoogleWorkspaceErrorCode.GOOGLE_UNAUTHORIZED,
        }:
            return "scope_missing"
        if code == GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN:
            return "forbidden"
        if code == GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED:
            return "rate_limited"
        if code in {
            GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT,
            GoogleWorkspaceErrorCode.GOOGLE_NETWORK_ERROR,
            GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE,
        }:
            return "temporarily_unavailable"
        return "error"

    @staticmethod
    def _close_client(client: Any | None, organization_id: UUID) -> None:
        if client is None:
            return
        try:
            close = getattr(client, "close", None)
            if callable(close):
                close()
        except Exception:
            logger.warning(
                "User-security client close failed organization_id=%s", organization_id
            )
