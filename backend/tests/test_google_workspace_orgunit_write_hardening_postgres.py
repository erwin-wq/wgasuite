"""DIR-003.5 binding columns round-trip and refusal on PostgreSQL."""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.db.base import Base
from app.models import (
    ConnectorConfig,
    Customer,
    GoogleWorkspaceOrgUnitDescriptionConfirmation,
    Organization,
    User,
)
from app.services.google_workspace_orgunit_description import (
    GoogleWorkspaceOrgUnitDescriptionService,
)
from app.services.passwords import hash_password
from tests.orgunit_write_fakes import OTHER_SESSION, SESSION, FakeAdminRoles
from tests.test_google_workspace_orgunit_description import (
    TARGET,
    FakeClient,
    FakeFactory,
    FakeLookup,
    FakeOrgunits,
    response,
)

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_TEST_URL, reason="WGASUITE_TEST_POSTGRES_URL is not configured"
)


CREATED: list[object] = []


@pytest.fixture
def pg_session() -> Iterator[Session]:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    with session_local() as db:
        yield db
        db.rollback()
        # Organization/customer deletion cascades to the connector and confirmations; the
        # shared PostgreSQL database is reused by the other suites.
        for item in reversed(CREATED):
            db.delete(db.merge(item))
        db.commit()
        CREATED.clear()
    engine.dispose()


def _create_connector(db: Session) -> tuple[ConnectorConfig, User]:
    suffix = uuid4().hex
    actor = User(
        email=f"dir0035-{suffix}@example.invalid",
        full_name="DIR-003.5 PostgreSQL administrator",
        hashed_password=hash_password("Dir0035PostgresPassword123!"),
        role="platform_admin",
        is_active=True,
    )
    customer = Customer(name=f"DIR-003.5 {suffix}", slug=f"dir0035-{suffix}")
    db.add_all([actor, customer])
    db.flush()
    organization = Organization(name=f"DIR-003.5 organization {suffix}", customer_id=customer.id)
    db.add(organization)
    db.flush()
    connector = ConnectorConfig(
        organization_id=organization.id,
        connector_type="google_workspace",
        status="connected",
        lifecycle_state="active",
        connection_health="healthy",
        identity_verification_status="verified",
        google_customer_id="C-google-1",
        admin_subject_email="admin@example.com",
        credential_provider="managed_file",
        credential_ref="service-account",
    )
    db.add(connector)
    db.commit()
    CREATED.extend([actor, customer, organization])
    return connector, actor


def _service(db: Session) -> tuple[GoogleWorkspaceOrgUnitDescriptionService, FakeFactory, object]:
    connector, actor = _create_connector(db)
    factory = FakeFactory(FakeClient(response()))
    service = GoogleWorkspaceOrgUnitDescriptionService(
        db,
        factory,  # type: ignore[arg-type]
        FakeLookup(),  # type: ignore[arg-type]
        FakeOrgunits(TARGET),  # type: ignore[arg-type]
        FakeAdminRoles(),
    )
    return service, factory, (connector, actor)


def test_bound_confirmation_round_trips_and_refuses_revision_or_session_change(
    pg_session: Session,
) -> None:
    service, factory, (connector, actor) = _service(pg_session)
    kwargs = {"actor": actor, "organization_id": connector.organization_id}
    preview = service.preview_update(
        **kwargs, session_binding=SESSION, org_unit_id=TARGET.id, description="Updated"
    )
    row = pg_session.scalar(
        select(GoogleWorkspaceOrgUnitDescriptionConfirmation).where(
            GoogleWorkspaceOrgUnitDescriptionConfirmation.organization_id
            == connector.organization_id
        )
    )
    assert row is not None
    assert row.connector_config_revision == connector.connection_config_revision
    assert row.session_binding_digest == SESSION

    with pytest.raises(GoogleWorkspaceError) as session_error:
        service.execute_update(
            **kwargs, session_binding=OTHER_SESSION, confirmation_token=preview.confirmation_token
        )
    assert session_error.value.code == (
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_STATE_CHANGED
    )
    pg_session.refresh(row)
    assert row.status == "rejected" and factory.client.calls == []

    second = service.preview_update(
        **kwargs, session_binding=SESSION, org_unit_id=TARGET.id, description="Updated"
    )
    connector.connection_config_revision += 1
    pg_session.commit()
    with pytest.raises(GoogleWorkspaceError):
        service.execute_update(
            **kwargs, session_binding=SESSION, confirmation_token=second.confirmation_token
        )
    pg_session.refresh(row)
    assert row.status == "rejected" and factory.client.calls == []

    third = service.preview_update(
        **kwargs, session_binding=SESSION, org_unit_id=TARGET.id, description="Updated"
    )
    service.execute_update(
        **kwargs, session_binding=SESSION, confirmation_token=third.confirmation_token
    )
    pg_session.refresh(row)
    assert row.status == "succeeded" and len(factory.client.calls) == 1


def test_legacy_unbound_row_is_refused_on_postgresql(pg_session: Session) -> None:
    service, factory, (connector, actor) = _service(pg_session)
    kwargs = {"actor": actor, "organization_id": connector.organization_id}
    preview = service.preview_update(
        **kwargs, session_binding=SESSION, org_unit_id=TARGET.id, description="Updated"
    )
    row = pg_session.scalar(
        select(GoogleWorkspaceOrgUnitDescriptionConfirmation).where(
            GoogleWorkspaceOrgUnitDescriptionConfirmation.organization_id
            == connector.organization_id
        )
    )
    assert row is not None
    row.connector_config_revision = None
    row.session_binding_digest = None
    pg_session.commit()
    with pytest.raises(GoogleWorkspaceError):
        service.execute_update(
            **kwargs, session_binding=SESSION, confirmation_token=preview.confirmation_token
        )
    pg_session.refresh(row)
    assert row.status == "rejected" and factory.client.calls == []
