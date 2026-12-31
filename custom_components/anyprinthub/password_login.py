"""OAuth authorization code login with PKCE and an operator-supplied client ID."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
from typing import TYPE_CHECKING

from aiohttp import ClientError, ClientTimeout

from .cloud import retry_deadline

if TYPE_CHECKING:
    from collections.abc import Callable

    from aiohttp import ClientSession

TOKEN_ENDPOINT = "https://uc.makeronline.com/api/login/oauth/access_token"
APP_ENDPOINT = "https://uc.makeronline.com/api/get-app-login"
SIGNIN_ENDPOINT = "https://uc.makeronline.com/api/login"
ACCOUNT_CHECK_ENDPOINT = "https://uc.makeronline.com/api/check-user-email-and-phone"
NATIVE_REDIRECT = "acnext://login"
SLICER_SCOPE = "read"
MAX_RESPONSE_BYTES = 65536
LOGGER = logging.getLogger(__name__)
OAUTH_ERROR_CODES = frozenset(
    {
        "invalid_request",
        "invalid_client",
        "invalid_grant",
        "unauthorized_client",
        "unsupported_grant_type",
        "invalid_scope",
        "access_denied",
        "server_error",
        "temporarily_unavailable",
        "interaction_required",
        "login_required",
        "consent_required",
    }
)
LOGIN_RESULTS = frozenset(
    {
        "success",
        "invalid_input",
        "invalid_auth",
        "cannot_connect",
        "rate_limited",
        "password_login_unsupported",
        "password_browser_required",
        "transport_error",
        "password_code_rejected",
        "password_token_incompatible",
    }
)
SERVER_REASONS = frozenset(
    {
        "none",
        "other",
        "user_not_found",
        "credentials_rejected",
        "interactive_required",
        "client_rejected",
        "rate_limited",
        "metadata_rejected",
        "invalid_response",
    }
)
INTERACTIVE_RESULTS = frozenset({"NextMfa", "RequiredMfa", "SelectPlan", "BuyPlanResult"})


def _oauth_error_code(body: dict) -> str:
    value = body.get("error")
    if value is None or value == "":
        return "none"
    return value if isinstance(value, str) and value in OAUTH_ERROR_CODES else "other"


def _log_login_result(status: object, oauth_error: str, result: str) -> None:
    """Only bounded HTTP status and fixed vocabulary enter the HA log."""
    safe_status = status if type(status) is int and 100 <= status <= 599 else "none"
    safe_error = (
        oauth_error
        if isinstance(oauth_error, str) and oauth_error in OAUTH_ERROR_CODES
        else ("none" if oauth_error == "none" else "other")
    )
    safe_result = result if isinstance(result, str) and result in LOGIN_RESULTS else "other"
    log = LOGGER.info if safe_result == "success" else LOGGER.warning
    log("Anycubic password login: http_status=%s oauth_error=%s result=%s", safe_status, safe_error, safe_result)


def _server_reason(body: dict) -> str:
    """Classify response text in memory, never copy server text into a log."""
    text = " ".join(str(body.get(key, "")) for key in ("msg", "error_description")).lower()
    data = body.get("data")
    if (
        (isinstance(data, str) and data in INTERACTIVE_RESULTS)
        or (isinstance(data, dict) and data.get("showCaptcha"))
        or any(word in text for word in ("captcha", "mfa", "2fa", "two-factor", "verification required"))
    ):
        return "interactive_required"
    if "user does not exist" in text:
        return "user_not_found"
    if "invalid username or password" in text or "invalid password" in text:
        return "credentials_rejected"
    if "too frequent" in text or "too many" in text:
        return "rate_limited"
    if any(word in text for word in ("not supported in this application", "redirect uri", "invalid client")):
        return "client_rejected"
    return "none" if (body.get("status") == "ok" or isinstance(body.get("access_token"), str)) and not body.get("error") else "other"


def _log_phase(phase: str, status: object, body: dict, reason: str | None = None) -> None:
    """Only fixed phase/reason/error values and a bounded status leave this module."""
    safe_phase = phase if phase in {"metadata", "account_check", "signin", "token"} else "other"
    safe_status = status if type(status) is int and 100 <= status <= 599 else "none"
    reason = _server_reason(body) if reason is None else reason
    reason = reason if isinstance(reason, str) and reason in SERVER_REASONS else "other"
    log = LOGGER.info if safe_status == 200 and reason == "none" else LOGGER.warning
    log(
        "Anycubic sign-in phase: phase=%s http_status=%s oauth_error=%s server_reason=%s",
        safe_phase,
        safe_status,
        _oauth_error_code(body),
        reason,
    )


async def _read_json(response) -> dict:
    headers = getattr(response, "headers", {})
    if deadline := retry_deadline(response.status, headers):
        raise PasswordLoginError("rate_limited", deadline)
    raw = bytearray()
    async for chunk in response.content.iter_chunked(4096):
        raw.extend(chunk)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise PasswordLoginError("cannot_connect")
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError, TypeError, RecursionError):
        raise PasswordLoginError("rate_limited" if response.status == 429 else "cannot_connect") from None
    if not isinstance(body, dict):
        raise PasswordLoginError("rate_limited" if response.status == 429 else "cannot_connect")
    if deadline := retry_deadline(response.status, headers, body):
        raise PasswordLoginError("rate_limited", deadline)
    return body


class PasswordLoginError(Exception):
    """Only a fixed translation key may escape the credential request."""

    def __init__(self, reason: str, retry_at: float = 0) -> None:
        self.reason = reason
        self.retry_at = retry_at
        super().__init__(reason)


def _account_check_requires_browser(flags: dict) -> bool:
    """Honor the account-verification branches of Anycubic's delivered login page."""
    # Opaque field names are deliberately kept as delivered by Anycubic. Do not
    # infer their meaning, or silently proceed after missing/unexpected values.
    # In the delivered switch: false jumps to case 4; true opens
    # AccountVerification and returns before /api/login.
    keys = ("i_e_p_w", "i_de", "i_s_o", "i_a_o", "o_i_s_p")
    values = {}
    for key in keys:
        value = flags.get(key, None if key == "i_e_p_w" else False)
        # The live endpoint mixes JSON booleans and integer 0/1. Preserve
        # their meaning, but do not apply Python truthiness to strings,
        # arbitrary numbers, missing required values or structured values.
        if type(value) not in (bool, int) or value not in (0, 1):
            return True
        values[key] = bool(value)
    if values["i_e_p_w"]:
        return True
    deleted = values["i_de"]
    website = values["i_s_o"]
    application = values["i_a_o"]
    shared = values["o_i_s_p"]
    return bool(
        deleted
        or not ((not website and not application or shared) and (not application or website or shared))
        or website
        and not shared
    )


def _failure_reason(status: int, body: dict) -> str:
    error = _oauth_error_code(body)
    # Classify transient response text in memory; never retain or log it.
    description = str(body.get("error_description", "")).lower()
    if status == 429:
        return "rate_limited"
    if any(word in description for word in ("captcha", "mfa", "2fa", "two-factor")):
        return "password_browser_required"
    if error in {"invalid_client", "unauthorized_client", "unsupported_grant_type"}:
        return "password_login_unsupported"
    if error == "invalid_grant":
        return "password_code_rejected"
    return "cannot_connect"


def _token_claims(value: object) -> dict:
    """Decode bounded metadata only; this does not authenticate a JWT."""
    if not isinstance(value, str) or not 20 <= len(value) <= 20000:
        return {}
    try:
        parts = value.split(".")
        if len(parts) != 3:
            return {}
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        return claims if isinstance(claims, dict) else {}
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return {}


def _token_profile(value: object, client_id: str, reference: dict, source: str) -> dict:
    """Only fixed categories, presence flags and equality flags may leave here."""
    claims = _token_claims(value)
    audience = claims.get("aud")
    audience = [audience] if isinstance(audience, str) else audience
    kind = claims.get("tokenType")
    scope = claims.get("scope")
    identity = claims.get("id")
    contact = claims.get("email")
    previous_contact = reference.get("email")
    return {
        "event": "password_profile",
        "source": source if source in {"access", "identity"} else "other",
        "kind": kind if isinstance(kind, str) and kind in {"access-token", "id-token", "refresh-token"} else "other",
        "granted_scope": scope if isinstance(scope, str) and scope in {"read", "openid", "openid profile email"} else "other",
        "fields": [key for key in ("id", "sub", "email", "scope", "aud", "iss", "tokenType") if key in claims],
        "complete_identity": type(identity) in (str, int) and bool(identity),
        "issuer_matches": claims.get("iss") == "https://uc.makeronline.com",
        "audience_matches": isinstance(audience, list) and client_id in audience,
        "has_reference": bool(reference),
        "same_identity": bool(reference) and identity is not None and str(identity) == str(reference.get("id")),
        "same_contact": (
            isinstance(contact, str) and isinstance(previous_contact, str) and contact.casefold() == previous_contact.casefold()
        ),
    }


async def async_password_login(
    session: ClientSession,
    client_id: str,
    email: str,
    password: str,
    *,
    reference_token: str | None = None,
    profile_callback: Callable[[dict], None] | None = None,
) -> str:
    """Sign in through the public Slicer page API, then redeem its PKCE code.

    No client certificate, browser cookies, automatic retry, redirect, raw
    request/response logging or password storage. Existing tokens are never
    used in requests; optional reference claims are compared only in memory.
    A private callback receives bounded structural metadata, never values.
    """
    if not email.strip() or not password:
        _log_login_result(None, "none", "invalid_input")
        raise PasswordLoginError("invalid_auth")
    status = None
    oauth_error = "none"
    phase = "metadata"
    body = {}
    try:
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
        parameters = {
            "clientId": client_id,
            "responseType": "code",
            "redirectUri": NATIVE_REDIRECT,
            "type": "code",
            "scope": SLICER_SCOPE,
            "state": secrets.token_urlsafe(24),
            "nonce": secrets.token_urlsafe(24),
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
        options = {
            "headers": {"Accept": "application/json", "Accept-Language": "en", "User-Agent": "AnyPrintHub/2"},
            "allow_redirects": False,
            "timeout": ClientTimeout(total=20),
        }
        async with session.get(APP_ENDPOINT, params=parameters, **options) as response:
            status = response.status
            body = await _read_json(response)
        if status == 429:
            raise PasswordLoginError("rate_limited")
        application = body.get("data")
        redirects = application.get("redirectUris") if isinstance(application, dict) else None
        if (
            status != 200
            or body.get("status") != "ok"
            or not isinstance(application, dict)
            or not isinstance(redirects, list)
            or NATIVE_REDIRECT not in redirects
            or application.get("enablePassword") is not True
            or not all(isinstance(application.get(key), str) and application[key] for key in ("organization", "name"))
        ):
            _log_phase(phase, status, body, "metadata_rejected")
            raise PasswordLoginError("password_login_unsupported")
        for field in ("signupItems", "providers"):
            items = application.get(field, [])
            if not isinstance(items, list):
                raise PasswordLoginError("cannot_connect")
            if any(isinstance(item, dict) and (item.get("prompted") or item.get("rule") == "Prompted") for item in items):
                _log_phase(phase, status, body, "interactive_required")
                raise PasswordLoginError("password_browser_required")
        _log_phase(phase, status, body)

        phase = "account_check"
        status = None
        body = {}
        async with session.get(
            ACCOUNT_CHECK_ENDPOINT,
            params={"organization": application["organization"], "username": email.strip()},
            **options,
        ) as response:
            status = response.status
            body = await _read_json(response)
        flags = body.get("data")
        if status != 200 or body.get("status") != "ok" or not isinstance(flags, dict):
            _log_phase(phase, status, body, "invalid_response")
            raise PasswordLoginError("rate_limited" if status == 429 else "cannot_connect")
        if _account_check_requires_browser(flags):
            _log_phase(phase, status, body, "interactive_required")
            raise PasswordLoginError("password_browser_required")
        _log_phase(phase, status, body)

        phase = "signin"
        status = None
        body = {}
        async with session.post(
            SIGNIN_ENDPOINT,
            params=parameters,
            json={
                "organization": application["organization"],
                "application": application["name"],
                "type": "code",
                "username": email.strip(),
                "password": password,
                "autoSignin": False,
                "remember": False,
            },
            **options,
        ) as response:
            status = response.status
            body = await _read_json(response)
        reason = _server_reason(body)
        _log_phase(phase, status, body)
        if status == 429 or reason == "rate_limited":
            raise PasswordLoginError("rate_limited")
        if reason == "interactive_required":
            raise PasswordLoginError("password_browser_required")
        if status != 200 or body.get("status") != "ok":
            raise PasswordLoginError("invalid_auth" if reason == "credentials_rejected" else "cannot_connect")
        code = body.get("data")
        if (
            not isinstance(code, str)
            or not 1 <= len(code) <= 4096
            or code in INTERACTIVE_RESULTS
            or any(character.isspace() for character in code)
        ):
            raise PasswordLoginError("cannot_connect")

        phase = "token"
        status = None
        body = {}
        async with session.post(
            TOKEN_ENDPOINT,
            json={
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": NATIVE_REDIRECT,
            },
            **options,
        ) as response:
            status = response.status
            body = await _read_json(response)
            oauth_error = _oauth_error_code(body)
            _log_phase(phase, status, body)
            if response.status != 200 or body.get("error"):
                raise PasswordLoginError(_failure_reason(response.status, body))
            reference = _token_claims(reference_token)
            profiles = {}
            for field, source in (("access_token", "access"), ("id_token", "identity")):
                if field in body:
                    profile = _token_profile(body[field], client_id, reference, source)
                    profiles[field] = profile
                    if profile_callback is not None:
                        profile_callback(profile)
            token = body.get("access_token")
            profile = profiles.get("access_token", {})
            # This observed Slicer shape is not signature verification. The
            # existing Cloud check remains mandatory before changing an entry.
            if not (
                profile.get("kind") == "access-token"
                and profile.get("granted_scope") == SLICER_SCOPE
                and profile.get("complete_identity")
                and profile.get("issuer_matches")
                and profile.get("audience_matches")
            ):
                raise PasswordLoginError("password_token_incompatible")
            _log_login_result(status, oauth_error, "success")
            return token
    except PasswordLoginError as error:
        _log_login_result(status, oauth_error, error.reason)
        raise
    except (ClientError, TimeoutError, OSError):
        _log_login_result(status, oauth_error, "transport_error")
        raise PasswordLoginError("cannot_connect") from None
