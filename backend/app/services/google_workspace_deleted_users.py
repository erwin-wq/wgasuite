from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import DIRECTORY_USER_READONLY_SCOPE
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.models import ConnectorConfig, User
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookup

logger = logging.getLogger(__name__)

# Google documents that a deleted user can be restored for up to 20 days after deletion.
# WGASuite derives only an *estimate* from the reported deletion time; Google stays
# authoritative and may refuse a restore earlier (for example after a conflicting address
# reuse) or no longer list the account.
GOOGLE_RESTORE_WINDOW = timedelta(days=20)
RESTORE_WINDOW_NOTICE = (
    "Google documents that a deleted user can be restored for up to 20 days after deletion. "
    "The end of the window shown here is an estimate from the reported deletion time; Google "
    "remains authoritative. Only a super administrator can restore a user, and a restore "
    "returns the account, not necessarily all of its data or services."
)
DELETED_USER_FIELDS = (
    "users(id,primaryEmail,customerId,name(fullName),orgUnitPath,deletionTime,"
    "isAdmin,isDelegatedAdmin),nextPageToken"
)
MAX_EXACT_MATCHES = 10
# Fallback when Google does not honour ``query`` together with ``showDeleted``: page through the
# customer's deleted-user listing and match by immutable ID. Bounded so a single lookup never
# turns into an unbounded crawl; hitting the cap fails closed instead of reporting "not deleted".
FALLBACK_PAGE_SIZE = 500
MAX_FALLBACK_PAGES = 10


@dataclass(frozen=True)
class GoogleWorkspaceDeletedUser:
    id: str
    primary_email: str
    full_name: str | None
    org_unit_path: str | None
    deletion_time: datetime | None
    restore_window_ends_at: datetime | None
    within_estimated_restore_window: bool | None
    was_super_admin: bool | None
    was_delegated_admin: bool | None


@dataclass(frozen=True)
class GoogleWorkspaceDeletedUserInventory:
    users: list[GoogleWorkspaceDeletedUser]
    next_page_token: str | None
    restore_window_notice: str = RESTORE_WINDOW_NOTICE


class GoogleWorkspaceDeletedUsers:
    """List and exactly resolve recently deleted Directory users, read-only."""

    def __init__(
        self,
        db: Session,
        client_factory: GoogleWorkspaceClientFactory,
        user_lookup: GoogleWorkspaceUserLookup,
    ) -> None:
        self.db = db
        self.client_factory = client_factory
        self.user_lookup = user_lookup

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceDeletedUsers:
        factory = GoogleWorkspaceClientFactory.from_settings(db)
        return cls(db, factory, GoogleWorkspaceUserLookup(factory))

    def list_deleted_users(
        self,
        *,
        actor: User,
        organization_id: UUID,
        page_size: int,
        page_token: str | None,
        now: datetime | None = None,
    ) -> GoogleWorkspaceDeletedUserInventory:
        customer_id = self.verified_customer_id(actor, organization_id)
        arguments: dict[str, Any] = {
            "customer": customer_id,
            "showDeleted": "true",
            "maxResults": page_size,
            "fields": DELETED_USER_FIELDS,
        }
        if page_token:
            arguments["pageToken"] = page_token
        response = self._list(actor, organization_id, arguments, paging=bool(page_token))
        users, token = self._to_users(response, customer_id, now=now)
        return GoogleWorkspaceDeletedUserInventory(users=users, next_page_token=token)

    def find_deleted_user(
        self,
        *,
        actor: User,
        organization_id: UUID,
        google_customer_id: str,
        user_id: str,
        primary_email: str,
        request_timeout_seconds: float | None = None,
        now: datetime | None = None,
    ) -> GoogleWorkspaceDeletedUser | None:
        """Resolve one deleted user by immutable ID.

        The last primary address first narrows Google's deleted-user query. The immutable ID
        decides the match: if the narrowed query does not return the ID (Google may ignore
        ``query`` with ``showDeleted``, or cap results), WGASuite pages through the customer's
        deleted listing for at most ``MAX_FALLBACK_PAGES`` pages. ``None`` means the account is
        not in Google's deleted-user inventory; an exhausted page cap raises
        ``GOOGLE_DELETED_USER_LOOKUP_INCOMPLETE`` rather than reporting "not deleted".
        """

        email = primary_email.strip().casefold()
        if not email or "@" not in email or any(ord(char) < 33 for char in email):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND)
        escaped = email.replace("\\", "\\\\").replace("'", "\\'")
        arguments: dict[str, Any] = {
            "customer": google_customer_id,
            "showDeleted": "true",
            "query": f"email='{escaped}'",
            "maxResults": MAX_EXACT_MATCHES,
            "fields": DELETED_USER_FIELDS,
        }
        response = self._list(
            actor,
            organization_id,
            arguments,
            paging=False,
            request_timeout_seconds=request_timeout_seconds,
        )
        users, _ = self._to_users(response, google_customer_id, now=now)
        match = self._match_by_id(users, user_id, email)
        if match is not None:
            return match
        page_token: str | None = None
        for _page in range(MAX_FALLBACK_PAGES):
            arguments = {
                "customer": google_customer_id,
                "showDeleted": "true",
                "maxResults": FALLBACK_PAGE_SIZE,
                "fields": DELETED_USER_FIELDS,
            }
            if page_token:
                arguments["pageToken"] = page_token
            response = self._list(
                actor,
                organization_id,
                arguments,
                paging=False,
                request_timeout_seconds=request_timeout_seconds,
            )
            users, page_token = self._to_users(response, google_customer_id, now=now)
            match = self._match_by_id(users, user_id, email)
            if match is not None:
                return match
            if page_token is None:
                return None
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_DELETED_USER_LOOKUP_INCOMPLETE)

    @staticmethod
    def _match_by_id(
        users: list[GoogleWorkspaceDeletedUser], user_id: str, email: str
    ) -> GoogleWorkspaceDeletedUser | None:
        matches = [user for user in users if user.id == user_id]
        if len(matches) > 1:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH)
        if not matches:
            return None
        match = matches[0]
        if match.primary_email.casefold() != email:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH)
        return match

    def verified_customer_id(self, actor: User, organization_id: UUID) -> str:
        connector = self.db.scalar(
            select(ConnectorConfig).where(
                ConnectorConfig.organization_id == organization_id,
                ConnectorConfig.connector_type == "google_workspace",
            )
        )
        if connector is None or not connector.admin_subject_email:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED)
        administrator = self.user_lookup.lookup(
            actor=actor,
            organization_id=organization_id,
            email=connector.admin_subject_email,
        )
        return administrator.customer_id

    def _list(
        self,
        actor: User,
        organization_id: UUID,
        arguments: dict[str, Any],
        *,
        paging: bool,
        request_timeout_seconds: float | None = None,
    ) -> Any:
        client: Any | None = None
        try:
            kwargs: dict[str, Any] = {
                "actor": actor,
                "organization_id": organization_id,
                "scopes": (DIRECTORY_USER_READONLY_SCOPE,),
            }
            if request_timeout_seconds is not None:
                kwargs["request_timeout_seconds"] = request_timeout_seconds
            client = self.client_factory.for_directory_users(**kwargs)
            return client.users().list(**arguments).execute(num_retries=0)
        except GoogleWorkspaceError:
            raise
        except HttpError as error:
            if paging and error.resp.status == 400:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_PAGE_TOKEN_INVALID
                ) from None
            raise map_google_api_error(error) from None
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            self._close_client(client, organization_id)

    @classmethod
    def _to_users(
        cls, response: Any, customer_id: str, *, now: datetime | None
    ) -> tuple[list[GoogleWorkspaceDeletedUser], str | None]:
        if not isinstance(response, dict):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        raw_users = response.get("users", [])
        if not isinstance(raw_users, list):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        reference = now or datetime.now(UTC)
        users = [cls._to_user(item, customer_id, reference) for item in raw_users]
        token = response.get("nextPageToken")
        return users, token if isinstance(token, str) and token else None

    @classmethod
    def _to_user(
        cls, value: Any, customer_id: str, now: datetime
    ) -> GoogleWorkspaceDeletedUser:
        if not isinstance(value, dict):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        google_id = value.get("id")
        primary_email = value.get("primaryEmail")
        if not isinstance(google_id, str) or not google_id or not isinstance(primary_email, str):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        # Every listing is requested with ``customer=<verified customer ID>`` through the tenant's
        # own delegated credentials, so Google already scopes the records to that customer. A
        # record that omits ``customerId`` is therefore accepted; one that reports a *different*
        # customer is still a tenant mismatch and fails the whole response closed.
        reported_customer = value.get("customerId")
        if reported_customer is not None and reported_customer != customer_id:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
        name = value.get("name") if isinstance(value.get("name"), dict) else {}
        deletion_time = cls._optional_datetime(value.get("deletionTime"))
        window_end = deletion_time + GOOGLE_RESTORE_WINDOW if deletion_time else None
        return GoogleWorkspaceDeletedUser(
            id=google_id,
            primary_email=primary_email,
            full_name=cls._optional_string(name.get("fullName")),
            org_unit_path=cls._optional_string(value.get("orgUnitPath")),
            deletion_time=deletion_time,
            restore_window_ends_at=window_end,
            within_estimated_restore_window=(window_end > now) if window_end else None,
            was_super_admin=cls._optional_bool(value.get("isAdmin")),
            was_delegated_admin=cls._optional_bool(value.get("isDelegatedAdmin")),
        )

    @staticmethod
    def _optional_string(value: Any) -> str | None:
        return value if isinstance(value, str) and value.strip() else None

    @staticmethod
    def _optional_bool(value: Any) -> bool | None:
        return value if isinstance(value, bool) else None

    @staticmethod
    def _optional_datetime(value: Any) -> datetime | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR) from None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)

    @staticmethod
    def _close_client(client: Any | None, organization_id: UUID) -> None:
        if client is None:
            return
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                logger.warning(
                    "Closing deleted-user inventory client failed organization_id=%s",
                    organization_id,
                )
