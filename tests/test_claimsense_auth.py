from claimsense.auth import (
    Principal,
    authenticate,
    create_access_token,
    create_chat_confirmation_token,
    verify_chat_confirmation_token,
)


def test_authenticate_checks_configured_credentials(monkeypatch):
    monkeypatch.setenv("AUTH_USERNAME", "test.handler")
    monkeypatch.setenv("AUTH_PASSWORD", "correct horse battery staple")
    assert authenticate("test.handler", "correct horse battery staple") == Principal(
        "test.handler", "claims_handler"
    )
    assert authenticate("test.handler", "incorrect") is None
    assert authenticate("wrong.handler", "correct horse battery staple") is None


def test_jwt_is_created_for_authenticated_principal(monkeypatch):
    monkeypatch.setenv("AUTH_JWT_SECRET", "a-secret-with-more-than-thirty-two-characters")
    token, expires = create_access_token(Principal("handler-1", "claims_handler"))
    assert token.count(".") == 2
    assert expires == 1800


def test_chat_confirmation_token_is_bound_to_principal_claim_and_thread(monkeypatch):
    monkeypatch.setenv("AUTH_JWT_SECRET", "a-secret-with-more-than-thirty-two-characters")
    principal = Principal("handler-1", "claims_handler")
    token = create_chat_confirmation_token(principal, "CLM-20260001", "a" * 32)
    assert verify_chat_confirmation_token(token, principal, "CLM-20260001", "a" * 32)
    assert not verify_chat_confirmation_token(token, principal, "CLM-20260002", "a" * 32)
    assert not verify_chat_confirmation_token(token, Principal("other-handler", "claims_handler"), "CLM-20260001", "a" * 32)
    assert not verify_chat_confirmation_token("invalid", principal, "CLM-20260001", "a" * 32)
