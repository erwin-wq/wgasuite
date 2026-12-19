from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.services import tokens
from app.services.tokens import (
    _base64url_decode_json,
    _base64url_json,
    _sign,
    access_token_session_binding,
    decode_access_token,
    encode_access_token,
)

SECRET = "unit-test-secret-key-0123456789abcdef"
FROZEN_NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):  # type: ignore[override]
        return FROZEN_NOW if tz is None else FROZEN_NOW.astimezone(tz)


@pytest.fixture
def frozen_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tokens, "datetime", _FrozenDatetime)


def _payload(token: str) -> dict:
    return _base64url_decode_json(token.split(".")[1])


def test_tokens_issued_in_same_second_differ_and_have_distinct_bindings(frozen_time: None) -> None:
    claims = {"email": "admin@example.local", "role": "platform_admin"}
    first = encode_access_token("user-1", SECRET, 480, claims)
    second = encode_access_token("user-1", SECRET, 480, claims)

    first_payload, second_payload = _payload(first), _payload(second)
    assert first_payload["exp"] == second_payload["exp"]
    assert first_payload["jti"] != second_payload["jti"]
    assert first != second
    assert access_token_session_binding(first, SECRET) != access_token_session_binding(
        second, SECRET
    )
    assert decode_access_token(first, SECRET) is not None
    assert decode_access_token(second, SECRET) is not None


def test_jti_cannot_be_overridden_by_extra_claims() -> None:
    token = encode_access_token("user-1", SECRET, 5, {"jti": "fixed"})
    jti = _payload(token)["jti"]
    assert jti != "fixed"
    assert len(jti) >= 16


def _signed_token(payload: dict) -> str:
    signing_input = ".".join(
        [_base64url_json({"alg": "HS256", "typ": "JWT"}), _base64url_json(payload)]
    )
    return f"{signing_input}.{_sign(signing_input, SECRET)}"


@pytest.mark.parametrize("jti", [None, "", "short", 12345])
def test_validly_signed_token_without_proper_jti_is_rejected(jti: object) -> None:
    payload: dict = {"sub": "user-1", "exp": int(datetime.now(UTC).timestamp()) + 600}
    if jti is not None:
        payload["jti"] = jti
    assert decode_access_token(_signed_token(payload), SECRET) is None


def test_two_logins_in_same_second_return_different_tokens(
    client: TestClient, frozen_time: None
) -> None:
    credentials = {"email": "admin@example.local", "password": "ChangeMe123!"}
    first = client.post("/api/v1/auth/login", json=credentials)
    second = client.post("/api/v1/auth/login", json=credentials)
    assert first.status_code == second.status_code == 200
    first_token, second_token = first.json()["access_token"], second.json()["access_token"]
    assert first_token != second_token
    assert _payload(first_token)["exp"] == _payload(second_token)["exp"]
