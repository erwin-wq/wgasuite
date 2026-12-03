from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.models import (
    ConnectorConfig,
    Customer,
    GoogleWorkspaceCapabilityEvidence,
    Organization,
    User,
    WorkspaceConnectionCandidate,
    WorkspaceConnectionCandidateEvidence,
)
from app.services.passwords import hash_password
from app.services.workspace_connection_replacement import (
    ReplacementError,
    WorkspaceConnectionReplacementService,
)

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_serializes_candidate_creation_and_idempotent_promotion() -> None:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    actor_id: UUID
    connector_id: UUID
    try:
        with session_local() as db:
            actor = User(
                email=f"replacement-{uuid4().hex}@example.invalid",
                full_name="Replacement test administrator",
                hashed_password=hash_password("ReplacementTestPassword123!"),
                role="platform_admin",
                is_active=True,
            )
            customer = Customer(name=f"Replacement {uuid4()}", slug=f"replacement-{uuid4().hex}")
            db.add_all([actor, customer])
            db.flush()
            organization = Organization(name="Replacement organization", customer_id=customer.id)
            db.add(organization)
            db.flush()
            connector = ConnectorConfig(
                organization_id=organization.id,
                status="connected",
                lifecycle_state="active",
                connection_health="healthy",
                identity_verification_status="verified",
                google_customer_id="C-postgres-lock-test",
                admin_subject_email="admin@example.invalid",
                credential_provider="managed_file",
                credential_ref="service-account",
                service_account_email="service@example.iam.gserviceaccount.com",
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

        barrier = threading.Barrier(2)

        def create_candidate() -> tuple[str, UUID | str]:
            with session_local() as db:
                actor = db.get(User, actor_id)
                connector = db.get(ConnectorConfig, connector_id)
                assert actor is not None and connector is not None
                barrier.wait(timeout=10)
                try:
                    candidate = WorkspaceConnectionReplacementService(db).create(
                        actor,
                        connector.id,
                        SimpleNamespace(
                            workflow="credential_rotation",
                            expected_active_revision=connector.connection_config_revision,
                            admin_subject_email=None,
                            selected_capability_ids=["directory.users.read"],
                        ),
                    )
                    return "created", candidate.id
                except ReplacementError as error:
                    return "rejected", error.code

        with ThreadPoolExecutor(max_workers=2) as executor:
            creation_results = list(executor.map(lambda _: create_candidate(), range(2)))

        assert sorted(result[0] for result in creation_results) == ["created", "rejected"]
        assert {result[1] for result in creation_results if result[0] == "rejected"} == {
            "replacement_candidate_exists"
        }

        with session_local() as db:
            candidate = db.scalar(
                select(WorkspaceConnectionCandidate).where(
                    WorkspaceConnectionCandidate.connector_config_id == connector_id
                )
            )
            assert candidate is not None
            candidate.status = "verified"
            candidate.verified_google_customer_id = "C-postgres-lock-test"
            candidate.verified_revision = candidate.revision
            db.add(
                WorkspaceConnectionCandidateEvidence(
                    candidate_id=candidate.id,
                    capability_key="directory.users.read",
                    candidate_revision=candidate.revision,
                    status="verified",
                    checked_at=candidate.updated_at,
                    request_count=1,
                )
            )
            db.commit()
            candidate_id = candidate.id
            candidate_revision = candidate.revision

        promotion_key = uuid4()
        promotion_barrier = threading.Barrier(2)

        def promote_candidate() -> int | None:
            with session_local() as db:
                actor = db.get(User, actor_id)
                assert actor is not None
                promotion_barrier.wait(timeout=10)
                promoted = WorkspaceConnectionReplacementService(db).promote(
                    actor,
                    connector_id,
                    candidate_id,
                    SimpleNamespace(
                        revision=candidate_revision,
                        expected_active_revision=1,
                        idempotency_key=promotion_key,
                    ),
                )
                return promoted.promoted_active_revision

        with ThreadPoolExecutor(max_workers=2) as executor:
            promotion_results = list(executor.map(lambda _: promote_candidate(), range(2)))

        assert promotion_results == [2, 2]
        with session_local() as db:
            connector = db.get(ConnectorConfig, connector_id)
            candidate = db.get(WorkspaceConnectionCandidate, candidate_id)
            assert connector is not None and candidate is not None
            assert connector.connection_config_revision == 2
            assert candidate.status == "promoted"
            assert candidate.promotion_idempotency_key == promotion_key
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
