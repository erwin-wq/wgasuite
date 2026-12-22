"""Preview re-issue vs. a concurrent consume on PostgreSQL, across real sessions.

The re-issue is a conditional UPDATE (same status and token digest the preview read), so a row
another session consumed and wrote in between is never put back to ``pending``. Google clients
are fakes; nothing contacts Google.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.db.base import Base
from app.models import (
    GoogleWorkspaceDelegateConfirmation,
    GoogleWorkspaceUserStatusConfirmation,
    User,
)
from app.services import google_workspace_gmail_delegation, google_workspace_user_status
from app.services.google_workspace_mutation_safety import (
    acquire_mutation_claim_lock,
    confirmation_token_digest,
    consume_confirmation,
    reissue_confirmation,
)
from app.services.passwords import hash_password
from tests import test_google_workspace_gmail_delegation as gmail_tests
from tests import test_google_workspace_user_status as status_tests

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
        # Production default: objects expire on commit.
        yield sessionmaker(bind=engine)
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _seed_admin(db: Session) -> None:
    db.add(
        User(
            email="admin@example.local",
            full_name="Synthetic administrator",
            hashed_password=hash_password("ReissueRacePostgresPassword123!"),
            role="platform_admin",
            is_active=True,
        )
    )
    db.commit()


def test_gmail_reissue_never_resets_a_row_another_session_consumed_and_wrote(
    pg: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    with pg() as previewer, pg() as executor:
        _seed_admin(previewer)
        t = gmail_tests
        created = t.FakeGmailClient({"delegateEmail": "delegate@example.com"})
        service, factory, _, organization_id, actor = t.delegation_service(
            previewer,
            [t.FakeGmailClient({"delegates": []}), t.FakeGmailClient({"delegates": []}), created],
        )
        first = t.preview_create(service, actor, organization_id)
        model = GoogleWorkspaceDelegateConfirmation
        digest = confirmation_token_digest(first.confirmation_token)

        def racing(db: Session, model_: Any, row: Any, values: Any, **kwargs: Any) -> None:
            # Another request consumes the still-pending first token and records its write.
            row_id = executor.scalar(select(model.id).where(model.token_digest == digest))
            assert consume_confirmation(
                executor, model, confirmation_id=row_id, token_digest=digest
            )
            executor.execute(update(model).where(model.id == row_id).values(status="succeeded"))
            executor.commit()
            reissue_confirmation(db, model_, row, values, **kwargs)

        monkeypatch.setattr(google_workspace_gmail_delegation, "reissue_confirmation", racing)
        with pytest.raises(GoogleWorkspaceError) as raised:
            t.preview_create(service, actor, organization_id)
        assert raised.value.code == GoogleWorkspaceErrorCode.GMAIL_CONFIRMATION_USED

        previewer.expire_all()
        row = previewer.scalar(select(model))
        assert row is not None and row.status == "succeeded" and row.token_digest == digest
        with pytest.raises(GoogleWorkspaceError):
            service.execute_change(
                actor=actor,
                organization_id=organization_id,
                operation="create",
                confirmation_token=first.confirmation_token,
            )
        assert created.delegates_resource.method is None  # no create was ever sent


def test_user_status_reissue_refuses_a_row_changed_by_another_session(
    pg: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    with pg() as previewer, pg() as other:
        _seed_admin(previewer)
        t = status_tests
        target = t.identity("person@example.com", "user-1")
        service, _, connector, actor, _ = t.status_service(previewer, [], target=target)

        def preview() -> Any:
            return service.preview_change(
                actor=actor,
                organization_id=connector.organization_id,
                operation="suspend",
                user_email=target.primary_email,
            )

        preview()
        model = GoogleWorkspaceUserStatusConfirmation
        # The first approval lapsed, so a new preview may re-issue the row ...
        previewer.execute(
            update(model).values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
        previewer.commit()

        def racing(db: Session, model_: Any, row: Any, values: Any, **kwargs: Any) -> None:
            # ... but another session changes it after this preview read it.
            other.execute(update(model).where(model.id == row.id).values(status="executing"))
            other.commit()
            reissue_confirmation(db, model_, row, values, **kwargs)

        monkeypatch.setattr(google_workspace_user_status, "reissue_confirmation", racing)
        with pytest.raises(GoogleWorkspaceError) as raised:
            preview()
        assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_CONFIRMATION_USED
        previewer.expire_all()
        assert previewer.scalar(select(model.status)) == "executing"


def test_user_status_execute_waits_for_the_preview_user_claim(
    pg: sessionmaker[Session],
) -> None:
    with pg() as executor, pg() as holder:
        _seed_admin(executor)
        t = status_tests
        target = t.identity("person@example.com", "user-1")
        client = t.FakeDirectoryClient(t.google_response(target, True))
        service, _, connector, actor, _ = t.status_service(executor, [client], target=target)
        result = service.preview_change(
            actor=actor,
            organization_id=connector.organization_id,
            operation="suspend",
            user_email=target.primary_email,
        )
        # A concurrent preview of the same user holds the per-user claim and re-issues the row.
        acquire_mutation_claim_lock(holder, connector.organization_id, "user:user-1")
        holder.execute(
            update(GoogleWorkspaceUserStatusConfirmation).values(token_digest="f" * 64)
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                service.execute_change,
                actor=actor,
                organization_id=connector.organization_id,
                operation="suspend",
                confirmation_token=result.confirmation_token,
            )
            time.sleep(0.5)
            assert not future.done(), "execute must wait for the per-user claim"
            holder.commit()
            with pytest.raises(GoogleWorkspaceError):
                future.result(timeout=30)
        assert all(call.get("method") != "update" for call in client.calls)
