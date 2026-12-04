from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.models import (
    ConnectorConfig,
    Customer,
    GoogleWorkspaceCapabilityEvidence,
    Organization,
    User,
)
from app.services.passwords import hash_password
from app.services.workspace_tenant_lifecycle import LifecycleError, WorkspaceTenantLifecycleService

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_serializes_and_idempotently_replays_concurrent_disable() -> None:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    actor_id: UUID
    connector_id: UUID
    try:
        with session_local() as db:
            actor = User(
                email=f"lifecycle-{uuid4().hex}@example.invalid",
                full_name="Lifecycle concurrency administrator",
                hashed_password=hash_password("LifecycleConcurrencyPassword123!"),
                role="platform_admin",
                is_active=True,
            )
            customer = Customer(name=f"Lifecycle {uuid4()}", slug=f"lifecycle-{uuid4().hex}")
            db.add_all([actor, customer])
            db.flush()
            organization = Organization(
                name="Lifecycle concurrency organization", customer_id=customer.id
            )
            db.add(organization)
            db.flush()
            connector = ConnectorConfig(
                organization_id=organization.id,
                status="connected",
                lifecycle_state="active",
                connection_health="healthy",
                identity_verification_status="verified",
                google_customer_id="C-lifecycle-postgres",
                admin_subject_email="admin@example.invalid",
                credential_provider="managed_file",
                credential_ref="service-account",
                service_account_email="fixture@example.iam.gserviceaccount.com",
                service_account_client_id="123456789012345678901",
            )
            db.add(connector)
            db.commit()
            actor_id = actor.id
            connector_id = connector.id

        barrier = threading.Barrier(2)
        idempotency_key = uuid4()

        def disable() -> tuple[str, bool]:
            with session_local() as db:
                actor = db.get(User, actor_id)
                assert actor is not None
                barrier.wait(timeout=10)
                result = WorkspaceTenantLifecycleService(db).disable(
                    actor,
                    connector_id,
                    SimpleNamespace(
                        expected_config_revision=1,
                        expected_lifecycle_revision=1,
                        idempotency_key=idempotency_key,
                        reason="PostgreSQL concurrency fixture",
                    ),
                )
                return result.lifecycle_state, result.idempotent_replay

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: disable(), range(2)))

        assert sorted(results) == [("disabled", False), ("disabled", True)]
        with session_local() as db:
            connector = db.get(ConnectorConfig, connector_id)
            assert connector is not None
            assert connector.lifecycle_state == "disabled"
            assert connector.lifecycle_revision == 2
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_blocks_a_second_resume_while_verification_is_in_progress() -> None:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    verification_started = threading.Event()
    release_verification = threading.Event()

    class ControlledResumeService(WorkspaceTenantLifecycleService):
        def _verify_existing_binding(self, connector: ConnectorConfig) -> None:
            verification_started.set()
            assert release_verification.wait(timeout=10)

    try:
        with session_local() as db:
            actor = User(
                email=f"resume-{uuid4().hex}@example.invalid",
                full_name="Lifecycle resume administrator",
                hashed_password=hash_password("LifecycleResumePassword123!"),
                role="platform_admin",
                is_active=True,
            )
            customer = Customer(name=f"Resume {uuid4()}", slug=f"resume-{uuid4().hex}")
            db.add_all([actor, customer])
            db.flush()
            organization = Organization(name="Resume organization", customer_id=customer.id)
            db.add(organization)
            db.flush()
            connector = ConnectorConfig(
                organization_id=organization.id,
                status="connected",
                lifecycle_state="disabled",
                connection_health="stale",
                identity_verification_status="verified",
                google_customer_id="C-resume-postgres",
                admin_subject_email="admin@example.invalid",
                credential_provider="managed_file",
                credential_ref="service-account",
                service_account_email="fixture@example.iam.gserviceaccount.com",
                service_account_client_id="123456789012345678901",
            )
            db.add(connector)
            db.flush()
            db.add(
                GoogleWorkspaceCapabilityEvidence(
                    connector_config_id=connector.id,
                    capability_key="directory.users.read",
                    config_revision=connector.connection_config_revision,
                    status="verified",
                )
            )
            db.commit()
            actor_id = actor.id
            connector_id = connector.id

        def resume() -> str:
            with session_local() as db:
                actor = db.get(User, actor_id)
                assert actor is not None
                return (
                    ControlledResumeService(db)
                    .resume(
                        actor,
                        connector_id,
                        SimpleNamespace(
                            expected_config_revision=1,
                            expected_lifecycle_revision=1,
                            idempotency_key=uuid4(),
                            reason="PostgreSQL resume concurrency fixture",
                        ),
                    )
                    .lifecycle_state
                )

        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(resume)
            assert verification_started.wait(timeout=10)
            with pytest.raises(LifecycleError) as duplicate:
                resume()
            assert duplicate.value.code == "tenant_lifecycle_operation_in_progress"
            release_verification.set()
            assert first.result(timeout=10) == "active"
    finally:
        release_verification.set()
        Base.metadata.drop_all(engine)
        engine.dispose()
