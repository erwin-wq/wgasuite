from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.db.base import Base
from app.models import GoogleWorkspaceGroupMembershipConfirmation, User
from app.services.google_workspace_group_member_role import (
    GoogleWorkspaceGroupMemberRoleService,
)
from app.services.google_workspace_groups import GoogleWorkspaceGroupsService
from app.services.google_workspace_mutation_safety import confirmation_token_digest
from tests.test_google_workspace_groups import (
    FakeClientFactory,
    FakeDirectoryClient,
    FakeUserLookup,
    group_resolution_client,
    identity,
    member_response,
)
from tests.test_google_workspace_user_creation_postgres import _create_connector

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)


def _service(db, clients):  # type: ignore[no-untyped-def]
    lookup = FakeUserLookup(
        {
            "admin@example.com": identity("admin@example.com", "admin-1"),
            "person@primary.example": identity("person@primary.example", "user-1"),
        }
    )
    factory = FakeClientFactory(clients)
    groups = GoogleWorkspaceGroupsService(db, factory, lookup)  # type: ignore[arg-type]
    return GoogleWorkspaceGroupMemberRoleService(
        db,
        groups,
        SimpleNamespace(  # type: ignore[arg-type]
            google_workspace_recovery_lockdown=False,
            workspace_tenant_removal_reauthentication_minutes=5,
        ),
    )


def test_postgres_concurrent_role_previews_leave_exactly_one_valid_confirmation() -> None:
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

        def preview() -> str:
            with session_local() as db:
                current = db.get(User, actor_id)
                assert current is not None
                service = _service(
                    db,
                    [
                        group_resolution_client(),
                        FakeDirectoryClient({"members": [member_response()]}),
                    ],
                )
                barrier.wait(timeout=10)
                try:
                    return service.preview(
                        actor=current,
                        organization_id=organization_id,
                        group_email="team@primary.example",
                        member_email="person@primary.example",
                        target_role="MANAGER",
                        session_binding="session",
                        reauthentication_token=None,
                    ).confirmation_token
                except GoogleWorkspaceError as error:
                    return error.code.value

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: preview(), range(2)))

        with session_local() as db:
            rows = db.scalars(
                select(GoogleWorkspaceGroupMembershipConfirmation).where(
                    GoogleWorkspaceGroupMembershipConfirmation.organization_id
                    == organization_id
                )
            ).all()
        assert len(rows) == 1
        digest = rows[0].token_digest
        valid = [token for token in results if confirmation_token_digest(token) == digest]
        assert len(valid) == 1
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_postgres_role_change_row_requires_complete_bindings() -> None:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    try:
        with session_local() as db:
            connector, actor = _create_connector(db)
            db.add(
                GoogleWorkspaceGroupMembershipConfirmation(
                    organization_id=connector.organization_id,
                    actor_user_id=actor.id,
                    operation="role_change",
                    group_google_id="group-1",
                    group_primary_email="team@primary.example",
                    member_google_id="user-1",
                    member_primary_email="person@primary.example",
                    expected_role="MEMBER",
                    target_role="MEMBER",
                    token_digest="c" * 64,
                    expires_at=datetime.now(UTC) + timedelta(minutes=5),
                )
            )
            with pytest.raises(IntegrityError):
                db.commit()
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
