from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.db.base import Base
from app.models import ConnectorConfig, GoogleWorkspaceGroupMembershipConfirmation, User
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


OWNER_B = "owner@primary.example"
ACTOR_PASSWORD = "UserCreationPostgresPassword123!"


def _service(db, clients):  # type: ignore[no-untyped-def]
    lookup = FakeUserLookup(
        {
            "admin@example.com": identity("admin@example.com", "admin-1"),
            "person@primary.example": identity("person@primary.example", "user-1"),
            OWNER_B: identity(OWNER_B, "owner-1"),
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


def _two_owner_resolution() -> list[FakeDirectoryClient]:
    return [
        group_resolution_client(),
        FakeDirectoryClient(
            {
                "members": [
                    member_response(role="OWNER"),
                    member_response(OWNER_B, google_id="owner-1", role="OWNER"),
                ]
            }
        ),
    ]


def test_postgres_concurrent_demotions_of_the_last_two_owners_leave_one_owner() -> None:
    """Both demotions pass Google's (unchanged) owner count; the ledger lets only one write."""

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

        tokens: dict[str, str] = {}
        for email in ("person@primary.example", OWNER_B):
            with session_local() as db:
                current = db.get(User, actor_id)
                assert current is not None
                service = _service(db, [*_two_owner_resolution(), *_two_owner_resolution()])
                grant = service.reauthenticate(
                    actor=current,
                    organization_id=organization_id,
                    group_email="team@primary.example",
                    member_email=email,
                    target_role="MEMBER",
                    password=ACTOR_PASSWORD,
                    session_binding="session",
                )
                tokens[email] = service.preview(
                    actor=current,
                    organization_id=organization_id,
                    group_email="team@primary.example",
                    member_email=email,
                    target_role="MEMBER",
                    session_binding="session",
                    reauthentication_token=grant.reauthentication_token,
                ).confirmation_token

        barrier = threading.Barrier(2)
        writes: list[FakeDirectoryClient] = []
        lock = threading.Lock()

        def demote(email: str) -> str:
            google_id = "user-1" if email != OWNER_B else "owner-1"
            write = FakeDirectoryClient(member_response(email, google_id=google_id))
            with lock:
                writes.append(write)
            with session_local() as db:
                current = db.get(User, actor_id)
                assert current is not None
                service = _service(db, [*_two_owner_resolution(), write])
                barrier.wait(timeout=10)
                try:
                    service.execute(
                        actor=current,
                        organization_id=organization_id,
                        confirmation_token=tokens[email],
                        target_role="MEMBER",
                        typed_confirmation=email,
                        session_binding="session",
                    )
                except GoogleWorkspaceError as error:
                    return error.code.value
                return "updated"

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(demote, ["person@primary.example", OWNER_B]))

        assert sorted(results) == [
            GoogleWorkspaceErrorCode.GROUP_ROLE_LAST_OWNER_PROTECTED.value,
            "updated",
        ]
        assert sum(len(write.calls) for write in writes) == 1
        with session_local() as db:
            statuses = sorted(
                row.status
                for row in db.scalars(
                    select(GoogleWorkspaceGroupMembershipConfirmation).where(
                        GoogleWorkspaceGroupMembershipConfirmation.organization_id
                        == organization_id
                    )
                )
            )
        assert statuses == ["rejected", "succeeded"]
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_postgres_concurrent_role_change_and_remove_send_at_most_one_write() -> None:
    """Both previews were valid; execution re-checks the other operation under one lock."""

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

        def resolution() -> list[FakeDirectoryClient]:
            return [
                group_resolution_client(),
                FakeDirectoryClient({"members": [member_response()]}),
            ]

        with session_local() as db:
            current = db.get(User, actor_id)
            assert current is not None
            service = _service(db, [*resolution(), *resolution()])
            role_token = service.preview(
                actor=current,
                organization_id=organization_id,
                group_email="team@primary.example",
                member_email="person@primary.example",
                target_role="MANAGER",
                session_binding="session",
                reauthentication_token=None,
            ).confirmation_token
            remove_token = service.groups.preview_change(
                actor=current,
                organization_id=organization_id,
                operation="remove",
                session_binding="session",
                group_email="team@primary.example",
                member_email="person@primary.example",
            ).confirmation_token

        barrier = threading.Barrier(2)
        writes: list[FakeDirectoryClient] = []
        lock = threading.Lock()

        def run(operation: str) -> str:
            # Both writes time out, so the winner's row stays unknown (possibly applied).
            write = FakeDirectoryClient(TimeoutError("private timeout"))
            with lock:
                writes.append(write)
            with session_local() as db:
                current = db.get(User, actor_id)
                assert current is not None
                service = _service(db, [*resolution(), write])
                barrier.wait(timeout=10)
                try:
                    if operation == "role_change":
                        service.execute(
                            actor=current,
                            organization_id=organization_id,
                            confirmation_token=role_token,
                            target_role="MANAGER",
                            typed_confirmation=None,
                            session_binding="session",
                        )
                    else:
                        service.groups.execute_change(
                            actor=current,
                            organization_id=organization_id,
                            operation="remove",
                            session_binding="session",
                            confirmation_token=remove_token,
                        )
                except GoogleWorkspaceError as error:
                    return error.code.value
                return "done"

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(run, ["role_change", "remove"]))

        assert GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED.value in results
        assert sum(len(write.calls) for write in writes) == 1
        with session_local() as db:
            statuses = sorted(
                row.status
                for row in db.scalars(
                    select(GoogleWorkspaceGroupMembershipConfirmation).where(
                        GoogleWorkspaceGroupMembershipConfirmation.organization_id
                        == organization_id
                    )
                )
            )
        assert statuses == ["rejected", "unknown"]
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


class _ReconfigureDuringListing(FakeDirectoryClient):
    """Commits a connector revision bump from another connection during the execute listing."""

    def __init__(self, session_local, organization_id) -> None:  # type: ignore[no-untyped-def]
        super().__init__({"members": []})
        self.session_local = session_local
        self.organization_id = organization_id

    def members(self):  # type: ignore[no-untyped-def]
        with self.session_local() as other:
            other.execute(
                update(ConnectorConfig)
                .where(ConnectorConfig.organization_id == self.organization_id)
                .values(
                    connection_config_revision=ConnectorConfig.connection_config_revision + 1
                )
            )
            other.commit()
        return super().members()


def test_postgres_add_rejects_reconfiguration_committed_by_another_connection() -> None:
    """CORE-003 binding: the pre-consume re-read sees another transaction's revision bump."""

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

        write = FakeDirectoryClient(member_response())
        with session_local() as db:
            current = db.get(User, actor_id)
            assert current is not None
            service = _service(
                db,
                [
                    group_resolution_client(),
                    FakeDirectoryClient({"members": []}),
                    group_resolution_client(),
                    _ReconfigureDuringListing(session_local, organization_id),
                    write,
                ],
            )
            token = service.groups.preview_change(
                actor=current,
                organization_id=organization_id,
                operation="add",
                session_binding="session",
                group_email="team@primary.example",
                member_email="person@primary.example",
            ).confirmation_token
            with pytest.raises(GoogleWorkspaceError) as raised:
                service.groups.execute_change(
                    actor=current,
                    organization_id=organization_id,
                    operation="add",
                    session_binding="session",
                    confirmation_token=token,
                )

        assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_INVALID
        assert write.calls == []
        with session_local() as db:
            row = db.scalar(
                select(GoogleWorkspaceGroupMembershipConfirmation).where(
                    GoogleWorkspaceGroupMembershipConfirmation.organization_id
                    == organization_id
                )
            )
        assert row is not None
        assert row.status == "rejected"
        assert row.consumed_at is None
        assert row.connector_config_revision == 1
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
