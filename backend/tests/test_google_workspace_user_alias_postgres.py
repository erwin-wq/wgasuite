from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.db.base import Base
from app.models import User
from app.services.google_workspace_user_alias import GoogleWorkspaceUserAliasService
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService
from tests.test_google_workspace_user_alias import FakeFactory, alias_list
from tests.test_google_workspace_user_creation_postgres import _create_connector
from tests.test_google_workspace_user_update import FakeDomains, FakeLookup, FakeRoles

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_concurrent_alias_previews_issue_only_one_active_claim() -> None:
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
                actor = db.get(User, actor_id)
                assert actor is not None
                lookup = FakeLookup()
                factory = FakeFactory([alias_list(), {"users": []}])
                update = GoogleWorkspaceUserUpdateService(
                    db, factory, lookup, FakeDomains(), FakeRoles(lookup)
                )
                service = GoogleWorkspaceUserAliasService(
                    db, factory, update, FakeDomains()
                )
                barrier.wait(timeout=10)
                try:
                    result = service.preview_add(
                        actor=actor,
                        organization_id=organization_id,
                        target_google_id="user-1",
                        alias="casey.alias@example.test",
                    )
                except GoogleWorkspaceError as error:
                    return error.code.value
                return result.confirmation_token

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: preview(), range(2)))
        tokens = [value for value in results if not value.startswith("google_")]
        errors = [value for value in results if value.startswith("google_")]
        assert len(tokens) == 1
        assert errors == ["google_user_alias_confirmation_used"]
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
