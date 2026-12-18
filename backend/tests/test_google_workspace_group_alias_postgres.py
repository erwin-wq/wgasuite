from __future__ import annotations

import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.db.base import Base
from app.models import User
from app.services.google_workspace_group_alias import GoogleWorkspaceGroupAliasService
from app.services.google_workspace_groups import GoogleWorkspaceGroupsService
from tests.test_google_workspace_group_alias import (
    CUSTOMER,
    FakeFactory,
    FakeLookup,
    alias_list,
    group,
    not_found,
)
from tests.test_google_workspace_user_creation_postgres import _create_connector
from tests.test_google_workspace_user_update import FakeDomains

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")


def _script(group_id: str) -> list[Any]:
    value = group(id=group_id)
    return [
        value,
        {"groups": [value]},
        alias_list(group_id=group_id),
        not_found(),
        {"users": []},
    ]


def _run_concurrently(requests: list[tuple[str, str]]) -> list[str]:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    try:
        with session_local() as db:
            connector, actor = _create_connector(db)
            connector.admin_subject_email = "admin@example.com"
            connector.google_customer_id = CUSTOMER
            organization_id: UUID = connector.organization_id
            actor_id = actor.id
            db.commit()

        barrier = threading.Barrier(len(requests))

        def preview(request: tuple[str, str]) -> str:
            group_id, alias = request
            with session_local() as db:
                actor = db.get(User, actor_id)
                assert actor is not None
                factory = FakeFactory(_script(group_id))
                lookup = FakeLookup()
                service = GoogleWorkspaceGroupAliasService(
                    db,
                    factory,  # type: ignore[arg-type]
                    GoogleWorkspaceGroupsService(db, factory, lookup),  # type: ignore[arg-type]
                    lookup,  # type: ignore[arg-type]
                    FakeDomains(),  # type: ignore[arg-type]
                )
                barrier.wait(timeout=10)
                try:
                    result = service.preview_add(
                        actor=actor,
                        organization_id=organization_id,
                        group_google_id=group_id,
                        alias=alias,
                        session_binding="session",
                    )
                except GoogleWorkspaceError as error:
                    return error.code.value
                return result.confirmation_token

        run: Callable[[tuple[str, str]], str] = preview
        with ThreadPoolExecutor(max_workers=len(requests)) as executor:
            return list(executor.map(run, requests))
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_concurrent_previews_for_one_group_issue_one_claim() -> None:
    results = _run_concurrently(
        [("group-1", "sales@example.test"), ("group-1", "support@example.test")]
    )
    tokens = [value for value in results if not value.startswith("google_")]
    errors = [value for value in results if value.startswith("google_")]
    assert len(tokens) == 1
    assert errors == ["google_group_alias_confirmation_used"]


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_concurrent_previews_for_one_address_on_two_groups_issue_one_claim() -> None:
    results = _run_concurrently(
        [("group-1", "shared@example.test"), ("group-2", "shared@example.test")]
    )
    tokens = [value for value in results if not value.startswith("google_")]
    errors = [value for value in results if value.startswith("google_")]
    assert len(tokens) == 1
    assert errors == ["google_group_alias_address_conflict"]
