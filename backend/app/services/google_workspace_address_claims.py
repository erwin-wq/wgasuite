"""Address helpers shared by the guarded user-alias and group-alias workflows.

Each workflow keeps its own authorization, target resolution, scopes and error codes. These
helpers only centralize the address normalization, verified-domain eligibility and the
recently-deleted-user reservation read, so the two alias families cannot drift apart.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol
from uuid import UUID

from app.connectors.google_workspace_credentials import DIRECTORY_USER_READONLY_SCOPE
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.models import User

logger = logging.getLogger(__name__)

DELETED_USER_FIELDS = "users(id,primaryEmail,customerId,aliases,nonEditableAliases,deletionTime)"


class _DirectoryUsersClientFactory(Protocol):
    def for_directory_users(self, **kwargs: Any) -> Any: ...


class _DomainInventorySource(Protocol):
    def list_inventory(self, *, actor: User, organization_id: UUID) -> Any: ...


def normalize_alias_address(value: Any, *, invalid_code: GoogleWorkspaceErrorCode) -> str:
    """Return the case-folded address or fail closed with the caller's input error code."""

    if not isinstance(value, str):
        raise GoogleWorkspaceError(invalid_code)
    normalized = value.strip().casefold()
    if (
        not normalized
        or len(normalized) > 254
        or normalized.count("@") != 1
        or not normalized.rsplit("@", 1)[0]
        or "." not in normalized.rsplit("@", 1)[1]
        or any(character.isspace() for character in normalized)
    ):
        raise GoogleWorkspaceError(invalid_code)
    return normalized


def eligible_alias_domains(
    domains: _DomainInventorySource, *, actor: User, organization_id: UUID
) -> list[str]:
    """Only verified primary and secondary domains can receive editable aliases."""

    inventory = domains.list_inventory(actor=actor, organization_id=organization_id)
    return sorted(
        domain.name.casefold()
        for domain in inventory.domains
        if domain.kind in {"primary", "secondary"} and domain.verified is True
    )


def ensure_no_deleted_user_reserves_address(
    client_factory: _DirectoryUsersClientFactory,
    *,
    actor: User,
    organization_id: UUID,
    google_customer_id: str,
    address: str,
    conflict_code: GoogleWorkspaceErrorCode,
) -> None:
    """Reject an address that a recently deleted user of the same customer still reserves."""

    client: Any | None = None
    try:
        client = client_factory.for_directory_users(
            actor=actor,
            organization_id=organization_id,
            scopes=(DIRECTORY_USER_READONLY_SCOPE,),
        )
        response = (
            client.users()
            .list(
                customer=google_customer_id,
                showDeleted="true",
                query=f"email='{address}'",
                maxResults=2,
                fields=DELETED_USER_FIELDS,
            )
            .execute(num_retries=0)
        )
        values = response.get("users", []) if isinstance(response, dict) else None
        if not isinstance(values, list):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        for value in values:
            if not isinstance(value, dict) or value.get("customerId") != google_customer_id:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
            addresses = [
                value.get("primaryEmail"),
                *value.get("aliases", []),
                *value.get("nonEditableAliases", []),
            ]
            if any(isinstance(item, str) and item.casefold() == address for item in addresses):
                raise GoogleWorkspaceError(conflict_code)
    except GoogleWorkspaceError:
        raise
    except Exception as error:
        raise map_google_api_error(error) from None
    finally:
        close_directory_client(client, organization_id)


def close_directory_client(client: Any | None, organization_id: UUID) -> None:
    if client is None:
        return
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            logger.warning(
                "Closing Directory address-check client failed organization_id=%s",
                organization_id,
            )
