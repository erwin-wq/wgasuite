from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.db.base import Base
from app.models import (
    ConnectorConfig,
    Customer,
    GoogleWorkspaceUserCreationConfirmation,
    Organization,
    User,
)
from app.services.google_workspace_mutation_safety import consume_confirmation
from app.services.passwords import hash_password

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")


def _create_connector(db: Session) -> tuple[ConnectorConfig, User]:
    actor = User(
        email=f"user-create-{uuid4().hex}@example.invalid",
        full_name="User creation PostgreSQL administrator",
        hashed_password=hash_password("UserCreationPostgresPassword123!"),
        role="platform_admin",
        is_active=True,
    )
    customer = Customer(name=f"User creation {uuid4()}", slug=f"user-create-{uuid4().hex}")
    db.add_all([actor, customer])
    db.flush()
    organization = Organization(name="User creation organization", customer_id=customer.id)
    db.add(organization)
    db.flush()
    connector = ConnectorConfig(
        organization_id=organization.id,
        connector_type="google_workspace",
        status="connected",
        lifecycle_state="active",
        connection_health="healthy",
        identity_verification_status="verified",
        google_customer_id="C-user-create-postgres",
        admin_subject_email="admin@example.invalid",
        credential_provider="managed_file",
        credential_ref="service-account",
    )
    db.add(connector)
    db.flush()
    return connector, actor


def _confirmation_values(
    *, organization_id: UUID, customer_id: UUID, connector_id: UUID, actor_id: UUID
) -> dict[str, object]:
    return {
        "organization_id": organization_id,
        "customer_id": customer_id,
        "connector_config_id": connector_id,
        "connector_config_revision": 1,
        "actor_user_id": actor_id,
        "google_customer_id": "C-user-create-postgres",
        "target_primary_email": "concurrent@example.invalid",
        "target_email_key": "concurrent@example.invalid",
        "given_name": "Concurrent",
        "family_name": "Fixture",
        "domain_name": "example.invalid",
        "org_unit_id": "id:root",
        "org_unit_path": "/",
        "change_password_at_next_login": True,
        "status": "pending",
        "expires_at": datetime.now(UTC) + timedelta(minutes=5),
    }


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_allows_only_one_durable_claim_for_concurrent_same_address() -> None:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    try:
        with session_local() as db:
            connector, actor = _create_connector(db)
            organization_id = connector.organization_id
            customer_id = connector.organization.customer_id
            connector_id = connector.id
            actor_id = actor.id
            db.commit()

        barrier = threading.Barrier(2)

        def claim_address() -> bool:
            with session_local() as db:
                candidate = GoogleWorkspaceUserCreationConfirmation(
                    **_confirmation_values(
                        organization_id=organization_id,
                        customer_id=customer_id,
                        connector_id=connector_id,
                        actor_id=actor_id,
                    ),
                    token_digest=uuid4().hex + uuid4().hex,
                )
                db.add(candidate)
                barrier.wait(timeout=10)
                try:
                    db.commit()
                except IntegrityError:
                    db.rollback()
                    return False
                return True

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: claim_address(), range(2)))

        assert sorted(results) == [False, True]
        with session_local() as db:
            claims = db.scalars(
                select(GoogleWorkspaceUserCreationConfirmation).where(
                    GoogleWorkspaceUserCreationConfirmation.organization_id == organization_id,
                    GoogleWorkspaceUserCreationConfirmation.target_email_key
                    == "concurrent@example.invalid",
                )
            ).all()
            assert len(claims) == 1
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_atomically_consumes_confirmation_once() -> None:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    try:
        token_digest = uuid4().hex + uuid4().hex
        with session_local() as db:
            connector, actor = _create_connector(db)
            confirmation = GoogleWorkspaceUserCreationConfirmation(
                **_confirmation_values(
                    organization_id=connector.organization_id,
                    customer_id=connector.organization.customer_id,
                    connector_id=connector.id,
                    actor_id=actor.id,
                ),
                token_digest=token_digest,
            )
            db.add(confirmation)
            db.commit()
            confirmation_id = confirmation.id

        barrier = threading.Barrier(2)

        def consume() -> bool:
            with session_local() as db:
                barrier.wait(timeout=10)
                return consume_confirmation(
                    db,
                    GoogleWorkspaceUserCreationConfirmation,
                    confirmation_id=confirmation_id,
                    token_digest=token_digest,
                )

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: consume(), range(2)))

        assert sorted(results) == [False, True]
        with session_local() as db:
            saved = db.get(GoogleWorkspaceUserCreationConfirmation, confirmation_id)
            assert saved is not None
            assert saved.status == "executing"
            assert saved.consumed_at is not None
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
