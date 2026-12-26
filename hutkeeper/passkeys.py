"""Passkeys (WebAuthn): making one and checking one, with py_webauthn.

A passkey belongs to the host name it was made at. That is HUTKEEPER_URL when
set, or localhost (through an SSH tunnel); without HUTKEEPER_URL whatever name
the browser used. Browsers want HTTPS for it, except at localhost, and none
works at a bare IP address.

begin_* returns what the browser gets, with the id of its challenge; the
challenge itself stays here, for one use within CHALLENGE_SECONDS. It
remembers what it is for, so an answer cannot be used for something else.
"""

import ipaddress
import json
import secrets
import threading
import time
from urllib.parse import urlparse

from starlette.requests import Request
from webauthn import (
    generate_authentication_options, generate_registration_options, options_to_json,
    verify_authentication_response, verify_registration_response)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement, UserVerificationRequirement)

from . import auth, config

CHALLENGE_SECONDS = 300
MAX_CHALLENGES = 500      # for each purpose: signing in, which anybody may start, never crowds out the rest
_challenges: dict[str, tuple[bytes, str, float]] = {}   # id -> challenge, what for, until
_lock = threading.Lock()


class Refused(Exception):
    """Why a passkey was not accepted, in words for the page."""


def host_of(request: Request) -> str | None:
    """The host name passkeys work with on this request, or None."""
    host = (request.url.hostname or "").lower()
    if host == "localhost":
        return host
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    own = urlparse(config.url()).hostname
    return host if host and (host == own if own else request.url.scheme == "https") else None


def _remember(challenge: bytes, purpose: str) -> str:
    cid, now = secrets.token_urlsafe(16), time.monotonic()
    with _lock:
        for k in [k for k, v in _challenges.items() if v[2] < now]:
            del _challenges[k]
        same = [k for k, v in _challenges.items() if v[1].split("|")[0] == purpose.split("|")[0]]
        for k in same[:max(0, len(same) - MAX_CHALLENGES + 1)]:
            del _challenges[k]
        _challenges[cid] = (challenge, purpose, now + CHALLENGE_SECONDS)
    return cid


def _recall(cid: object, purpose: str) -> bytes:
    with _lock:
        challenge, what, until = _challenges.pop(str(cid), (b"", "", 0.0))
    if what != purpose or until < time.monotonic():
        raise Refused("That took too long - try again.")
    return challenge


def _origin(url: str) -> tuple:
    u = urlparse(url)
    return u.scheme, u.hostname, u.port or {"https": 443, "http": 80}.get(u.scheme)


def _here(request: Request) -> tuple[str, str]:
    """(host, origin). The origin is what the browser says: the gate let only
    our own through (base.same_origin). At the host of HUTKEEPER_URL it has to
    be that address, not another program's port on the same machine."""
    host, origin = host_of(request), request.headers.get("origin", "")
    if host and host == urlparse(config.url()).hostname and _origin(origin) != _origin(config.url()):
        host = None
    if host is None or not (origin.startswith("https://") or host == "localhost"):
        raise Refused("Passkeys do not work at this address.")
    return host, origin


def begin_create(request: Request, account: auth.Account, purpose: str) -> dict:
    host, _ = _here(request)
    options = generate_registration_options(
        rp_id=host, rp_name="Hutkeeper", user_id=bytes.fromhex(account.handle), user_name=account.name,
        user_display_name=account.name,
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(p.id))
                             for p in auth.passkeys(account.name) if p.host == host],
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.REQUIRED))
    return {"id": _remember(options.challenge, purpose), "create": json.loads(options_to_json(options))}


def finish_create(request: Request, data: dict, purpose: str) -> tuple[str, str, bytes]:
    """(id, host, public key) of the new passkey."""
    host, origin = _here(request)
    challenge = _recall(data.get("id"), purpose)
    try:
        made = verify_registration_response(
            credential=data.get("credential") or {}, expected_challenge=challenge, expected_rp_id=host,
            expected_origin=origin, require_user_verification=True)
    except Exception as e:  # noqa: BLE001 - whatever is wrong with it, it is no passkey
        raise Refused("The passkey could not be checked - try again.") from e
    return bytes_to_base64url(made.credential_id), host, made.credential_public_key


def begin_check(request: Request, purpose: str, account: str = "") -> dict:
    """account: only its passkeys will do. Without: the browser offers those
    it has, and the passkey says who it is."""
    host, _ = _here(request)
    options = generate_authentication_options(
        rp_id=host, user_verification=UserVerificationRequirement.REQUIRED,
        allow_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(p.id))
                           for p in auth.passkeys(account) if p.host == host] if account else None)
    return {"id": _remember(options.challenge, purpose), "get": json.loads(options_to_json(options))}


def finish_check(request: Request, data: dict, purpose: str, account: str = "") -> str:
    """The account whose passkey answered."""
    host, origin = _here(request)
    challenge = _recall(data.get("id"), purpose)
    credential = data.get("credential")
    credential = credential if isinstance(credential, dict) else {}
    known = auth.passkey(str(credential.get("id", "")))
    if known is None or known.host != host or (account and known.account != account):
        raise Refused("Hutkeeper does not know this passkey.")
    owner = auth.account(known.account)
    try:
        handle = (credential.get("response") or {}).get("userHandle")
        if handle and base64url_to_bytes(handle).hex() != owner.handle:
            raise ValueError("user handle of another account")
        verify_authentication_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=host, expected_origin=origin,
            credential_public_key=known.public_key, require_user_verification=True,
            credential_current_sign_count=0)  # synced passkeys do not count
    except Exception as e:  # noqa: BLE001
        raise Refused("The passkey could not be checked - try again.") from e
    auth.passkey_used(known.id)
    return known.account
