from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.db.base import Base
from app.models import GoogleWorkspaceUserUpdateConfirmation, User
from app.services.google_workspace_mutation_safety import (
    acquire_mutation_claim_lock,
    consume_confirmation,
)
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService
from tests.test_google_workspace_user_creation_postgres import _create_connector
from tests.test_google_workspace_user_update import (
    FakeClient,
    FakeDomains,
    FakeFactory,
    FakeLookup,
    FakeRoles,
    raw_user,
)

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")


def _update_confirmation(db: Session) -> GoogleWorkspaceUserUpdateConfirmation:
    connector, actor = _create_connector(db)
    confirmation = GoogleWorkspaceUserUpdateConfirmation(
        organization_id=connector.organization_id,
        customer_id=connector.organization.customer_id,
        connector_config_id=connector.id,
        connector_config_revision=1,
        actor_user_id=actor.id,
        google_customer_id="C-user-create-postgres",
        target_google_id="user-update-1",
        expected_primary_email="profile@example.invalid",
        destination_email_key=None,
        operation="profile_update",
        changed_fields='["department"]',
        requested_changes_digest="a" * 64,
        state_fingerprint="b" * 64,
        token_digest=uuid4().hex + uuid4().hex,
        status="pending",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    db.add(confirmation)
    db.commit()
    return confirmation


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_serializes_shared_user_mutation_claim() -> None:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    try:
        with session_local() as db:
            confirmation = _update_confirmation(db)
            organization_id = confirmation.organization_id

        first_locked = threading.Event()
        release_first = threading.Event()
        second_locked = threading.Event()

        def first_claim() -> None:
            with session_local() as db:
                acquire_mutation_claim_lock(db, organization_id, "user:user-update-1")
                first_locked.set()
                assert release_first.wait(timeout=10)
                db.commit()

        def second_claim() -> None:
            assert first_locked.wait(timeout=10)
            with session_local() as db:
                acquire_mutation_claim_lock(db, organization_id, "user:user-update-1")
                second_locked.set()
                db.commit()

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(first_claim)
            second = executor.submit(second_claim)
            assert first_locked.wait(timeout=10)
            assert not second_locked.wait(timeout=0.25)
            release_first.set()
            first.result(timeout=10)
            second.result(timeout=10)
            assert second_locked.is_set()
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_atomically_consumes_profile_confirmation_once() -> None:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    try:
        with session_local() as db:
            confirmation = _update_confirmation(db)
            confirmation_id = confirmation.id
            token_digest = confirmation.token_digest

        barrier = threading.Barrier(2)

        def consume() -> bool:
            with session_local() as db:
                barrier.wait(timeout=10)
                return consume_confirmation(
                    db,
                    GoogleWorkspaceUserUpdateConfirmation,
                    confirmation_id=confirmation_id,
                    token_digest=token_digest,
                )

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: consume(), range(2)))

        assert sorted(results) == [False, True]
        with session_local() as db:
            saved = db.get(GoogleWorkspaceUserUpdateConfirmation, confirmation_id)
            assert saved is not None
            assert saved.status == "executing"
            assert saved.consumed_at is not None
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_concurrent_profile_previews_issue_only_one_active_token() -> None:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    try:
        with session_local() as db:
            connector, actor = _create_connector(db)
            connector.admin_subject_email = "admin@example.com"
            organization_id = connector.organization_id
            actor_id = actor.id
            db.commit()

        barrier = threading.Barrier(2)

        def preview_profile() -> str:
            with session_local() as db:
                actor = db.get(User, actor_id)
                assert actor is not None
                lookup = FakeLookup()
                service = GoogleWorkspaceUserUpdateService(
                    db,
                    FakeFactory([FakeClient(raw_user())]),
                    lookup,
                    FakeDomains(),
                    FakeRoles(lookup),
                )
                barrier.wait(timeout=10)
                try:
                    preview = service.preview_profile(
                        actor=actor,
                        organization_id=organization_id,
                        target_google_id="user-1",
                        changes={"department": "Engineering"},
                    )
                except GoogleWorkspaceError as error:
                    return error.code.value
                return preview.confirmation_token

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: preview_profile(), range(2)))

        tokens = [value for value in results if not value.startswith("google_")]
        errors = [value for value in results if value.startswith("google_")]
        assert len(tokens) == 1
        assert errors == ["google_user_update_confirmation_used"]
        with session_local() as db:
            confirmations = db.query(GoogleWorkspaceUserUpdateConfirmation).all()
            assert len(confirmations) == 1
            assert confirmations[0].status == "pending"
            assert confirmations[0].token_digest != tokens[0]
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_releases_normalized_claim_lock_after_rollback() -> None:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    try:
        with session_local() as db:
            confirmation = _update_confirmation(db)
            organization_id = confirmation.organization_id

        first_locked = threading.Event()
        release_first = threading.Event()
        second_locked = threading.Event()

        def interrupted_claim() -> None:
            with session_local() as db:
                acquire_mutation_claim_lock(db, organization_id, "ADDRESS:Case@Example.Invalid")
                first_locked.set()
                assert release_first.wait(timeout=10)
                db.rollback()

        def recovery_claim() -> None:
            assert first_locked.wait(timeout=10)
            with session_local() as db:
                acquire_mutation_claim_lock(db, organization_id, "address:case@example.invalid")
                second_locked.set()
                db.commit()

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(interrupted_claim)
            second = executor.submit(recovery_claim)
            assert first_locked.wait(timeout=10)
            assert not second_locked.wait(timeout=0.25)
            release_first.set()
            first.result(timeout=10)
            second.result(timeout=10)
            assert second_locked.is_set()
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
