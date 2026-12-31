"""Local password-grant boundaries without contacting Anycubic."""

from __future__ import annotations

import base64
import hashlib
import json
import unittest
from itertools import product
from types import SimpleNamespace
from unittest.mock import (
    Mock,
    patch,
)

from custom_components.anyprinthub import password_login as login


def access_token(**changes):
    claims = {
        "iss": "https://uc.makeronline.com",
        "aud": "test-client",
        "tokenType": "access-token",
        "id": "synthetic-user",
        "scope": "read",
        **changes,
    }
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return "eyJhbGciOiJ0ZXN0In0." + payload + ".test-signature"


class Response:
    def __init__(self, status, body):
        self.status = status
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.content = self

    async def iter_chunked(self, size):
        # Deliberately fragmented JSON must still be parsed correctly.
        for start in range(0, len(self.body), 7):
            yield self.body[start:start + 7]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


class PasswordRequestTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.logger = Mock()
        self.logger_patch = patch.object(login, "LOGGER", self.logger)
        self.logger_patch.start()
        self.addCleanup(self.logger_patch.stop)

    def session_for(self, status, body, *, metadata=None, signin=None):
        if metadata is None:
            metadata = {
                "status": "ok",
                "data": {
                    "organization": "test-organization",
                    "name": "test-application",
                    "enablePassword": True,
                    "redirectUris": [login.NATIVE_REDIRECT],
                },
            }
        if signin is None:
            signin = {"status": "ok", "data": "one-time-test-code"}
        return SimpleNamespace(
            get=Mock(side_effect=[Response(200, metadata), Response(200, {"status": "ok", "data": {"i_e_p_w": False}})]),
            post=Mock(side_effect=[Response(200, signin), Response(status, body)]),
        )

    async def request(self, status, body, *, password="test-secret-marker"):
        self.session = self.session_for(status, body)
        return await login.async_password_login(self.session, "test-client", " user@example.invalid ", password)

    async def test_success_uses_page_signin_then_pkce_without_password_grant_or_redirect(self):
        token = access_token()
        self.assertEqual(await self.request(200, {"access_token": token}, password=" keep spaces "), token)
        self.assertEqual(self.session.get.call_count, 2)
        self.assertEqual(self.session.post.call_count, 2)
        signin_args, signin_kwargs = self.session.post.call_args_list[0]
        self.assertEqual(signin_args, (login.SIGNIN_ENDPOINT,))
        self.assertEqual(
            signin_kwargs["json"],
            {
                "organization": "test-organization",
                "application": "test-application",
                "type": "code",
                "username": "user@example.invalid",
                "password": " keep spaces ",
                "autoSignin": False,
                "remember": False,
            },
        )
        self.assertNotIn("password", signin_kwargs["params"])
        self.assertEqual(signin_kwargs["params"]["scope"], "read")
        args, kwargs = self.session.post.call_args_list[1]
        self.assertEqual(args, (login.TOKEN_ENDPOINT,))
        self.assertFalse(kwargs["allow_redirects"])
        self.assertNotIn("ssl", kwargs)
        self.assertNotIn("cert", kwargs)
        self.assertNotIn("Authorization", kwargs["headers"])
        token_data = kwargs["json"]
        self.assertEqual(token_data["grant_type"], "authorization_code")
        self.assertEqual(token_data["code"], "one-time-test-code")
        self.assertEqual(token_data["redirect_uri"], login.NATIVE_REDIRECT)
        self.assertNotIn("username", token_data)
        self.assertNotIn("password", token_data)
        verifier = token_data["code_verifier"]
        self.assertGreaterEqual(len(verifier), 43)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        self.assertEqual(signin_kwargs["params"]["code_challenge"], challenge)
        self.assertEqual(signin_kwargs["params"]["code_challenge_method"], "S256")
        self.assertEqual(self.session.get.call_args_list[0].kwargs["params"], signin_kwargs["params"])

    async def test_failures_never_expose_response_text_or_credentials(self):
        cases = [
            (400, "invalid_grant", "password_code_rejected"),
            (401, "invalid_client", "password_login_unsupported"),
            (400, "unsupported_grant_type", "password_login_unsupported"),
            (429, "invalid_grant", "rate_limited"),
            (503, "server_error", "cannot_connect"),
        ]
        for status, error, expected in cases:
            with self.subTest(status=status, error=error):
                with self.assertRaises(login.PasswordLoginError) as caught:
                    await self.request(status, {"error": error, "error_description": "test-secret-marker private@example.invalid"})
                self.assertEqual(caught.exception.reason, expected)
                self.assertNotIn("test-secret-marker", str(caught.exception))
                self.assertNotIn("private@", repr(caught.exception))
                self.assertEqual(self.session.post.call_count, 2)

    async def test_captcha_and_mfa_require_browser_without_attempting_bypass(self):
        for description in ("CAPTCHA required", "MFA enabled", "2FA is required"):
            with self.subTest(description=description):
                with self.assertRaises(login.PasswordLoginError) as caught:
                    await self.request(400, {"error": "invalid_grant", "error_description": description})
                self.assertEqual(caught.exception.reason, "password_browser_required")
                self.assertEqual(self.session.post.call_count, 2)

    async def test_rejects_bad_response_wrong_client_and_wrong_token_kind(self):
        for body in (
            b"not json",
            [],
            {},
            {"access_token": "wrong"},
            {"access_token": access_token(aud="other-client")},
            {"access_token": access_token(tokenType="refresh-token")},
            {"access_token": access_token(iss="https://other.invalid")},
            b"x" * (login.MAX_RESPONSE_BYTES + 1),
        ):
            with self.subTest(kind=type(body).__name__), self.assertRaises(login.PasswordLoginError):
                await self.request(200, body)

    async def test_empty_password_is_not_sent(self):
        session = SimpleNamespace(post=Mock())
        with self.assertRaises(login.PasswordLoginError):
            await login.async_password_login(session, "test-client", "user@example.invalid", "")
        session.post.assert_not_called()

    async def test_transport_exception_is_not_returned_to_ui(self):
        session = SimpleNamespace(get=Mock(side_effect=OSError("test-secret-marker")), post=Mock())
        with self.assertRaises(login.PasswordLoginError) as caught:
            await login.async_password_login(session, "test-client", "user@example.invalid", "password")
        self.assertEqual(str(caught.exception), "cannot_connect")
        self.logger.warning.assert_any_call(
            "Anycubic password login: http_status=%s oauth_error=%s result=%s",
            "none",
            "none",
            "transport_error",
        )

    async def test_denial_logs_exact_status_and_known_code_without_response_or_credentials(self):
        with self.assertRaises(login.PasswordLoginError):
            await self.request(
                400,
                {
                    "error": "invalid_grant",
                    "error_description": "test-secret-marker private@example.invalid",
                    "access_token": "private-token-value",
                },
            )
        self.logger.warning.assert_any_call(
            "Anycubic password login: http_status=%s oauth_error=%s result=%s",
            400,
            "invalid_grant",
            "password_code_rejected",
        )
        rendered = repr(self.logger.mock_calls)
        for secret in ("test-secret-marker", "private@", "private-token-value", "one-time-test-code"):
            self.assertNotIn(secret, rendered)

    async def test_success_logs_status_without_token(self):
        await self.request(200, {"access_token": access_token()})
        self.logger.info.assert_any_call(
            "Anycubic password login: http_status=%s oauth_error=%s result=%s",
            200,
            "none",
            "success",
        )
        self.logger.warning.assert_not_called()

    async def test_unknown_and_malformed_error_fields_never_reach_log(self):
        for value in (
            "private@example.invalid",
            "invalid_grant\nprivate-token",
            "x" * 4000,
            {"access_token": "secret"},
            ["password-secret"],
            12345,
        ):
            with self.subTest(kind=type(value).__name__):
                self.logger.reset_mock()
                with self.assertRaises(login.PasswordLoginError):
                    await self.request(400, {"error": value, "error_description": "private-token"})
                self.logger.warning.assert_any_call(
                    "Anycubic password login: http_status=%s oauth_error=%s result=%s",
                    400,
                    "other",
                    "cannot_connect",
                )

    async def test_metadata_cooldown_does_not_send_password(self):
        session = self.session_for(200, {}, metadata={"msg": "Requests are too frequent"})
        with self.assertRaisesRegex(login.PasswordLoginError, "rate_limited") as caught:
            await login.async_password_login(session, "test-client", "test@example.invalid", "synthetic")
        self.assertGreater(caught.exception.retry_at, 0)
        session.get.assert_called_once()
        session.post.assert_not_called()

    async def test_non_json_and_rate_limit_responses_still_log_status(self):
        for status, expected in ((502, "cannot_connect"), (429, "rate_limited")):
            self.logger.reset_mock()
            with self.assertRaises(login.PasswordLoginError):
                await self.request(status, b"private-token in HTML error")
            self.logger.warning.assert_called_once_with(
                "Anycubic password login: http_status=%s oauth_error=%s result=%s",
                status,
                "none",
                expected,
            )

    def test_log_formatter_cannot_be_used_to_emit_arbitrary_values(self):
        login._log_login_result(True, "private-token", "user@example.invalid")
        self.logger.warning.assert_called_once_with(
            "Anycubic password login: http_status=%s oauth_error=%s result=%s",
            "none",
            "other",
            "other",
        )

    async def test_page_rejection_stops_before_token_exchange(self):
        for reply, expected in (
            ({"status": "error", "msg": "Invalid username or password"}, "invalid_auth"),
            ({"status": "ok", "data": "NextMfa"}, "password_browser_required"),
            ({"status": "ok", "data": "RequiredMfa"}, "password_browser_required"),
            ({"status": "error", "data": {"showCaptcha": 1}}, "password_browser_required"),
            ({"status": "error", "msg": "Requests are too frequent"}, "rate_limited"),
            ({"status": "ok", "data": "SelectPlan"}, "password_browser_required"),
            ({"status": "ok", "data": "BuyPlanResult"}, "password_browser_required"),
            ({"status": "ok", "data": ""}, "cannot_connect"),
            ({"status": "ok", "data": {"code": "not-supported"}}, "cannot_connect"),
        ):
            with self.subTest(reply=reply):
                session = self.session_for(200, {}, signin=reply)
                with self.assertRaises(login.PasswordLoginError) as caught:
                    await login.async_password_login(session, "test-client", "user@example.invalid", "password")
                self.assertEqual(caught.exception.reason, expected)
                session.post.assert_called_once()

    async def test_metadata_must_allow_same_native_redirect_and_password(self):
        for values in ({"enablePassword": False}, {"redirectUris": ["https://other.invalid"]}, {"organization": None}, {"name": ""}):
            with self.subTest(values=values):
                app = {
                    "organization": "test-org",
                    "name": "test-app",
                    "enablePassword": True,
                    "redirectUris": [login.NATIVE_REDIRECT],
                    **values,
                }
                session = self.session_for(200, {}, metadata={"status": "ok", "data": app})
                with self.assertRaises(login.PasswordLoginError) as caught:
                    await login.async_password_login(session, "test-client", "user@example.invalid", "password")
                self.assertEqual(caught.exception.reason, "password_login_unsupported")
                session.post.assert_not_called()

    async def test_each_attempt_uses_fresh_pkce_state_and_nonce(self):
        await self.request(200, {"access_token": access_token()})
        first = self.session.get.call_args_list[0].kwargs["params"]
        await self.request(200, {"access_token": access_token()})
        second = self.session.get.call_args_list[0].kwargs["params"]
        for key in ("code_challenge", "state", "nonce"):
            self.assertNotEqual(first[key], second[key])

    def test_phase_logger_and_server_reason_never_copy_free_text(self):
        body = {"msg": "private@example.invalid private-token", "error": "private-error"}
        login._log_phase("private-phase", True, body, "private-reason")
        self.logger.warning.assert_called_once_with(
            "Anycubic sign-in phase: phase=%s http_status=%s oauth_error=%s server_reason=%s",
            "other",
            "none",
            "other",
            "other",
        )
        self.assertEqual(login._server_reason({"error_description": "the user does not exist"}), "user_not_found")

    async def test_account_verification_is_not_skipped(self):
        for flags in (
            {},
            {"i_e_p_w": True},
            {"i_e_p_w": False, "i_de": True},
            {"i_e_p_w": False, "i_s_o": True},
            {"i_e_p_w": False, "i_a_o": True},
            {"i_e_p_w": False, "i_de": "false"},
        ):
            with self.subTest(flags=flags):
                session = self.session_for(200, {})
                metadata_response = session.get.side_effect
                # Retain the normal metadata, then return an account requiring
                # the native verification UI. Never send its password.
                metadata = next(metadata_response)
                session.get.side_effect = [metadata, Response(200, {"status": "ok", "data": flags})]
                with self.assertRaises(login.PasswordLoginError) as caught:
                    await login.async_password_login(session, "test-client", "user@example.invalid", "password")
                self.assertEqual(caught.exception.reason, "password_browser_required")
                session.post.assert_not_called()

    async def test_application_prompts_are_not_skipped(self):
        for field, item in (("signupItems", {"name": "Country/Region", "prompted": True}), ("providers", {"rule": "Prompted"})):
            session = self.session_for(
                200,
                {},
                metadata={
                    "status": "ok",
                    "data": {
                        "organization": "test-org",
                        "name": "test-app",
                        "enablePassword": True,
                        "redirectUris": [login.NATIVE_REDIRECT],
                        field: [item],
                    },
                },
            )
            with self.assertRaises(login.PasswordLoginError) as caught:
                await login.async_password_login(session, "test-client", "user@example.invalid", "password")
            self.assertEqual(caught.exception.reason, "password_browser_required")
            session.post.assert_not_called()

    async def test_live_mixed_boolean_integer_flags_reach_signin_and_code_exchange(self):
        # Sanitized field shape observed from the actual Anycubic endpoint.
        flags = {"i_de": False, "i_s_o": 0, "o_i_s_p": 0, "i_a_o": 0, "a_o_r_n": 0, "i_e_e": False, "i_e_p_w": False}
        token = access_token()
        session = self.session_for(200, {"access_token": token})
        metadata = next(session.get.side_effect)
        session.get.side_effect = [metadata, Response(200, {"status": "ok", "data": flags})]
        self.assertEqual(await login.async_password_login(session, "test-client", "user@example.invalid", "password"), token)
        self.assertEqual(session.post.call_count, 2)
        self.assertEqual(session.post.call_args_list[0].args, (login.SIGNIN_ENDPOINT,))
        self.assertEqual(session.post.call_args_list[1].kwargs["json"]["grant_type"], "authorization_code")

    def test_numeric_flags_preserve_all_account_verification_branches(self):
        keys = ("i_e_p_w", "i_de", "i_s_o", "i_a_o", "o_i_s_p")
        for values in product((False, True), repeat=len(keys)):
            password_check, deleted, website, application, shared = values
            expected = password_check or deleted or ((website or application) and not shared)
            for encode in (bool, int):
                flags = dict(zip(keys, map(encode, values)))
                with self.subTest(flags=flags):
                    self.assertIs(login._account_check_requires_browser(flags), expected)

    def test_unknown_flag_types_remain_blocked(self):
        for key in ("i_e_p_w", "i_de", "i_s_o", "i_a_o", "o_i_s_p"):
            for value in (None, "0", "false", "true", [], {}, 2, -1, 0.0, 1.0):
                with self.subTest(key=key, value=value):
                    self.assertTrue(login._account_check_requires_browser({"i_e_p_w": False, key: value}))

    async def test_tokens_without_the_observed_slicer_identity_and_scope_are_not_handed_over(self):
        for token in (
            access_token(id=None),
            access_token(id=""),
            access_token(id=False),
            access_token(scope="openid profile email"),
            access_token(scope=["read"]),
            access_token(tokenType=["access-token"]),
        ):
            with self.subTest(token_shape=login._token_profile(token, "test-client", {}, "access")):
                with self.assertRaises(login.PasswordLoginError) as caught:
                    await self.request(200, {"access_token": token})
                self.assertEqual(caught.exception.reason, "password_token_incompatible")

    async def test_safe_profile_contains_only_categories_presence_and_equality(self):
        token = access_token(id="private-identity-marker", email="private-contact@example.invalid")
        reference = access_token(id="private-identity-marker", email="private-contact@example.invalid")
        session = self.session_for(200, {"access_token": token, "id_token": access_token(tokenType="id-token")})
        profiles = []
        result = await login.async_password_login(
            session,
            "test-client",
            "user@example.invalid",
            "test-password-marker",
            reference_token=reference,
            profile_callback=profiles.append,
        )
        self.assertEqual(result, token)
        self.assertEqual(len(profiles), 2)
        self.assertEqual(profiles[0]["granted_scope"], "read")
        self.assertTrue(profiles[0]["same_identity"])
        self.assertTrue(profiles[0]["same_contact"])
        self.assertEqual(profiles[1]["kind"], "id-token")
        rendered = repr(profiles) + repr(self.logger.mock_calls)
        for secret in (token, reference, "private-identity-marker", "private-contact@example.invalid", "test-password-marker"):
            self.assertNotIn(secret, rendered)
        self.assertNotIn(reference, repr(session.post.call_args_list))

    async def test_id_token_is_not_silently_substituted_for_an_incompatible_access_token(self):
        with self.assertRaises(login.PasswordLoginError) as caught:
            await self.request(200, {"access_token": access_token(scope="openid"), "id_token": access_token()})
        self.assertEqual(caught.exception.reason, "password_token_incompatible")

    def test_profile_never_emits_arbitrary_categories(self):
        profile = login._token_profile(
            access_token(tokenType={"private": "value"}, scope=["private-scope"]), "test-client", {}, "private-source"
        )
        self.assertEqual(profile["kind"], "other")
        self.assertEqual(profile["granted_scope"], "other")
        self.assertEqual(profile["source"], "other")
        self.assertNotIn("private", repr(profile))
