from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from googleapiclient.errors import HttpError
from sqlalchemy.orm import Session

from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import DIRECTORY_USER_READONLY_SCOPE
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.models import User

logger = logging.getLogger(__name__)

USER_LOOKUP_FIELDS = (
    "id,primaryEmail,customerId,name(fullName,givenName,familyName,displayName),"
    "aliases,nonEditableAliases,suspended,archived,"
    "orgUnitPath,isMailboxSetup,isAdmin,isDelegatedAdmin,isGuestUser,creationTime,lastLoginTime,"
    "suspensionReason,deletionTime,changePasswordAtNextLogin,isEnrolledIn2Sv,isEnforcedIn2Sv,"
    "organizations(primary,name,department,title,location),"
    "relations(type,value),phones(type,value,primary),emails(type,address,primary)"
)
MatchType = Literal["primary_email", "alias", "non_editable_alias", "immutable_id"]
ProfileFieldStatus = Literal[
    "available", "not_configured", "unavailable", "withheld", "unsupported"
]


@dataclass(frozen=True)
class GoogleWorkspaceUserProfileValue:
    status: ProfileFieldStatus
    value: str | bool | None = None


@dataclass(frozen=True)
class GoogleWorkspaceUserProfileContact:
    value: str
    type: str
    primary: bool


@dataclass(frozen=True)
class GoogleWorkspaceUserProfileContacts:
    status: ProfileFieldStatus
    items: list[GoogleWorkspaceUserProfileContact]


@dataclass(frozen=True)
class GoogleWorkspaceUserProfile:
    first_name: GoogleWorkspaceUserProfileValue
    last_name: GoogleWorkspaceUserProfileValue
    display_name: GoogleWorkspaceUserProfileValue
    employee_id: GoogleWorkspaceUserProfileValue
    department: GoogleWorkspaceUserProfileValue
    job_title: GoogleWorkspaceUserProfileValue
    manager: GoogleWorkspaceUserProfileValue
    organization_name: GoogleWorkspaceUserProfileValue
    organization_location: GoogleWorkspaceUserProfileValue
    work_phones: GoogleWorkspaceUserProfileContacts
    work_emails: GoogleWorkspaceUserProfileContacts
    recovery_email: GoogleWorkspaceUserProfileValue
    recovery_phone: GoogleWorkspaceUserProfileValue
    password_change_required: GoogleWorkspaceUserProfileValue


@dataclass(frozen=True)
class GoogleWorkspaceUserLookupResult:
    id: str
    customer_id: str
    full_name: str | None
    primary_email: str
    aliases: list[str]
    non_editable_aliases: list[str]
    suspended: bool
    archived: bool | None
    org_unit_path: str | None
    is_mailbox_setup: bool | None
    matched_by: MatchType
    is_super_admin: bool | None = None
    is_delegated_admin: bool | None = None
    creation_time: datetime | None = None
    last_login_time: datetime | None = None
    suspension_reason: str | None = None
    deletion_time: datetime | None = None
    is_guest_user: bool | None = None
    # 2-Step Verification state (DIR-001.4 security panel). Google omits false-valued booleans
    # from partial responses, so an absent value of these explicitly requested fields is false;
    # an explicit malformed value stays unknown (None).
    is_enrolled_in_2sv: bool | None = None
    is_enforced_in_2sv: bool | None = None
    # Internal mutation services construct this shared identity result without profile data.
    # The exact-lookup service always supplies it and the public response schema requires it.
    profile: GoogleWorkspaceUserProfile | None = None


class GoogleWorkspaceUserLookup:
    """Resolve one exact Directory user without persisting profile data."""

    def __init__(self, client_factory: GoogleWorkspaceClientFactory) -> None:
        self.client_factory = client_factory

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceUserLookup:
        return cls(GoogleWorkspaceClientFactory.from_settings(db))

    def lookup(
        self,
        *,
        actor: User,
        organization_id: UUID,
        email: str,
    ) -> GoogleWorkspaceUserLookupResult:
        normalized_email = email.strip().casefold()
        google_client: Any | None = None
        try:
            google_client = self.client_factory.for_organization(
                actor=actor,
                organization_id=organization_id,
                service="admin",
                version="directory_v1",
                scopes=[DIRECTORY_USER_READONLY_SCOPE],
            )
            response = (
                google_client.users()
                .get(
                    userKey=email,
                    projection="full",
                    viewType="admin_view",
                    fields=USER_LOOKUP_FIELDS,
                )
                .execute(num_retries=0)
            )
            result = self._to_result(response, normalized_email)
            self.client_factory.assert_verified_customer_id(
                organization_id=organization_id,
                observed_customer_id=result.customer_id,
            )
            return result
        except GoogleWorkspaceError:
            raise
        except HttpError as error:
            if error.resp.status == 404:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND
                ) from None
            raise map_google_api_error(error) from None
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            if google_client is not None:
                close = getattr(google_client, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        logger.warning(
                            "Closing Google user lookup client failed organization_id=%s",
                            organization_id,
                        )

    def lookup_by_id(
        self,
        *,
        actor: User,
        organization_id: UUID,
        user_id: str,
    ) -> GoogleWorkspaceUserLookupResult:
        """Resolve one Directory user by immutable ID and verify the returned identity."""
        normalized_id = user_id.strip()
        google_client: Any | None = None
        try:
            google_client = self.client_factory.for_directory_users(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_USER_READONLY_SCOPE,),
            )
            response = (
                google_client.users()
                .get(
                    userKey=normalized_id,
                    projection="full",
                    viewType="admin_view",
                    fields=USER_LOOKUP_FIELDS,
                )
                .execute(num_retries=0)
            )
            result = self._to_result(response, None)
            if result.id != normalized_id:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH)
            self.client_factory.assert_verified_customer_id(
                organization_id=organization_id,
                observed_customer_id=result.customer_id,
            )
            return result
        except GoogleWorkspaceError:
            raise
        except HttpError as error:
            if error.resp.status == 404:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND
                ) from None
            raise map_google_api_error(error) from None
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            if google_client is not None:
                close = getattr(google_client, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        logger.warning(
                            "Closing Google user lookup client failed organization_id=%s",
                            organization_id,
                        )

    @staticmethod
    def _to_result(
        response: Any, searched_email: str | None
    ) -> GoogleWorkspaceUserLookupResult:
        if not isinstance(response, dict):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)

        google_user_id = response.get("id")
        primary_email = response.get("primaryEmail")
        customer_id = response.get("customerId")
        if (
            not isinstance(google_user_id, str)
            or not isinstance(primary_email, str)
            or not isinstance(customer_id, str)
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)

        aliases = GoogleWorkspaceUserLookup._string_list(response.get("aliases"))
        non_editable_aliases = GoogleWorkspaceUserLookup._string_list(
            response.get("nonEditableAliases")
        )
        matched_by: MatchType = "immutable_id"
        if searched_email is not None:
            matched_by = GoogleWorkspaceUserLookup._match_type(
                searched_email,
                primary_email,
                aliases,
                non_editable_aliases,
            )

        name = response.get("name")
        full_name = name.get("fullName") if isinstance(name, dict) else None
        if not isinstance(full_name, str) or not full_name.strip():
            full_name = None

        org_unit_path = response.get("orgUnitPath")
        if not isinstance(org_unit_path, str) or not org_unit_path.strip():
            org_unit_path = None

        archived = response.get("archived")
        mailbox_setup = response.get("isMailboxSetup")
        is_admin = response.get("isAdmin")
        is_delegated_admin = response.get("isDelegatedAdmin")
        is_guest_user = response.get("isGuestUser", False)
        enrolled_2sv = response.get("isEnrolledIn2Sv", False)
        enforced_2sv = response.get("isEnforcedIn2Sv", False)
        profile = GoogleWorkspaceUserLookup._profile(response)
        return GoogleWorkspaceUserLookupResult(
            id=google_user_id,
            customer_id=customer_id,
            full_name=full_name,
            primary_email=primary_email,
            aliases=aliases,
            non_editable_aliases=non_editable_aliases,
            suspended=response.get("suspended") is True,
            archived=archived if isinstance(archived, bool) else None,
            org_unit_path=org_unit_path,
            is_mailbox_setup=mailbox_setup if isinstance(mailbox_setup, bool) else None,
            matched_by=matched_by,
            is_super_admin=is_admin if isinstance(is_admin, bool) else None,
            is_delegated_admin=(
                is_delegated_admin if isinstance(is_delegated_admin, bool) else None
            ),
            # Google omits false-valued scalar booleans from some partial responses. Because
            # isGuestUser is explicitly requested above, an absent value is the documented
            # default false; an explicit malformed/null value remains unknown and fails closed
            # in mutation eligibility checks.
            is_guest_user=(is_guest_user if isinstance(is_guest_user, bool) else None),
            is_enrolled_in_2sv=enrolled_2sv if isinstance(enrolled_2sv, bool) else None,
            is_enforced_in_2sv=enforced_2sv if isinstance(enforced_2sv, bool) else None,
            creation_time=GoogleWorkspaceUserLookup._optional_datetime(
                response.get("creationTime")
            ),
            last_login_time=GoogleWorkspaceUserLookup._optional_datetime(
                response.get("lastLoginTime")
            ),
            suspension_reason=(
                response["suspensionReason"]
                if isinstance(response.get("suspensionReason"), str)
                and response["suspensionReason"].strip()
                else None
            ),
            deletion_time=GoogleWorkspaceUserLookup._optional_datetime(
                response.get("deletionTime")
            ),
            profile=profile,
        )

    @staticmethod
    def _profile(response: dict[str, Any]) -> GoogleWorkspaceUserProfile:
        name = response.get("name")
        name = name if isinstance(name, dict) else {}
        organization = GoogleWorkspaceUserLookup._primary_record(
            response.get("organizations")
        )
        manager = GoogleWorkspaceUserLookup._typed_value(
            response.get("relations"), "manager", "value"
        )
        password_change = response.get("changePasswordAtNextLogin", False)
        if not isinstance(password_change, bool):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)

        return GoogleWorkspaceUserProfile(
            first_name=GoogleWorkspaceUserLookup._text_value(name.get("givenName")),
            last_name=GoogleWorkspaceUserLookup._text_value(name.get("familyName")),
            display_name=GoogleWorkspaceUserLookup._text_value(name.get("displayName")),
            # Google externalIds are not an authoritative employee-ID contract. Do not guess.
            employee_id=GoogleWorkspaceUserProfileValue(status="unsupported"),
            department=GoogleWorkspaceUserLookup._text_value(organization.get("department")),
            job_title=GoogleWorkspaceUserLookup._text_value(organization.get("title")),
            manager=GoogleWorkspaceUserLookup._text_value(manager),
            organization_name=GoogleWorkspaceUserLookup._text_value(
                organization.get("name")
            ),
            organization_location=GoogleWorkspaceUserLookup._text_value(
                organization.get("location")
            ),
            work_phones=GoogleWorkspaceUserLookup._work_contacts(
                response.get("phones"), "value"
            ),
            work_emails=GoogleWorkspaceUserLookup._work_contacts(
                response.get("emails"), "address"
            ),
            # Recovery values are intentionally neither requested nor returned. Customer-admin
            # access alone is not a reviewed authorization policy for account-recovery data.
            recovery_email=GoogleWorkspaceUserProfileValue(status="withheld"),
            recovery_phone=GoogleWorkspaceUserProfileValue(status="withheld"),
            password_change_required=GoogleWorkspaceUserProfileValue(
                status="available", value=password_change
            ),
        )

    @staticmethod
    def _text_value(value: Any) -> GoogleWorkspaceUserProfileValue:
        if isinstance(value, str) and value.strip():
            return GoogleWorkspaceUserProfileValue(status="available", value=value.strip())
        return GoogleWorkspaceUserProfileValue(status="not_configured")

    @staticmethod
    def _primary_record(value: Any) -> dict[str, Any]:
        if not isinstance(value, list):
            return {}
        records = [item for item in value if isinstance(item, dict)]
        fallback = records[0] if records else {}
        return next(
            (item for item in records if item.get("primary") is True), fallback
        )

    @staticmethod
    def _typed_value(value: Any, expected_type: str, field: str) -> Any:
        if not isinstance(value, list):
            return None
        for item in value:
            if isinstance(item, dict) and item.get("type") == expected_type:
                return item.get(field)
        return None

    @staticmethod
    def _work_contacts(value: Any, field: str) -> GoogleWorkspaceUserProfileContacts:
        if not isinstance(value, list):
            return GoogleWorkspaceUserProfileContacts(status="not_configured", items=[])
        contacts: list[GoogleWorkspaceUserProfileContact] = []
        for item in value:
            if not isinstance(item, dict) or item.get("type") != "work":
                continue
            contact_value = item.get(field)
            if not isinstance(contact_value, str) or not contact_value.strip():
                continue
            contacts.append(
                GoogleWorkspaceUserProfileContact(
                    value=contact_value.strip(), type="work", primary=item.get("primary") is True
                )
            )
        return GoogleWorkspaceUserProfileContacts(
            status="available" if contacts else "not_configured", items=contacts
        )

    @staticmethod
    def _optional_datetime(value: Any) -> datetime | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR) from None

    @staticmethod
    def _string_list(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [item for item in value if isinstance(item, str)]

    @staticmethod
    def _match_type(
        searched_email: str,
        primary_email: str,
        aliases: list[str],
        non_editable_aliases: list[str],
    ) -> MatchType:
        if searched_email == primary_email.casefold():
            return "primary_email"
        if any(searched_email == alias.casefold() for alias in aliases):
            return "alias"
        if any(searched_email == alias.casefold() for alias in non_editable_aliases):
            return "non_editable_alias"
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH)
