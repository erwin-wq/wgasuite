"""Address helpers shared by the guarded user-alias, group-alias and group-creation workflows.

Each workflow keeps its own authorization, target resolution, scopes and error codes. These
helpers only centralize the address normalization, verified-domain eligibility, the
recently-deleted-user reservation read and the local group-alias claim check, so user creation,
rename and the two alias families cannot drift apart.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_credentials import DIRECTORY_USER_READONLY_SCOPE
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.models import (
    GoogleWorkspaceGroupAliasConfirmation,
    GoogleWorkspaceGroupChangeConfirmation,
    User,
)
from app.services.google_workspace_mutation_safety import confirmation_claim_is_active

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
                query=f"email='{quote_directory_query_value(address)}'",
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


def quote_directory_query_value(value: str) -> str:
    """Escape a value placed inside single quotes of a Directory ``users.list`` query.

    Normalization allows ``'`` in local parts (``o'brien@example.com``); backslashes are escaped
    first so the quote escape cannot be undone.
    """

    return value.replace("\\", "\\\\").replace("'", "\\'")


def group_alias_claim_exists(
    db: Session,
    *,
    organization_id: UUID,
    address: str,
    exclude_group_google_id: str | None = None,
) -> bool:
    """Whether a pending or unresolved group-alias or group-creation row claims ``address``.

    Callers hold the shared ``address:<address>`` advisory lock, so the check and their own claim
    are serialized with group-alias and group-creation previews. ``exclude_group_google_id`` only
    excludes the caller's own group-alias rows.
    """

    key = address.strip().casefold()
    if group_creation_claim_exists(db, organization_id=organization_id, address=key):
        return True

    statement = select(GoogleWorkspaceGroupAliasConfirmation).where(
        GoogleWorkspaceGroupAliasConfirmation.organization_id == organization_id,
        GoogleWorkspaceGroupAliasConfirmation.alias_key == key,
    )
    if exclude_group_google_id is not None:
        statement = statement.where(
            GoogleWorkspaceGroupAliasConfirmation.group_google_id != exclude_group_google_id
        )
    return any(
        confirmation_claim_is_active(row.status, row.expires_at)
        for row in db.scalars(statement).all()
    )


def group_creation_claim_exists(db: Session, *, organization_id: UUID, address: str) -> bool:
    """Whether a pending or unresolved DIR-002.2 group creation claims ``address``.

    An executing or unknown DIR-002.3 group deletion also keeps the deleted group's primary
    address claimed: the address only becomes free once the deletion is observed.
    """

    rows = db.scalars(
        select(GoogleWorkspaceGroupChangeConfirmation).where(
            GoogleWorkspaceGroupChangeConfirmation.organization_id == organization_id,
            GoogleWorkspaceGroupChangeConfirmation.operation == "group_create",
            GoogleWorkspaceGroupChangeConfirmation.group_email_key == address.strip().casefold(),
        )
    ).all()
    if any(confirmation_claim_is_active(row.status, row.expires_at) for row in rows):
        return True
    return group_deletion_claim_exists(db, organization_id=organization_id, address=address)


def group_deletion_claim_exists(db: Session, *, organization_id: UUID, address: str) -> bool:
    """Whether an executing or unknown DIR-002.3 group deletion still holds ``address``.

    A pending deletion does not claim the address (the group still owns it in Google, so every
    address check already sees it); a succeeded, reconciled or failed one no longer does.
    """

    return (
        db.scalar(
            select(GoogleWorkspaceGroupChangeConfirmation.id).where(
                GoogleWorkspaceGroupChangeConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupChangeConfirmation.operation == "group_delete",
                GoogleWorkspaceGroupChangeConfirmation.group_email_key
                == address.strip().casefold(),
                GoogleWorkspaceGroupChangeConfirmation.status.in_(("executing", "unknown")),
            )
        )
        is not None
    )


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
