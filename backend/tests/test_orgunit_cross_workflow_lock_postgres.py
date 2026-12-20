"""Cross-workflow OU claim on PostgreSQL: one advisory lock serializes OU writes and deletes."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.db.base import Base
from app.models import User
from app.services.google_workspace_mutation_safety import (
    acquire_mutation_claim_lock,
    orgunit_claim,
)
from app.services.passwords import hash_password
from tests.orgunit_write_fakes import SESSION
from tests.test_google_workspace_orgunit_write_hardening import HARNESSES
from tests.test_orgunit_cross_workflow_lock import add_ou_delete

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)


@pytest.fixture
def pg() -> Iterator[sessionmaker[Session]]:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_orgunit_claim_is_the_same_lock_with_or_without_prefix(
    pg: sessionmaker[Session],
) -> None:
    organization_id = uuid4()
    with pg() as holder, pg() as other:
        acquire_mutation_claim_lock(holder, organization_id, orgunit_claim("id:ou-1"))
        other.execute(text("SET LOCAL lock_timeout = '200ms'"))
        with pytest.raises(OperationalError):
            acquire_mutation_claim_lock(other, organization_id, orgunit_claim("ou-1"))
        other.rollback()
        holder.rollback()


def test_move_preview_waits_for_the_delete_claim_then_refuses(pg: sessionmaker[Session]) -> None:
    with pg() as mover, pg() as deleter:
        # The shared fixtures expect the seeded local platform administrator.
        mover.add(
            User(
                email="admin@example.local",
                full_name="Synthetic administrator",
                hashed_password=hash_password("CrossWorkflowPostgresPassword123!"),
                role="platform_admin",
                is_active=True,
            )
        )
        mover.commit()
        harness = HARNESSES["user_orgunit_move"](mover)
        organization_id = harness.connector.organization_id
        # The delete holds the OU claim and has written (not yet committed) its pending row.
        acquire_mutation_claim_lock(deleter, organization_id, orgunit_claim("id:engineering"))
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(harness.preview, SESSION)
            time.sleep(0.5)
            assert not future.done(), "the move preview must wait for the OU claim"
            add_ou_delete(
                deleter,
                organization_id=organization_id,
                customer_id=harness.connector.organization.customer_id,
                connector_id=harness.connector.id,
                actor_id=harness.actor.id,
                org_unit_id="id:engineering",
            )  # commits, releasing the claim
            with pytest.raises(GoogleWorkspaceError) as raised:
                future.result(timeout=30)
        assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PENDING
        assert harness.writes() == 0
