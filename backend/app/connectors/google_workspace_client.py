from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httplib2
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import build
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import user_can_admin_customer, user_can_operate_customer_connector
from app.connectors.google_workspace_credentials import (
    DIRECTORY_GROUP_MEMBER_SCOPE,
    DIRECTORY_GROUP_WRITE_SCOPE,
    DIRECTORY_USER_WRITE_SCOPE,
    CredentialProviderRegistry,
    DelegatedCredentialFactory,
    FileCredentialProvider,
    ManagedFileCredentialProvider,
    normalize_scopes,
)
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.connectors.google_workspace_recovery import require_google_workspace_recovery_unlocked
from app.core.config import get_settings
from app.models import ConnectorConfig, Customer, Organization, User

logger = logging.getLogger(__name__)
GoogleClientBuilder = Callable[..., Any]
DEFAULT_REQUEST_TIMEOUT_SECONDS = 20.0


@dataclass(frozen=True)
class VerifiedMailboxOwner:
    """Canonical Directory identity approved by the delegation service."""

    google_user_id: str
    primary_email: str
    customer_id: str


class GoogleWorkspaceClientFactory:
    """Create an uncached, least-privilege Google client after tenant authorization."""

    def __init__(
        self,
        db: Session,
        credential_providers: CredentialProviderRegistry,
        *,
        client_builder: GoogleClientBuilder = build,
        request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        self.db = db
        self.credential_factory = DelegatedCredentialFactory(credential_providers)
        self.client_builder = client_builder
        self.request_timeout_seconds = request_timeout_seconds

    @classmethod
    def from_settings(
        cls,
        db: Session,
        *,
        client_builder: GoogleClientBuilder = build,
    ) -> "GoogleWorkspaceClientFactory":
        settings = get_settings()
        providers = CredentialProviderRegistry(
            [
                FileCredentialProvider(settings.google_workspace_credentials_directory),
                ManagedFileCredentialProvider(
                    settings.google_workspace_managed_credentials_directory
                ),
            ]
        )
        return cls(
            db,
            providers,
            client_builder=client_builder,
            request_timeout_seconds=settings.google_workspace_request_timeout_seconds,
        )

    def for_organization(
        self,
        *,
        actor: User,
        organization_id: UUID,
        service: str,
        version: str,
        scopes: Sequence[str],
        allow_unverified_identity: bool = False,
    ) -> Any:
        _, connector_config = self._require_tenant_context(
            actor=actor,
            organization_id=organization_id,
            require_admin=False,
            allow_unverified_identity=allow_unverified_identity,
        )

        credentials, normalized_scopes = self.credential_factory.create(connector_config, scopes)
        logger.info(
            "Creating Google API client organization_id=%s connector_id=%s service=%s "
            "version=%s scopes=%s",
            organization_id,
            connector_config.id,
            service,
            version,
            list(normalized_scopes),
        )
        try:
            authorized_http = AuthorizedHttp(
                credentials,
                http=httplib2.Http(timeout=self.request_timeout_seconds),
            )
            return self.client_builder(
                service,
                version,
                http=authorized_http,
                cache_discovery=False,
            )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            logger.warning(
                "Google API client creation failed organization_id=%s connector_id=%s "
                "service=%s version=%s",
                organization_id,
                connector_config.id,
                service,
                version,
            )
            raise map_google_api_error(error) from None

    def for_gmail_delegates(
        self,
        *,
        actor: User,
        organization_id: UUID,
        owner: VerifiedMailboxOwner,
        scopes: Sequence[str],
        request_timeout_seconds: float | None = None,
    ) -> Any:
        """Build a fixed Gmail delegate client for one Directory-verified mailbox owner."""

        if not owner.google_user_id or not owner.customer_id:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH)
        _, connector_config = self._require_tenant_context(
            actor=actor,
            organization_id=organization_id,
            require_admin=True,
        )
        self._require_matching_customer_id(connector_config, owner.customer_id)

        credentials, normalized_scopes = self.credential_factory.create_for_gmail_mailbox_owner(
            connector_config,
            scopes,
            owner.primary_email,
        )
        logger.info(
            "Creating owner-impersonated Gmail delegate client organization_id=%s "
            "connector_id=%s scopes=%s",
            organization_id,
            connector_config.id,
            list(normalized_scopes),
        )
        timeout_seconds = self.request_timeout_seconds
        if request_timeout_seconds is not None:
            timeout_seconds = max(
                0.1,
                min(request_timeout_seconds, self.request_timeout_seconds),
            )
        try:
            authorized_http = AuthorizedHttp(
                credentials,
                http=httplib2.Http(timeout=timeout_seconds),
            )
            return self.client_builder(
                "gmail",
                "v1",
                http=authorized_http,
                cache_discovery=False,
            )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            logger.warning(
                "Gmail delegate client creation failed organization_id=%s connector_id=%s",
                organization_id,
                connector_config.id,
            )
            raise map_google_api_error(error) from None

    def for_directory_groups(
        self,
        *,
        actor: User,
        organization_id: UUID,
        scopes: Sequence[str],
        request_timeout_seconds: float | None = None,
    ) -> Any:
        """Build an authorized, operation-scoped Directory groups client."""

        requested_scopes = normalize_scopes(scopes)
        is_membership_write = requested_scopes in {
            (DIRECTORY_GROUP_MEMBER_SCOPE,),
            (DIRECTORY_GROUP_WRITE_SCOPE,),
        }
        _, connector_config = self._require_tenant_context(
            actor=actor,
            organization_id=organization_id,
            require_admin=is_membership_write,
        )
        credentials, normalized_scopes = self.credential_factory.create_for_directory_groups(
            connector_config, scopes
        )
        timeout_seconds = self.request_timeout_seconds
        if request_timeout_seconds is not None:
            timeout_seconds = max(0.1, min(request_timeout_seconds, timeout_seconds))
        logger.info(
            "Creating Directory groups client organization_id=%s connector_id=%s scopes=%s",
            organization_id,
            connector_config.id,
            list(normalized_scopes),
        )
        try:
            authorized_http = AuthorizedHttp(
                credentials,
                http=httplib2.Http(timeout=timeout_seconds),
            )
            return self.client_builder(
                "admin",
                "directory_v1",
                http=authorized_http,
                cache_discovery=False,
            )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            logger.warning(
                "Directory groups client creation failed organization_id=%s connector_id=%s",
                organization_id,
                connector_config.id,
            )
            raise map_google_api_error(error) from None

    def for_directory_users(
        self,
        *,
        actor: User,
        organization_id: UUID,
        scopes: Sequence[str],
        request_timeout_seconds: float | None = None,
    ) -> Any:
        """Build an authorized, operation-scoped Directory users client."""

        requested_scopes = normalize_scopes(scopes)
        is_user_write = requested_scopes == (DIRECTORY_USER_WRITE_SCOPE,)
        _, connector_config = self._require_tenant_context(
            actor=actor,
            organization_id=organization_id,
            require_admin=is_user_write,
        )
        credentials, normalized_scopes = self.credential_factory.create_for_directory_users(
            connector_config, scopes
        )
        timeout_seconds = self.request_timeout_seconds
        if request_timeout_seconds is not None:
            timeout_seconds = max(0.1, min(request_timeout_seconds, timeout_seconds))
        logger.info(
            "Creating Directory users client organization_id=%s connector_id=%s scopes=%s",
            organization_id,
            connector_config.id,
            list(normalized_scopes),
        )
        try:
            authorized_http = AuthorizedHttp(
                credentials,
                http=httplib2.Http(timeout=timeout_seconds),
            )
            return self.client_builder(
                "admin",
                "directory_v1",
                http=authorized_http,
                cache_discovery=False,
            )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            logger.warning(
                "Directory users client creation failed organization_id=%s connector_id=%s",
                organization_id,
                connector_config.id,
            )
            raise map_google_api_error(error) from None

    def for_directory_orgunits(
        self,
        *,
        actor: User,
        organization_id: UUID,
        scopes: Sequence[str],
        request_timeout_seconds: float | None = None,
    ) -> Any:
        """Build a fresh, read-only Directory organizational-units client."""

        _, connector_config = self._require_tenant_context(
            actor=actor,
            organization_id=organization_id,
            require_admin=False,
        )
        credentials, normalized_scopes = self.credential_factory.create_for_directory_orgunits(
            connector_config, scopes
        )
        timeout_seconds = self.request_timeout_seconds
        if request_timeout_seconds is not None:
            timeout_seconds = max(0.1, min(request_timeout_seconds, timeout_seconds))
        logger.info(
            "Creating Directory orgunits client organization_id=%s connector_id=%s scopes=%s",
            organization_id,
            connector_config.id,
            list(normalized_scopes),
        )
        try:
            authorized_http = AuthorizedHttp(
                credentials,
                http=httplib2.Http(timeout=timeout_seconds),
            )
            return self.client_builder(
                "admin",
                "directory_v1",
                http=authorized_http,
                cache_discovery=False,
            )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            logger.warning(
                "Directory orgunits client creation failed organization_id=%s connector_id=%s",
                organization_id,
                connector_config.id,
            )
            raise map_google_api_error(error) from None

    def for_directory_domains(
        self,
        *,
        actor: User,
        organization_id: UUID,
        scopes: Sequence[str],
        request_timeout_seconds: float | None = None,
    ) -> Any:
        """Build a fresh, least-privilege Directory domains client."""

        _, connector_config = self._require_tenant_context(
            actor=actor,
            organization_id=organization_id,
            require_admin=False,
        )
        credentials, normalized_scopes = self.credential_factory.create_for_directory_domains(
            connector_config, scopes
        )
        timeout_seconds = self.request_timeout_seconds
        if request_timeout_seconds is not None:
            timeout_seconds = max(0.1, min(request_timeout_seconds, timeout_seconds))
        logger.info(
            "Creating Directory domains client organization_id=%s connector_id=%s scopes=%s",
            organization_id,
            connector_config.id,
            list(normalized_scopes),
        )
        try:
            authorized_http = AuthorizedHttp(
                credentials,
                http=httplib2.Http(timeout=timeout_seconds),
            )
            return self.client_builder(
                "admin",
                "directory_v1",
                http=authorized_http,
                cache_discovery=False,
            )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            logger.warning(
                "Directory domains client creation failed organization_id=%s connector_id=%s",
                organization_id,
                connector_config.id,
            )
            raise map_google_api_error(error) from None

    def for_directory_role_management(
        self,
        *,
        actor: User,
        organization_id: UUID,
        scopes: Sequence[str],
        request_timeout_seconds: float | None = None,
    ) -> Any:
        """Build a fresh, least-privilege Directory role-management client."""

        _, connector_config = self._require_tenant_context(
            actor=actor,
            organization_id=organization_id,
            require_admin=False,
        )
        credentials, normalized_scopes = (
            self.credential_factory.create_for_directory_role_management(connector_config, scopes)
        )
        timeout_seconds = self.request_timeout_seconds
        if request_timeout_seconds is not None:
            timeout_seconds = max(0.1, min(request_timeout_seconds, timeout_seconds))
        logger.info(
            "Creating Directory role-management client organization_id=%s connector_id=%s "
            "scopes=%s",
            organization_id,
            connector_config.id,
            list(normalized_scopes),
        )
        try:
            authorized_http = AuthorizedHttp(
                credentials,
                http=httplib2.Http(timeout=timeout_seconds),
            )
            return self.client_builder(
                "admin",
                "directory_v1",
                http=authorized_http,
                cache_discovery=False,
            )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            logger.warning(
                "Directory role-management client creation failed organization_id=%s "
                "connector_id=%s",
                organization_id,
                connector_config.id,
            )
            raise map_google_api_error(error) from None

    def for_licensing_reads(
        self,
        *,
        actor: User,
        organization_id: UUID,
        scopes: Sequence[str],
        request_timeout_seconds: float | None = None,
    ) -> Any:
        """Build a fresh Enterprise License Manager client for read calls only.

        The licensing scope has no read-only variant, so the returned client could technically
        write. Callers in LIC-001.1 only issue licenseAssignments.get/listForProduct reads; a
        future write path must use its own admin-gated factory method and mutation kernel.
        """

        _, connector_config = self._require_tenant_context(
            actor=actor,
            organization_id=organization_id,
            require_admin=False,
        )
        credentials, normalized_scopes = self.credential_factory.create_for_licensing(
            connector_config, scopes
        )
        timeout_seconds = self.request_timeout_seconds
        if request_timeout_seconds is not None:
            timeout_seconds = max(0.1, min(request_timeout_seconds, timeout_seconds))
        logger.info(
            "Creating License Manager read client organization_id=%s connector_id=%s scopes=%s",
            organization_id,
            connector_config.id,
            list(normalized_scopes),
        )
        try:
            authorized_http = AuthorizedHttp(
                credentials,
                http=httplib2.Http(timeout=timeout_seconds),
            )
            return self.client_builder(
                "licensing",
                "v1",
                http=authorized_http,
                cache_discovery=False,
            )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            logger.warning(
                "License Manager client creation failed organization_id=%s connector_id=%s",
                organization_id,
                connector_config.id,
            )
            raise map_google_api_error(error) from None

    def for_user_security_reads(
        self,
        *,
        actor: User,
        organization_id: UUID,
        scopes: Sequence[str],
        request_timeout_seconds: float | None = None,
    ) -> Any:
        """Build a fresh Directory client for user-security list calls only (DIR-001.4).

        ``admin.directory.user.security`` has no read-only variant, so the returned client could
        technically revoke tokens, delete app passwords or generate/invalidate backup codes.
        Callers only issue ``tokens.list``, ``asps.list`` and ``verificationCodes.list``.
        Customer-administrator access is required (the same role as the user profile), checked
        before any credential lookup. A future write path needs its own factory method and the
        mutation-safety kernel.
        """

        _, connector_config = self._require_tenant_context(
            actor=actor,
            organization_id=organization_id,
            require_admin=True,
        )
        credentials, normalized_scopes = self.credential_factory.create_for_user_security(
            connector_config, scopes
        )
        timeout_seconds = self.request_timeout_seconds
        if request_timeout_seconds is not None:
            timeout_seconds = max(0.1, min(request_timeout_seconds, timeout_seconds))
        logger.info(
            "Creating Directory user-security read client organization_id=%s connector_id=%s "
            "scopes=%s",
            organization_id,
            connector_config.id,
            list(normalized_scopes),
        )
        try:
            authorized_http = AuthorizedHttp(
                credentials,
                http=httplib2.Http(timeout=timeout_seconds),
            )
            return self.client_builder(
                "admin",
                "directory_v1",
                http=authorized_http,
                cache_discovery=False,
            )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            logger.warning(
                "Directory user-security client creation failed organization_id=%s "
                "connector_id=%s",
                organization_id,
                connector_config.id,
            )
            raise map_google_api_error(error) from None

    def for_user_security_writes(
        self,
        *,
        actor: User,
        organization_id: UUID,
        scopes: Sequence[str],
        request_timeout_seconds: float | None = None,
    ) -> Any:
        """Build a fresh Directory client for one guarded user-security write (DIR-001.5).

        The only factory method that may back ``tokens.delete`` and ``asps.delete``. It uses the
        same isolated ``admin.directory.user.security`` scope set as ``for_user_security_reads``
        (Google has no narrower write scope) but is a separate method, so the read path never
        changes and every write goes through ``google_workspace_user_security_writes`` and the
        mutation-safety kernel. Customer-administrator access is required before any credential
        lookup.
        """

        _, connector_config = self._require_tenant_context(
            actor=actor,
            organization_id=organization_id,
            require_admin=True,
        )
        credentials, normalized_scopes = self.credential_factory.create_for_user_security(
            connector_config, scopes
        )
        return self._directory_client(
            credentials,
            normalized_scopes,
            organization_id=organization_id,
            connector_id=connector_config.id,
            label="user-security write",
            request_timeout_seconds=request_timeout_seconds,
        )

    def for_licensing_writes(
        self,
        *,
        actor: User,
        organization_id: UUID,
        scopes: Sequence[str],
        request_timeout_seconds: float | None = None,
    ) -> Any:
        """Build a fresh, customer-admin-gated License Manager client for one guarded write.

        LIC-001.2: the only factory method that may back a ``licenseAssignments`` insert,
        patch or delete. Unlike ``for_licensing_reads`` it requires customer-administrator
        access (not connector-operation access) before any credential lookup; callers must go
        through the mutation-safety kernel in ``google_workspace_license_changes``.
        """

        _, connector_config = self._require_tenant_context(
            actor=actor,
            organization_id=organization_id,
            require_admin=True,
        )
        credentials, normalized_scopes = self.credential_factory.create_for_licensing(
            connector_config, scopes
        )
        timeout_seconds = self.request_timeout_seconds
        if request_timeout_seconds is not None:
            timeout_seconds = max(0.1, min(request_timeout_seconds, timeout_seconds))
        logger.info(
            "Creating License Manager write client organization_id=%s connector_id=%s scopes=%s",
            organization_id,
            connector_config.id,
            list(normalized_scopes),
        )
        try:
            authorized_http = AuthorizedHttp(
                credentials,
                http=httplib2.Http(timeout=timeout_seconds),
            )
            return self.client_builder(
                "licensing",
                "v1",
                http=authorized_http,
                cache_discovery=False,
            )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            logger.warning(
                "License Manager write client creation failed organization_id=%s "
                "connector_id=%s",
                organization_id,
                connector_config.id,
            )
            raise map_google_api_error(error) from None

    def for_orgunit_delete_checks(
        self,
        *,
        actor: User,
        organization_id: UUID,
        scopes: Sequence[str],
        request_timeout_seconds: float | None = None,
    ) -> Any:
        """Build a fresh, customer-admin-gated, read-only ChromeOS device client.

        DIR-003.7: the only factory method that may back ``chromeosdevices.list``. It exists to
        prove that an Organizational Unit holds no ChromeOS devices before a guarded OU delete;
        it accepts only the read-only device scope set.
        """

        _, connector_config = self._require_tenant_context(
            actor=actor,
            organization_id=organization_id,
            require_admin=True,
        )
        credentials, normalized_scopes = (
            self.credential_factory.create_for_chromeos_device_reads(connector_config, scopes)
        )
        return self._directory_client(
            credentials,
            normalized_scopes,
            organization_id=organization_id,
            connector_id=connector_config.id,
            label="OU delete check (ChromeOS devices)",
            request_timeout_seconds=request_timeout_seconds,
        )

    def for_orgunit_delete(
        self,
        *,
        actor: User,
        organization_id: UUID,
        scopes: Sequence[str],
        request_timeout_seconds: float | None = None,
    ) -> Any:
        """Build a fresh, customer-admin-gated Directory OU client for one guarded delete.

        DIR-003.7: the only factory method that may back ``orgunits.delete``. Unlike
        ``for_directory_orgunits`` it requires customer-administrator access before any
        credential lookup; callers must go through ``google_workspace_orgunit_delete``.
        """

        _, connector_config = self._require_tenant_context(
            actor=actor,
            organization_id=organization_id,
            require_admin=True,
        )
        credentials, normalized_scopes = self.credential_factory.create_for_directory_orgunits(
            connector_config, scopes
        )
        return self._directory_client(
            credentials,
            normalized_scopes,
            organization_id=organization_id,
            connector_id=connector_config.id,
            label="OU delete write",
            request_timeout_seconds=request_timeout_seconds,
        )

    def _directory_client(
        self,
        credentials: Any,
        normalized_scopes: Sequence[str],
        *,
        organization_id: UUID,
        connector_id: UUID,
        label: str,
        request_timeout_seconds: float | None,
    ) -> Any:
        timeout_seconds = self.request_timeout_seconds
        if request_timeout_seconds is not None:
            timeout_seconds = max(0.1, min(request_timeout_seconds, timeout_seconds))
        logger.info(
            "Creating Directory %s client organization_id=%s connector_id=%s scopes=%s",
            label,
            organization_id,
            connector_id,
            list(normalized_scopes),
        )
        try:
            authorized_http = AuthorizedHttp(
                credentials,
                http=httplib2.Http(timeout=timeout_seconds),
            )
            return self.client_builder(
                "admin",
                "directory_v1",
                http=authorized_http,
                cache_discovery=False,
            )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            logger.warning(
                "Directory %s client creation failed organization_id=%s connector_id=%s",
                label,
                organization_id,
                connector_id,
            )
            raise map_google_api_error(error) from None

    def _require_tenant_context(
        self,
        *,
        actor: User,
        organization_id: UUID,
        require_admin: bool,
        allow_unverified_identity: bool = False,
    ) -> tuple[Organization, ConnectorConfig]:
        """Fail closed before any credential lookup or Google client construction."""

        organization = self.db.get(Organization, organization_id)
        if organization is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.ORGANIZATION_NOT_FOUND)
        authorized = (
            user_can_admin_customer(actor, organization.customer_id)
            if require_admin
            else user_can_operate_customer_connector(actor, organization.customer_id)
        )
        if not authorized:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED)

        require_google_workspace_recovery_unlocked(get_settings())

        customer = (
            self.db.get(Customer, organization.customer_id)
            if organization.customer_id is not None
            else None
        )
        if customer is None or customer.status != "active":
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.CUSTOMER_INACTIVE)

        connector_config = self.db.scalar(
            select(ConnectorConfig).where(
                ConnectorConfig.organization_id == organization_id,
                ConnectorConfig.connector_type == "google_workspace",
            )
        )
        if connector_config is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED)

        allowed_states = {"draft", "active"} if allow_unverified_identity else {"active"}
        if connector_config.lifecycle_state not in allowed_states:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.TENANT_LIFECYCLE_BLOCKED)
        if not allow_unverified_identity and (
            connector_config.identity_verification_status != "verified"
            or not connector_config.google_customer_id
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.TENANT_IDENTITY_UNVERIFIED)
        return organization, connector_config

    def assert_verified_customer_id(
        self,
        *,
        organization_id: UUID,
        observed_customer_id: str,
    ) -> None:
        """Bind authoritative Google responses to the persisted immutable tenant identity."""

        connector_config = self.db.scalar(
            select(ConnectorConfig).where(
                ConnectorConfig.organization_id == organization_id,
                ConnectorConfig.connector_type == "google_workspace",
            )
        )
        if connector_config is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED)
        if (
            connector_config.identity_verification_status != "verified"
            or not connector_config.google_customer_id
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.TENANT_IDENTITY_UNVERIFIED)
        self._require_matching_customer_id(connector_config, observed_customer_id)

    @staticmethod
    def _require_matching_customer_id(
        connector_config: ConnectorConfig,
        observed_customer_id: str,
    ) -> None:
        if connector_config.google_customer_id != observed_customer_id:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
