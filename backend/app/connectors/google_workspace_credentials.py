from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from google.oauth2 import service_account
from google.oauth2.service_account import Credentials

from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
)
from app.models import ConnectorConfig

CREDENTIAL_REFERENCE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
ADMIN_SUBJECT_PATTERN = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$"
)
REQUIRED_SERVICE_ACCOUNT_FIELDS = {
    "type",
    "project_id",
    "private_key_id",
    "private_key",
    "client_email",
    "token_uri",
}
GMAIL_DELEGATE_READ_SCOPE = "https://www.googleapis.com/auth/gmail.settings.basic"
GMAIL_DELEGATE_WRITE_SCOPE = "https://www.googleapis.com/auth/gmail.settings.sharing"
GMAIL_DELEGATE_ALLOWED_SCOPE_SETS = {
    (GMAIL_DELEGATE_READ_SCOPE,),
    (GMAIL_DELEGATE_WRITE_SCOPE,),
}
DIRECTORY_GROUP_READONLY_SCOPE = "https://www.googleapis.com/auth/admin.directory.group.readonly"
DIRECTORY_GROUP_MEMBER_SCOPE = "https://www.googleapis.com/auth/admin.directory.group.member"
# Narrowest scope Google accepts for groups.aliases.insert/delete. Only the guarded group-alias
# write path requests it; reads keep using the read-only group scope.
DIRECTORY_GROUP_WRITE_SCOPE = "https://www.googleapis.com/auth/admin.directory.group"
DIRECTORY_GROUP_ALLOWED_SCOPE_SETS = {
    (DIRECTORY_GROUP_READONLY_SCOPE,),
    (DIRECTORY_GROUP_MEMBER_SCOPE,),
    (DIRECTORY_GROUP_WRITE_SCOPE,),
}
DIRECTORY_USER_READONLY_SCOPE = "https://www.googleapis.com/auth/admin.directory.user.readonly"
DIRECTORY_USER_WRITE_SCOPE = "https://www.googleapis.com/auth/admin.directory.user"
DIRECTORY_USER_ALLOWED_SCOPE_SETS = {
    (DIRECTORY_USER_READONLY_SCOPE,),
    (DIRECTORY_USER_WRITE_SCOPE,),
}
DIRECTORY_ORGUNIT_READONLY_SCOPE = (
    "https://www.googleapis.com/auth/admin.directory.orgunit.readonly"
)
DIRECTORY_ORGUNIT_WRITE_SCOPE = "https://www.googleapis.com/auth/admin.directory.orgunit"
DIRECTORY_ORGUNIT_ALLOWED_SCOPE_SETS = {
    (DIRECTORY_ORGUNIT_READONLY_SCOPE,),
    (DIRECTORY_ORGUNIT_WRITE_SCOPE,),
}
DIRECTORY_DOMAIN_READONLY_SCOPE = "https://www.googleapis.com/auth/admin.directory.domain.readonly"
DIRECTORY_DOMAIN_ALLOWED_SCOPE_SETS = {(DIRECTORY_DOMAIN_READONLY_SCOPE,)}
DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE = (
    "https://www.googleapis.com/auth/admin.directory.rolemanagement.readonly"
)
DIRECTORY_ROLE_MANAGEMENT_ALLOWED_SCOPE_SETS = {(DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE,)}
# Enterprise License Manager has no read-only scope: apps.licensing also authorizes license
# insert/patch/update/delete. LIC-001.1 isolates it in its own scope set and only issues the
# read methods licenseAssignments.get/listForProduct; writes need a separately reviewed path.
LICENSING_SCOPE = "https://www.googleapis.com/auth/apps.licensing"
LICENSING_ALLOWED_SCOPE_SETS = {(LICENSING_SCOPE,)}
# DIR-003.7: read-only ChromeOS device scope, used only to prove that an Organizational Unit
# holds no ChromeOS devices before a guarded OU delete. It is isolated in its own scope set and
# factory method (``for_orgunit_delete_checks``); no device is read or written for any other use.
CHROMEOS_DEVICE_READONLY_SCOPE = (
    "https://www.googleapis.com/auth/admin.directory.device.chromeos.readonly"
)
CHROMEOS_DEVICE_ALLOWED_SCOPE_SETS = {(CHROMEOS_DEVICE_READONLY_SCOPE,)}
# Directory user-security resources (tokens, asps, verificationCodes) have no read-only scope:
# admin.directory.user.security also authorizes token revocation, ASP deletion and backup-code
# generation/invalidation. DIR-001.4 isolates it in its own scope set and only issues the list
# methods; any future write needs its own reviewed, admin-gated factory and mutation kernel.
DIRECTORY_USER_SECURITY_SCOPE = "https://www.googleapis.com/auth/admin.directory.user.security"
DIRECTORY_USER_SECURITY_ALLOWED_SCOPE_SETS = {(DIRECTORY_USER_SECURITY_SCOPE,)}


class CredentialProvider(Protocol):
    name: str

    def load_service_account_info(
        self,
        *,
        organization_id: UUID,
        credential_ref: str,
    ) -> Mapping[str, Any]: ...


class FileCredentialProvider:
    """Load tenant-partitioned service-account JSON from a read-only secret directory."""

    name = "file"

    def __init__(self, root_directory: Path) -> None:
        self.root_directory = root_directory.resolve()

    def load_service_account_info(
        self,
        *,
        organization_id: UUID,
        credential_ref: str,
    ) -> Mapping[str, Any]:
        if not CREDENTIAL_REFERENCE_PATTERN.fullmatch(credential_ref):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_CREDENTIALS)

        filename = credential_ref if credential_ref.endswith(".json") else f"{credential_ref}.json"
        organization_directory = self.root_directory / str(organization_id)
        unresolved_path = organization_directory / filename
        if organization_directory.is_symlink() or unresolved_path.is_symlink():
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_CREDENTIALS)
        credential_path = unresolved_path.resolve()
        expected_parent = organization_directory.resolve()
        if credential_path.parent != expected_parent:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_CREDENTIALS)

        try:
            if credential_path.stat().st_size > 1_048_576:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_CREDENTIALS)
            raw_content = credential_path.read_text(encoding="utf-8")
        except (FileNotFoundError, IsADirectoryError):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.CREDENTIALS_NOT_FOUND) from None
        except OSError:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_CREDENTIALS) from None

        try:
            credential_info = json.loads(raw_content)
        except (json.JSONDecodeError, UnicodeError):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_CREDENTIALS) from None

        if not isinstance(credential_info, dict):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_CREDENTIALS)
        if credential_info.get("type") != "service_account":
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_CREDENTIALS)
        if any(
            not isinstance(credential_info.get(field), str) or not credential_info[field].strip()
            for field in REQUIRED_SERVICE_ACCOUNT_FIELDS
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_CREDENTIALS)

        return credential_info


class ManagedFileCredentialProvider(FileCredentialProvider):
    """Load credentials written to WGASuite's private, tenant-partitioned store."""

    name = "managed_file"


class CredentialProviderRegistry:
    def __init__(self, providers: Sequence[CredentialProvider]) -> None:
        self._providers = {provider.name: provider for provider in providers}

    def get(self, name: str) -> CredentialProvider:
        provider = self._providers.get(name)
        if provider is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED)
        return provider


def normalize_scopes(scopes: Sequence[str]) -> tuple[str, ...]:
    if isinstance(scopes, str):
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
    normalized: list[str] = []
    seen: set[str] = set()
    for scope in scopes:
        if not isinstance(scope, str):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
        value = scope.strip()
        if value and value not in seen:
            normalized.append(value)
            seen.add(value)
    if not normalized:
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
    return tuple(normalized)


def is_valid_admin_subject(value: str | None) -> bool:
    if value is None or len(value) > 255 or not ADMIN_SUBJECT_PATTERN.fullmatch(value):
        return False
    local_part, domain = value.rsplit("@", maxsplit=1)
    return bool(local_part and "." in domain and ".." not in domain)


class DelegatedCredentialFactory:
    def __init__(self, providers: CredentialProviderRegistry) -> None:
        self.providers = providers

    def create(
        self,
        connector_config: ConnectorConfig,
        scopes: Sequence[str],
    ) -> tuple[Credentials, tuple[str, ...]]:
        if not is_valid_admin_subject(connector_config.admin_subject_email):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_ADMIN_SUBJECT)
        return self._create_with_subject(
            connector_config,
            scopes,
            connector_config.admin_subject_email,
        )

    def create_for_gmail_mailbox_owner(
        self,
        connector_config: ConnectorConfig,
        scopes: Sequence[str],
        owner_subject_email: str,
    ) -> tuple[Credentials, tuple[str, ...]]:
        """Create only the fixed-scope Gmail delegate client for a preverified owner."""

        normalized_scopes = normalize_scopes(scopes)
        if normalized_scopes not in GMAIL_DELEGATE_ALLOWED_SCOPE_SETS:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
        if not is_valid_admin_subject(owner_subject_email):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH)
        return self._create_with_subject(
            connector_config,
            normalized_scopes,
            owner_subject_email,
        )

    def create_for_directory_groups(
        self,
        connector_config: ConnectorConfig,
        scopes: Sequence[str],
    ) -> tuple[Credentials, tuple[str, ...]]:
        """Create only an operation-scoped Directory groups client."""

        normalized_scopes = normalize_scopes(scopes)
        if normalized_scopes not in DIRECTORY_GROUP_ALLOWED_SCOPE_SETS:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
        if not is_valid_admin_subject(connector_config.admin_subject_email):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_ADMIN_SUBJECT)
        return self._create_with_subject(
            connector_config,
            normalized_scopes,
            connector_config.admin_subject_email,
        )

    def create_for_directory_users(
        self,
        connector_config: ConnectorConfig,
        scopes: Sequence[str],
    ) -> tuple[Credentials, tuple[str, ...]]:
        """Create only an operation-scoped Directory users client."""

        normalized_scopes = normalize_scopes(scopes)
        if normalized_scopes not in DIRECTORY_USER_ALLOWED_SCOPE_SETS:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
        if not is_valid_admin_subject(connector_config.admin_subject_email):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_ADMIN_SUBJECT)
        return self._create_with_subject(
            connector_config,
            normalized_scopes,
            connector_config.admin_subject_email,
        )

    def create_for_directory_orgunits(
        self,
        connector_config: ConnectorConfig,
        scopes: Sequence[str],
    ) -> tuple[Credentials, tuple[str, ...]]:
        """Create an operation-scoped Directory OU client for one allowlisted scope."""

        normalized_scopes = normalize_scopes(scopes)
        if normalized_scopes not in DIRECTORY_ORGUNIT_ALLOWED_SCOPE_SETS:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
        if not is_valid_admin_subject(connector_config.admin_subject_email):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_ADMIN_SUBJECT)
        return self._create_with_subject(
            connector_config,
            normalized_scopes,
            connector_config.admin_subject_email,
        )

    def create_for_directory_domains(
        self,
        connector_config: ConnectorConfig,
        scopes: Sequence[str],
    ) -> tuple[Credentials, tuple[str, ...]]:
        """Create a least-privilege Directory domains client."""

        normalized_scopes = normalize_scopes(scopes)
        if normalized_scopes not in DIRECTORY_DOMAIN_ALLOWED_SCOPE_SETS:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
        if not is_valid_admin_subject(connector_config.admin_subject_email):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_ADMIN_SUBJECT)
        return self._create_with_subject(
            connector_config,
            normalized_scopes,
            connector_config.admin_subject_email,
        )

    def create_for_directory_role_management(
        self,
        connector_config: ConnectorConfig,
        scopes: Sequence[str],
    ) -> tuple[Credentials, tuple[str, ...]]:
        """Create a least-privilege Directory role-management client."""

        normalized_scopes = normalize_scopes(scopes)
        if normalized_scopes not in DIRECTORY_ROLE_MANAGEMENT_ALLOWED_SCOPE_SETS:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
        if not is_valid_admin_subject(connector_config.admin_subject_email):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_ADMIN_SUBJECT)
        return self._create_with_subject(
            connector_config,
            normalized_scopes,
            connector_config.admin_subject_email,
        )

    def create_for_licensing(
        self,
        connector_config: ConnectorConfig,
        scopes: Sequence[str],
    ) -> tuple[Credentials, tuple[str, ...]]:
        """Create an Enterprise License Manager client limited to the licensing scope set."""

        normalized_scopes = normalize_scopes(scopes)
        if normalized_scopes not in LICENSING_ALLOWED_SCOPE_SETS:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
        if not is_valid_admin_subject(connector_config.admin_subject_email):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_ADMIN_SUBJECT)
        return self._create_with_subject(
            connector_config,
            normalized_scopes,
            connector_config.admin_subject_email,
        )

    def create_for_user_security(
        self,
        connector_config: ConnectorConfig,
        scopes: Sequence[str],
    ) -> tuple[Credentials, tuple[str, ...]]:
        """Create a Directory client limited to the isolated user-security scope set."""

        normalized_scopes = normalize_scopes(scopes)
        if normalized_scopes not in DIRECTORY_USER_SECURITY_ALLOWED_SCOPE_SETS:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
        if not is_valid_admin_subject(connector_config.admin_subject_email):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_ADMIN_SUBJECT)
        return self._create_with_subject(
            connector_config,
            normalized_scopes,
            connector_config.admin_subject_email,
        )

    def create_for_chromeos_device_reads(
        self,
        connector_config: ConnectorConfig,
        scopes: Sequence[str],
    ) -> tuple[Credentials, tuple[str, ...]]:
        """Create a ChromeOS device client limited to the read-only device scope set."""

        normalized_scopes = normalize_scopes(scopes)
        if normalized_scopes not in CHROMEOS_DEVICE_ALLOWED_SCOPE_SETS:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
        if not is_valid_admin_subject(connector_config.admin_subject_email):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_ADMIN_SUBJECT)
        return self._create_with_subject(
            connector_config,
            normalized_scopes,
            connector_config.admin_subject_email,
        )

    def _create_with_subject(
        self,
        connector_config: ConnectorConfig,
        scopes: Sequence[str],
        subject_email: str,
    ) -> tuple[Credentials, tuple[str, ...]]:
        normalized_scopes = normalize_scopes(scopes)
        if (
            connector_config.auth_method != "service_account_domain_wide_delegation"
            or not connector_config.credential_provider
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED)
        if not connector_config.credential_ref:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.CREDENTIAL_REFERENCE_MISSING)
        provider = self.providers.get(connector_config.credential_provider)
        credential_info = provider.load_service_account_info(
            organization_id=connector_config.organization_id,
            credential_ref=connector_config.credential_ref,
        )
        try:
            credentials = service_account.Credentials.from_service_account_info(
                dict(credential_info),
                scopes=normalized_scopes,
            )
        except (TypeError, ValueError):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.INVALID_CREDENTIALS) from None

        try:
            delegated_credentials = credentials.with_subject(subject_email)
        except Exception:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.DELEGATION_FAILED) from None

        return delegated_credentials, normalized_scopes
