from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httplib2
from google.oauth2 import service_account
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import build
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import is_platform_admin, user_can_admin_customer
from app.connectors.google_workspace_credentials import (
    DIRECTORY_USER_READONLY_SCOPE,
    is_valid_admin_subject,
)
from app.connectors.google_workspace_errors import map_google_api_error
from app.connectors.google_workspace_recovery import require_google_workspace_recovery_unlocked
from app.core.config import get_settings
from app.models import (
    ConnectorConfig,
    Customer,
    GoogleWorkspaceCapabilityEvidence,
    HistoricalOrganizationAnchor,
    Organization,
    User,
    WorkspaceOnboardingDraft,
    WorkspaceTenantIdentityReservation,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_capabilities import (
    CAPABILITIES,
    workspace_capability_manifest,
)
from app.services.google_workspace_credential_import import (
    MANAGED_CREDENTIAL_REFERENCE,
    CredentialImportError,
    ManagedCredentialStore,
    ServiceAccountMetadata,
    validate_service_account_json,
)


class OnboardingError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def onboarding_manifest() -> dict[str, Any]:
    return workspace_capability_manifest()


@dataclass(frozen=True)
class VerificationResult:
    customer_id: str
    primary_email: str


class WorkspaceOnboardingService:
    def __init__(self, db: Session, *, client_builder: Any = build) -> None:
        self.db = db
        self.settings = get_settings()
        self.store = ManagedCredentialStore(
            self.settings.google_workspace_managed_credentials_directory
        )
        self.client_builder = client_builder

    def _require_owned(
        self, actor: User, draft_id: UUID, *, enforce_expiry: bool = True
    ) -> WorkspaceOnboardingDraft:
        draft = self.db.get(WorkspaceOnboardingDraft, draft_id)
        if draft is None or draft.created_by_user_id != actor.id:
            raise OnboardingError("draft_not_found", "Onboarding draft not found.", 404)
        expires_at = draft.expires_at
        if expires_at and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if enforce_expiry and expires_at and expires_at <= datetime.now(UTC):
            raise OnboardingError("draft_expired", "This onboarding draft has expired.", 410)
        return draft

    def _require_editable(
        self, actor: User, draft_id: UUID, revision: int
    ) -> WorkspaceOnboardingDraft:
        draft = self._require_owned(actor, draft_id)
        if draft.status != "draft":
            raise OnboardingError(
                "draft_not_editable", "This onboarding draft is no longer editable.", 409
            )
        if draft.revision != revision:
            raise OnboardingError(
                "stale_draft", "The onboarding draft changed. Reload it and try again.", 409
            )
        return draft

    def read(self, draft: WorkspaceOnboardingDraft) -> dict[str, Any]:
        scopes = json.loads(draft.optional_scope_ids or "[]")
        verification_status = "not_verified"
        if draft.verified_at:
            verification_status = (
                "verified" if draft.verified_revision == draft.revision else "stale"
            )
        reservation = None
        if draft.verified_google_customer_id and draft.customer_id:
            reservation = self.db.scalar(
                select(WorkspaceTenantIdentityReservation).where(
                    WorkspaceTenantIdentityReservation.google_customer_id
                    == draft.verified_google_customer_id,
                    WorkspaceTenantIdentityReservation.customer_id == draft.customer_id,
                    WorkspaceTenantIdentityReservation.state == "reserved",
                    WorkspaceTenantIdentityReservation.active_connector_id.is_(None),
                )
            )
        return {
            "id": draft.id,
            "status": draft.status,
            "setup_path": draft.setup_path,
            "revision": draft.revision,
            "customer_id": draft.customer_id,
            "customer_name": draft.customer_name,
            "organization_id": draft.organization_id,
            "organization_name": draft.organization_name,
            "display_name": draft.display_name,
            "primary_domain": draft.primary_domain,
            "admin_subject_email": draft.admin_subject_email,
            "credential_provider": draft.credential_provider,
            "credentials_configured": bool(
                draft.credential_provider and draft.candidate_credential_ref
            ),
            "service_account_email": draft.service_account_email,
            "service_account_client_id": draft.service_account_client_id,
            "dwd_acknowledged": draft.dwd_acknowledged,
            "optional_scope_ids": scopes,
            "verification_status": verification_status,
            "verified_google_customer_id": draft.verified_google_customer_id,
            "reregistration_required": reservation is not None,
            "identity_reservation_revision": (
                reservation.reservation_revision if reservation is not None else None
            ),
            "verified_at": draft.verified_at,
            "expires_at": draft.expires_at,
            "activated_connector_id": draft.activated_connector_id,
            "created_at": draft.created_at,
            "updated_at": draft.updated_at,
        }

    def create(self, actor: User, payload: Any) -> WorkspaceOnboardingDraft:
        customer = self.db.get(Customer, payload.customer_id) if payload.customer_id else None
        if payload.customer_id and (
            customer is None or not user_can_admin_customer(actor, customer.id)
        ):
            raise OnboardingError(
                "customer_access_denied", "Customer administrator access is required.", 403
            )
        if not payload.customer_id and not is_platform_admin(actor):
            raise OnboardingError(
                "platform_admin_required", "Only platform administrators may create customers.", 403
            )
        organization = (
            self.db.get(Organization, payload.organization_id) if payload.organization_id else None
        )
        if payload.organization_id:
            if organization is None or organization.customer_id != payload.customer_id:
                raise OnboardingError(
                    "organization_mismatch",
                    "The organization does not belong to the selected customer.",
                    400,
                )
            if not user_can_admin_customer(actor, organization.customer_id):
                raise OnboardingError(
                    "customer_access_denied", "Customer administrator access is required.", 403
                )
        draft = WorkspaceOnboardingDraft(
            created_by_user_id=actor.id,
            customer_id=payload.customer_id,
            customer_name=customer.name if customer else payload.customer_name,
            customer_slug=payload.customer_slug,
            organization_id=payload.organization_id,
            organization_name=organization.name if organization else payload.organization_name,
            setup_path=payload.setup_path,
            expires_at=(
                datetime.now(UTC)
                + timedelta(hours=self.settings.google_workspace_onboarding_draft_expires_hours)
                if self.settings.google_workspace_onboarding_draft_expires_hours
                else None
            ),
        )
        self.db.add(draft)
        self.db.commit()
        self.db.refresh(draft)
        return draft

    def list(self, actor: User) -> list[WorkspaceOnboardingDraft]:
        return list(
            self.db.scalars(
                select(WorkspaceOnboardingDraft)
                .where(WorkspaceOnboardingDraft.created_by_user_id == actor.id)
                .order_by(WorkspaceOnboardingDraft.updated_at.desc())
            ).all()
        )

    def update(self, actor: User, draft_id: UUID, payload: Any) -> WorkspaceOnboardingDraft:
        draft = self._require_editable(actor, draft_id, payload.revision)
        values = payload.model_dump(exclude_unset=True, exclude={"revision"})
        if "optional_scope_ids" in values:
            allowed = {item.id for item in CAPABILITIES if item.write_scopes}
            if not set(values["optional_scope_ids"]).issubset(allowed):
                raise OnboardingError(
                    "invalid_capability", "One or more capabilities are unavailable."
                )
            values["optional_scope_ids"] = json.dumps(sorted(values["optional_scope_ids"]))
        for field, value in values.items():
            setattr(draft, field, value)
        draft.revision += 1
        draft.verified_at = None
        draft.verified_revision = None
        draft.verified_google_customer_id = None
        self.db.add(draft)
        self.db.commit()
        self.db.refresh(draft)
        return draft

    def import_managed(
        self, actor: User, draft_id: UUID, revision: int, raw: bytes
    ) -> WorkspaceOnboardingDraft:
        draft = self._require_editable(actor, draft_id, revision)
        info, metadata = validate_service_account_json(raw)
        self.store.store(draft.id, info)
        self._set_credential(draft, "managed_file", MANAGED_CREDENTIAL_REFERENCE, metadata)
        return draft

    def select_external(
        self, actor: User, draft_id: UUID, revision: int, credential_ref: str
    ) -> WorkspaceOnboardingDraft:
        draft = self._require_editable(actor, draft_id, revision)
        if draft.organization_id is None:
            raise OnboardingError(
                "existing_organization_required",
                "External credentials require an existing organization.",
            )
        from app.connectors.google_workspace_credentials import FileCredentialProvider

        try:
            info = FileCredentialProvider(
                self.settings.google_workspace_credentials_directory
            ).load_service_account_info(
                organization_id=draft.organization_id, credential_ref=credential_ref
            )
            _, metadata = validate_service_account_json(json.dumps(dict(info)).encode())
        except Exception:
            raise OnboardingError(
                "external_credential_unavailable",
                "The provisioned credential is missing or invalid.",
            ) from None
        self._set_credential(draft, "file", credential_ref, metadata)
        return draft

    def _set_credential(
        self,
        draft: WorkspaceOnboardingDraft,
        provider: str,
        ref: str,
        metadata: ServiceAccountMetadata,
    ) -> None:
        draft.credential_provider = provider
        draft.candidate_credential_ref = ref
        draft.service_account_email = metadata.email
        draft.service_account_client_id = metadata.client_id
        draft.revision += 1
        draft.verified_at = None
        draft.verified_revision = None
        draft.verified_google_customer_id = None
        self.db.add(draft)
        self.db.commit()
        self.db.refresh(draft)

    def cancel(self, actor: User, draft_id: UUID, revision: int) -> WorkspaceOnboardingDraft:
        draft = self._require_owned(actor, draft_id, enforce_expiry=False)
        if draft.status != "draft":
            raise OnboardingError(
                "draft_not_editable", "This onboarding draft is no longer editable.", 409
            )
        if draft.revision != revision:
            raise OnboardingError(
                "stale_draft", "The onboarding draft changed. Reload it and try again.", 409
            )
        if draft.credential_provider == "managed_file":
            self.store.remove(draft.id)
        draft.status = "cancelled"
        draft.cancelled_at = datetime.now(UTC)
        draft.revision += 1
        draft.candidate_credential_ref = None
        draft.service_account_email = None
        draft.service_account_client_id = None
        self.db.add(draft)
        self.db.commit()
        self.db.refresh(draft)
        return draft

    def verify(self, actor: User, draft_id: UUID, revision: int) -> WorkspaceOnboardingDraft:
        draft = self._require_editable(actor, draft_id, revision)
        if not draft.dwd_acknowledged or not is_valid_admin_subject(draft.admin_subject_email):
            raise OnboardingError(
                "verification_prerequisites_missing",
                "Configure the delegated administrator and acknowledge DWD first.",
            )
        if not draft.credential_provider or not draft.candidate_credential_ref:
            raise OnboardingError(
                "credential_candidate_missing", "Configure a credential candidate first."
            )
        client = None
        try:
            require_google_workspace_recovery_unlocked(self.settings)
            if draft.credential_provider == "managed_file":
                info = self.store.load(draft.id)
            else:
                if draft.organization_id is None:
                    raise CredentialImportError("candidate_credential_unavailable", "")
                from app.connectors.google_workspace_credentials import FileCredentialProvider

                info = dict(
                    FileCredentialProvider(
                        self.settings.google_workspace_credentials_directory
                    ).load_service_account_info(
                        organization_id=draft.organization_id,
                        credential_ref=draft.candidate_credential_ref,
                    )
                )
            credentials = service_account.Credentials.from_service_account_info(
                info, scopes=[DIRECTORY_USER_READONLY_SCOPE]
            ).with_subject(draft.admin_subject_email)
            client = self.client_builder(
                "admin",
                "directory_v1",
                http=AuthorizedHttp(
                    credentials,
                    http=httplib2.Http(
                        timeout=self.settings.google_workspace_request_timeout_seconds
                    ),
                ),
                cache_discovery=False,
            )
            response = (
                client.users()
                .get(
                    userKey=draft.admin_subject_email,
                    projection="basic",
                    viewType="admin_view",
                    fields="id,primaryEmail,customerId",
                )
                .execute(num_retries=0)
            )
            customer_id = response.get("customerId") if isinstance(response, dict) else None
            primary_email = response.get("primaryEmail") if isinstance(response, dict) else None
            if (
                not customer_id
                or not primary_email
                or primary_email.casefold() != draft.admin_subject_email.casefold()
            ):
                raise OnboardingError(
                    "google_identity_mismatch",
                    "Google returned an unexpected administrator identity.",
                )
            duplicate = self.db.scalar(
                select(ConnectorConfig).where(ConnectorConfig.google_customer_id == customer_id)
            )
            if duplicate:
                raise OnboardingError(
                    "tenant_identity_duplicate",
                    "This Google Workspace tenant is already connected.",
                    409,
                )
        except OnboardingError:
            raise
        except Exception as error:
            mapped = map_google_api_error(error)
            raise OnboardingError(mapped.code.value, str(mapped), 400) from None
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()
        draft.verified_google_customer_id = customer_id
        draft.verified_at = datetime.now(UTC)
        draft.verified_revision = draft.revision
        self.db.add(draft)
        self.db.commit()
        self.db.refresh(draft)
        return draft

    def activate(
        self,
        actor: User,
        draft_id: UUID,
        revision: int,
        *,
        identity_reservation_revision: int | None = None,
        reregistration_confirmation: str | None = None,
    ) -> tuple[WorkspaceOnboardingDraft, ConnectorConfig]:
        draft = self.db.scalar(
            select(WorkspaceOnboardingDraft)
            .where(
                WorkspaceOnboardingDraft.id == draft_id,
                WorkspaceOnboardingDraft.created_by_user_id == actor.id,
            )
            .with_for_update()
        )
        if draft is None:
            raise OnboardingError("draft_not_found", "Onboarding draft not found.", 404)
        if draft.status == "activated" and draft.activated_connector_id:
            connector = self.db.get(ConnectorConfig, draft.activated_connector_id)
            if connector:
                return draft, connector
        draft = self._require_editable(actor, draft_id, revision)
        if (
            not draft.verified_at
            or draft.verified_revision != draft.revision
            or not draft.verified_google_customer_id
        ):
            raise OnboardingError(
                "fresh_verification_required", "Verify the current draft before activation.", 409
            )
        if draft.customer_id:
            customer = self.db.get(Customer, draft.customer_id)
            if customer is None or not user_can_admin_customer(actor, customer.id):
                raise OnboardingError(
                    "customer_access_denied", "Customer administrator access is required.", 403
                )
        else:
            if not is_platform_admin(actor):
                raise OnboardingError(
                    "platform_admin_required",
                    "Only platform administrators may create customers.",
                    403,
                )
            if self.db.scalar(
                select(Customer).where(
                    (Customer.name == draft.customer_name) | (Customer.slug == draft.customer_slug)
                )
            ):
                raise OnboardingError(
                    "customer_duplicate", "A customer with this name or slug already exists.", 409
                )
            customer = Customer(name=draft.customer_name, slug=draft.customer_slug, status="active")
            self.db.add(customer)
            self.db.flush()
            draft.customer_id = customer.id
        if draft.organization_id:
            organization = self.db.get(Organization, draft.organization_id)
            if organization is None or organization.customer_id != customer.id:
                raise OnboardingError(
                    "organization_mismatch", "The selected organization is unavailable."
                )
        else:
            if self.db.scalar(
                select(Organization).where(Organization.name == draft.organization_name)
            ):
                raise OnboardingError(
                    "organization_duplicate", "An organization with this name already exists.", 409
                )
            organization = Organization(name=draft.organization_name, customer_id=customer.id)
            self.db.add(organization)
            self.db.flush()
            draft.organization_id = organization.id
        existing = self.db.scalar(
            select(ConnectorConfig).where(
                ConnectorConfig.organization_id == organization.id,
                ConnectorConfig.connector_type == "google_workspace",
            )
        )
        if existing:
            raise OnboardingError(
                "connector_duplicate", "This organization already has a Workspace connector.", 409
            )
        reservation = self.db.scalar(
            select(WorkspaceTenantIdentityReservation)
            .where(
                WorkspaceTenantIdentityReservation.google_customer_id
                == draft.verified_google_customer_id
            )
            .with_for_update()
        )
        if reservation is not None:
            if reservation.customer_id != customer.id:
                raise OnboardingError(
                    "tenant_identity_duplicate",
                    "This Google Workspace tenant is unavailable.",
                    409,
                )
            if reservation.state != "reserved" or reservation.active_connector_id is not None:
                raise OnboardingError(
                    "tenant_identity_duplicate",
                    "This Google Workspace tenant is already connected.",
                    409,
                )
            if not is_platform_admin(actor):
                raise OnboardingError(
                    "platform_admin_required",
                    "Platform administrator authorization is required for re-registration.",
                    403,
                )
            if (
                identity_reservation_revision != reservation.reservation_revision
                or reregistration_confirmation != f"REREGISTER {draft.verified_google_customer_id}"
            ):
                raise OnboardingError(
                    "reregistration_authorization_required",
                    "Confirm the current reserved identity revision before re-registration.",
                    409,
                )
        promoted_managed_candidate = draft.credential_provider == "managed_file"
        if promoted_managed_candidate:
            self.store.store(organization.id, self.store.load(draft.id))
        now = datetime.now(UTC)
        connector = ConnectorConfig(
            organization_id=organization.id,
            display_name=draft.display_name,
            primary_domain=draft.primary_domain,
            admin_subject_email=draft.admin_subject_email,
            credential_provider=draft.credential_provider,
            credential_ref=draft.candidate_credential_ref,
            service_account_email=draft.service_account_email,
            service_account_client_id=draft.service_account_client_id,
            status="connected",
            lifecycle_state="active",
            connection_health="healthy",
            identity_verification_status="verified",
            google_customer_id=draft.verified_google_customer_id,
            identity_verified_at=now,
            last_successful_verification_at=now,
            last_tested_at=now,
        )
        self.db.add(connector)
        try:
            self.db.flush()
            if reservation is None:
                anchor = self.db.scalar(
                    select(HistoricalOrganizationAnchor).where(
                        HistoricalOrganizationAnchor.original_organization_id == organization.id
                    )
                )
                if anchor is None:
                    anchor = HistoricalOrganizationAnchor(
                        id=organization.id,
                        customer_id=customer.id,
                        original_organization_id=organization.id,
                        original_name=organization.name,
                    )
                    self.db.add(anchor)
                    self.db.flush()
                reservation = WorkspaceTenantIdentityReservation(
                    google_customer_id=draft.verified_google_customer_id,
                    customer_id=customer.id,
                    historical_organization_id=anchor.id,
                    active_connector_id=connector.id,
                    state="claimed",
                    last_claimed_at=now,
                )
                self.db.add(reservation)
            else:
                reservation.active_connector_id = connector.id
                reservation.state = "claimed"
                reservation.reservation_revision += 1
                reservation.removed_at = None
                reservation.last_claimed_at = now
            self.db.add(
                GoogleWorkspaceCapabilityEvidence(
                    connector_config_id=connector.id,
                    capability_key="directory.users.read",
                    status="verified",
                    checked_at=now,
                    last_successful_at=now,
                    result_message=(
                        "The configured delegated administrator was read successfully and "
                        "Google's returned immutable customer ID matched the active connector."
                    ),
                    probe_contract_version="users-read-v1",
                    api_method="admin.directory_v1.users.get",
                    required_scope=DIRECTORY_USER_READONLY_SCOPE,
                    request_count=1,
                    config_revision=connector.connection_config_revision,
                )
            )
            draft.status = "activated"
            draft.activated_at = now
            draft.activated_connector_id = connector.id
            self.db.add(draft)
            self.db.commit()
            self.db.refresh(draft)
            self.db.refresh(connector)
        except IntegrityError:
            self.db.rollback()
            if promoted_managed_candidate:
                try:
                    self.store.remove(organization.id)
                except CredentialImportError:
                    pass
            raise OnboardingError(
                "tenant_identity_duplicate",
                "This Google Workspace tenant is already connected.",
                409,
            ) from None
        except Exception:
            self.db.rollback()
            if promoted_managed_candidate:
                try:
                    self.store.remove(organization.id)
                except CredentialImportError:
                    pass
            raise
        if promoted_managed_candidate:
            try:
                self.store.remove(draft.id)
            except CredentialImportError:
                pass
        record_audit_event(
            db=self.db,
            actor=actor,
            action="workspace_tenant.onboarding_activated",
            object_type="connector_config",
            object_id=connector.id,
            customer_id=customer.id,
            metadata={
                "setup_path": draft.setup_path,
                "credential_provider": draft.credential_provider,
                "verified_capabilities": ["directory.users.read"],
            },
        )
        return draft, connector
