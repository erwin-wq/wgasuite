"""Some families recover a stuck target by a new preview, but only once it is stale.

Gmail delegation, group membership add/remove, group member role, OU create and OU description
have no resolve-unknown endpoint, and their reconcile refuses an expired confirmation, so a new
preview is their only recovery path. User OU move and user status keep this path next to the
read-only resolver in ``google_workspace_user_change_resolution.py``. The preview gate and
``reissue_confirmation(..., recover_stale_in_flight=True)`` agree on one rule:

* ``unknown`` blocks while its confirmation window is open and is recoverable once it expired;
* ``executing`` blocks for the whole execution lease (also past the five-minute window, while a
  live request may still be waiting on Google) and is recoverable once the lease is over.

Every transition is also bound to the token digest of the attempt, so a late outcome, reconcile
or rejection of attempt 1 can never close attempt 2 on the same reused row. Google clients are
fakes; nothing contacts Google.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import (
    GoogleWorkspaceDelegateConfirmation,
    GoogleWorkspaceGroupMembershipConfirmation,
)
from app.services.google_workspace_gmail_delegation import (
    GmailDelegateReconciliationError,
    GoogleWorkspaceGmailDelegationReconciliationService,
)
from app.services.google_workspace_mutation_safety import (
    CONFIRMATION_LIFETIME,
    EXECUTION_LEASE,
    confirmation_token_digest,
    consume_confirmation,
)
from tests import test_google_workspace_gmail_delegation as gmail_tests
from tests import test_google_workspace_groups as groups_tests
from tests.orgunit_write_fakes import SESSION
from tests.test_confirmation_reissue_race import CASES

NO_RESOLVER_FAMILIES = (
    "gmail_delegation",
    "group_membership",
    "group_member_role",
    "orgunit_create",
    "orgunit_description",
    "user_orgunit_move",
    "user_status",
)
IN_USE_CODES = {
    GoogleWorkspaceErrorCode.GMAIL_CONFIRMATION_USED,
    GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_CONFIRMATION_USED,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_CONFIRMATION_USED,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CONFIRMATION_USED,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CONFIRMATION_USED,
}

# name -> (status, consumed_at offset, expires_at offset, recoverable)
_SECOND = timedelta(seconds=1)
SCENARIOS: dict[str, tuple[str, timedelta, timedelta, bool]] = {
    "unknown_fresh": ("unknown", -_SECOND, CONFIRMATION_LIFETIME - _SECOND, False),
    "unknown_aged": ("unknown", -2 * _SECOND, -_SECOND, True),
    "executing_fresh": ("executing", -_SECOND, CONFIRMATION_LIFETIME - _SECOND, False),
    # Past the five-minute confirmation window, but the request may still be live.
    "executing_inside_lease": (
        "executing",
        -(EXECUTION_LEASE - timedelta(minutes=1)),
        -timedelta(minutes=1),
        False,
    ),
    "executing_past_lease": ("executing", -(EXECUTION_LEASE + _SECOND), -_SECOND, True),
}


def _row(db: Session, model: Any) -> Any:
    db.expire_all()
    row = db.scalar(select(model))
    assert row is not None
    return row


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
@pytest.mark.parametrize("family", NO_RESOLVER_FAMILIES)
def test_in_flight_row_blocks_while_fresh_and_recovers_when_aged(
    db_session: Session, family: str, scenario: str
) -> None:
    status, consumed_offset, expires_offset, recoverable = SCENARIOS[scenario]
    case = CASES[family](db_session)
    first = case.preview()
    now = datetime.now(UTC)
    db_session.execute(
        update(case.model).values(
            status=status,
            consumed_at=now + consumed_offset,
            expires_at=now + expires_offset,
        )
    )
    db_session.commit()
    before = _row(db_session, case.model)
    digest_before = before.token_digest
    assert digest_before == confirmation_token_digest(first.confirmation_token)

    if not recoverable:
        with pytest.raises(GoogleWorkspaceError) as exc_info:
            case.preview()
        assert exc_info.value.code in IN_USE_CODES
        row = _row(db_session, case.model)
        assert (row.status, row.token_digest) == (status, digest_before)
        return

    second = case.preview()
    row = _row(db_session, case.model)
    assert row.status == "pending"
    assert row.consumed_at is None
    assert row.token_digest == confirmation_token_digest(second.confirmation_token)
    assert row.token_digest != digest_before


# -- late transitions of an earlier attempt -------------------------------------------------


def _gmail_service(db: Session, clients: list[Any]) -> tuple[Any, Any, Any]:
    service, _, _, organization_id, actor = gmail_tests.delegation_service(db, clients)
    return service, organization_id, actor


def _gmail_execute(service: Any, organization_id: Any, actor: Any, token: str) -> Any:
    return service.execute_change(
        actor=actor, organization_id=organization_id, operation="create", confirmation_token=token
    )


def _age_past_lease(db: Session, model: Any) -> None:
    past = datetime.now(UTC) - EXECUTION_LEASE - _SECOND
    db.execute(update(model).values(consumed_at=past, expires_at=past))
    db.commit()


def test_gmail_late_outcome_of_attempt_one_never_closes_attempt_two(
    db_session: Session,
) -> None:
    model = GoogleWorkspaceDelegateConfirmation
    empty = {"delegates": []}
    service, organization_id, actor = _gmail_service(
        db_session, [gmail_tests.FakeGmailClient(empty) for _ in range(3)]
    )
    first = gmail_tests.preview_create(service, actor, organization_id)
    second: list[Any] = []

    def slow_write(**_: Any) -> None:
        # Attempt 1's write hangs past the lease; attempt 2 recovers the row and is consumed.
        _age_past_lease(db_session, model)
        second.append(gmail_tests.preview_create(service, actor, organization_id))
        row = _row(db_session, model)
        assert consume_confirmation(
            db_session,
            model,
            confirmation_id=row.id,
            token_digest=confirmation_token_digest(second[0].confirmation_token),
        )
        # ... and only now does Google answer attempt 1.

    service._execute_google_change = slow_write  # type: ignore[method-assign]
    result = _gmail_execute(service, organization_id, actor, first.confirmation_token)
    assert result.outcome == "created"  # attempt 1 reports what Google answered to it
    row = _row(db_session, model)
    assert row.status == "executing"
    assert row.token_digest == confirmation_token_digest(second[0].confirmation_token)


def test_gmail_ambiguous_late_outcome_of_attempt_one_never_closes_attempt_two(
    db_session: Session,
) -> None:
    model = GoogleWorkspaceDelegateConfirmation
    empty = {"delegates": []}
    service, organization_id, actor = _gmail_service(
        db_session, [gmail_tests.FakeGmailClient(empty) for _ in range(3)]
    )
    first = gmail_tests.preview_create(service, actor, organization_id)
    second: list[Any] = []

    def slow_timeout(**_: Any) -> None:
        _age_past_lease(db_session, model)
        second.append(gmail_tests.preview_create(service, actor, organization_id))
        row = _row(db_session, model)
        assert consume_confirmation(
            db_session,
            model,
            confirmation_id=row.id,
            token_digest=confirmation_token_digest(second[0].confirmation_token),
        )
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT)

    service._execute_google_change = slow_timeout  # type: ignore[method-assign]
    with pytest.raises(GoogleWorkspaceError):
        _gmail_execute(service, organization_id, actor, first.confirmation_token)
    row = _row(db_session, model)
    assert row.status == "executing"
    assert row.token_digest == confirmation_token_digest(second[0].confirmation_token)


def test_gmail_late_reconcile_of_attempt_one_never_closes_attempt_two(
    db_session: Session,
) -> None:
    model = GoogleWorkspaceDelegateConfirmation
    service, _, organization_id, actor, token = gmail_tests.ambiguous_change(
        db_session,
        operation="create",
        reconciliation_responses=[{"delegates": []}, gmail_tests.delegate_response()],
    )
    assert _row(db_session, model).status == "unknown"
    second: list[Any] = []
    raced: list[bool] = []
    real_list = service._list_for_owner

    def slow_observation(*args: Any, **kwargs: Any) -> Any:
        if not raced:
            raced.append(True)
            # While attempt 1's reconcile waits on Google, its window expires and attempt 2
            # recovers the row and is consumed.
            past = datetime.now(UTC) - _SECOND
            db_session.execute(update(model).values(expires_at=past))
            db_session.commit()
            second.append(gmail_tests.preview_create(service, actor, organization_id))
            row = _row(db_session, model)
            assert consume_confirmation(
                db_session,
                model,
                confirmation_id=row.id,
                token_digest=confirmation_token_digest(second[0].confirmation_token),
            )
        return real_list(*args, **kwargs)

    service._list_for_owner = slow_observation  # type: ignore[method-assign]
    reconciler = GoogleWorkspaceGmailDelegationReconciliationService(
        db_session, service, poll_delays=(0,)
    )
    with pytest.raises(GmailDelegateReconciliationError) as exc_info:
        reconciler.reconcile_change(
            actor=actor, organization_id=organization_id, operation="create",
            confirmation_token=token,
        )
    assert exc_info.value.code == GoogleWorkspaceErrorCode.GMAIL_RECONCILIATION_NOT_AVAILABLE
    row = _row(db_session, model)
    assert row.status == "executing"
    assert row.token_digest == confirmation_token_digest(second[0].confirmation_token)


def test_gmail_stale_reject_of_attempt_one_leaves_attempt_two_pending(
    db_session: Session,
) -> None:
    model = GoogleWorkspaceDelegateConfirmation
    empty = {"delegates": []}
    service, organization_id, actor = _gmail_service(
        db_session,
        [
            gmail_tests.FakeGmailClient(empty),  # preview 1
            gmail_tests.FakeGmailClient(empty),  # preview 2 (inside attempt 1's read)
            gmail_tests.FakeGmailClient(gmail_tests.delegate_response()),  # attempt 1's read
        ],
    )
    first = gmail_tests.preview_create(service, actor, organization_id)
    second: list[Any] = []
    raced: list[bool] = []
    real_list = service._list_for_owner

    def racing_read(*args: Any, **kwargs: Any) -> Any:
        if not raced:
            raced.append(True)
            second.append(gmail_tests.preview_create(service, actor, organization_id))
        return real_list(*args, **kwargs)

    service._list_for_owner = racing_read  # type: ignore[method-assign]
    with pytest.raises(GoogleWorkspaceError) as exc_info:
        _gmail_execute(service, organization_id, actor, first.confirmation_token)
    assert exc_info.value.code == GoogleWorkspaceErrorCode.GMAIL_DELEGATE_ALREADY_EXISTS
    row = _row(db_session, model)
    assert row.status == "pending"
    assert row.token_digest == confirmation_token_digest(second[0].confirmation_token)


def _groups_setup(db: Session) -> tuple[Any, Any, Any, dict[str, Any]]:
    t = groups_tests
    clients = []
    for _ in range(3):
        clients += [t.group_resolution_client(), t.FakeDirectoryClient({"members": []})]
    service, _, organization_id, actor = t.groups_service(db, clients)
    kwargs = {
        "actor": actor,
        "organization_id": organization_id,
        "operation": "add",
        "session_binding": SESSION,
    }
    return service, organization_id, actor, kwargs


@pytest.mark.parametrize("outcome", ["succeeded", "timeout"])
def test_group_membership_late_outcome_of_attempt_one_never_closes_attempt_two(
    db_session: Session, outcome: str
) -> None:
    model = GoogleWorkspaceGroupMembershipConfirmation
    service, _, _, kwargs = _groups_setup(db_session)

    def preview() -> Any:
        return service.preview_change(
            **kwargs, group_email="team@primary.example", member_email="person@primary.example"
        )

    first = preview()
    second: list[Any] = []

    def slow_write(*_: Any, **__: Any) -> None:
        _age_past_lease(db_session, model)
        second.append(preview())
        row = _row(db_session, model)
        assert consume_confirmation(
            db_session,
            model,
            confirmation_id=row.id,
            token_digest=confirmation_token_digest(second[0].confirmation_token),
        )
        if outcome == "timeout":
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT)

    service._execute_google_change = slow_write  # type: ignore[method-assign]
    if outcome == "timeout":
        with pytest.raises(GoogleWorkspaceError):
            service.execute_change(**kwargs, confirmation_token=first.confirmation_token)
    else:
        result = service.execute_change(**kwargs, confirmation_token=first.confirmation_token)
        assert result.outcome == "added"
    row = _row(db_session, model)
    assert row.status == "executing"
    assert row.token_digest == confirmation_token_digest(second[0].confirmation_token)
