"""ACE's signature on its requests: Web Bot Auth (owner, 2026-12-07).

Workday's career sites sit behind Cloudflare, which has answered automated
readers with a bot check since 2026-11-16. ACE stops at the first one and
never tries to look like a browser or to come from another address. The
honest way through is to say who ACE is in a way that cannot be faked:
Cloudflare's verified bots sign every request with a key they publish, and
Cloudflare checks the signature (draft-meunier-web-bot-auth-architecture-02,
on HTTP Message Signatures, RFC 9421). A site may then let verified readers
in; Workday decides that, not ACE.

ACE holds one Ed25519 key, readable only by its own services, outside Git.
Its public half is listed at
``https://<ACE's site>/.well-known/http-message-signatures-directory``
(draft-meunier-http-message-signatures-directory-03), a response ACE signs
too, so no one else can copy the list and register it as theirs. Each
signed request carries three headers:

    Signature-Agent: "https://ace.example"
    Signature-Input: sig1=("@authority" "signature-agent");created=...;
                     keyid="<key thumbprint>";alg="ed25519";expires=...;
                     nonce="...";tag="web-bot-auth"
    Signature: sig1=:<base64 signature>:

The signature covers the host the request goes to and the Signature-Agent
header, lives a minute, and carries a random nonce. With no key configured
nothing is signed and the list answers "not found".
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import time

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

# Where the key list lives on the signing agent's own site.
DIRECTORY_PATH = "/.well-known/http-message-signatures-directory"

DIRECTORY_MEDIA_TYPE = "application/http-message-signatures-directory+json"

REQUEST_TAG = "web-bot-auth"

DIRECTORY_TAG = "http-message-signatures-directory"

# A signature older than this is no longer accepted: Cloudflare recommends a
# short life against replay, "a minute is often sufficient".
SIGNATURE_SECONDS = 60


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def public_jwk(public_key: Ed25519PublicKey) -> dict[str, str]:
    """The public key as a JSON Web Key: only kty, crv and x, never d."""

    raw = public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return {"kty": "OKP", "crv": "Ed25519", "x": _b64url(raw)}


def thumbprint(jwk: dict[str, str]) -> str:
    """The key's JWK thumbprint (RFC 7638 and RFC 8037), its ``keyid``."""

    members = {name: jwk[name] for name in ("crv", "kty", "x")}
    canonical = json.dumps(members, separators=(",", ":"), sort_keys=True)
    return _b64url(hashlib.sha256(canonical.encode("utf-8")).digest())


def _string(value: str) -> str:
    """A structured-field string (RFC 8941): quoted, with \\ and " escaped."""

    if any(ord(c) < 0x20 or ord(c) > 0x7E for c in value):
        raise ValueError("A signed value must be printable ASCII.")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def authority(url: httpx.URL) -> str:
    """The request's ``@authority`` (RFC 9421, 2.2.3): the host in lower case,
    with the port only when it is not the scheme's default."""

    host = (url.host or "").lower()
    default = {"https": 443, "http": 80}.get(url.scheme)
    port = url.port
    return host if port is None or port == default else f"{host}:{port}"


@dataclass(frozen=True, slots=True)
class Signer:
    """One Ed25519 key and the site that lists it."""

    key: Ed25519PrivateKey
    agent: str

    @property
    def jwk(self) -> dict[str, str]:
        return public_jwk(self.key.public_key())

    @property
    def keyid(self) -> str:
        return thumbprint(self.jwk)

    def _params(self, components: str, *, tag: str, created: int, nonce: str, expires: int | None) -> str:
        return (
            f"({components})"
            f";created={created}"
            f";keyid={_string(self.keyid)}"
            f';alg="ed25519"'
            f";expires={created + SIGNATURE_SECONDS if expires is None else int(expires)}"
            f";nonce={_string(nonce)}"
            f";tag={_string(tag)}"
        )

    def _sign(self, base: str) -> str:
        return base64.b64encode(self.key.sign(base.encode("ascii"))).decode("ascii")

    def request_headers(
        self,
        target: str,
        *,
        created: int | None = None,
        nonce: str | None = None,
        expires: int | None = None,
    ) -> dict[str, str]:
        """The three headers that sign a request to ``target`` (its authority)."""

        created = int(time.time()) if created is None else int(created)
        nonce = nonce if nonce is not None else base64.b64encode(os.urandom(64)).decode("ascii")
        agent = _string(self.agent)
        params = self._params('"@authority" "signature-agent"', tag=REQUEST_TAG, created=created, nonce=nonce, expires=expires)
        base = f'"@authority": {target}\n"signature-agent": {agent}\n"@signature-params": {params}'
        return {
            "Signature-Agent": agent,
            "Signature-Input": f"sig1={params}",
            "Signature": f"sig1=:{self._sign(base)}:",
        }

    def directory(
        self,
        target: str,
        *,
        created: int | None = None,
        nonce: str | None = None,
        expires: int | None = None,
    ) -> tuple[bytes, dict[str, str]]:
        """The key list and the headers that sign it, for a request to ``target``."""

        created = int(time.time()) if created is None else int(created)
        nonce = nonce if nonce is not None else base64.b64encode(os.urandom(64)).decode("ascii")
        params = self._params('"@authority";req', tag=DIRECTORY_TAG, created=created, nonce=nonce, expires=expires)
        base = f'"@authority";req: {target}\n"@signature-params": {params}'
        body = json.dumps({"keys": [self.jwk]}, separators=(",", ":")).encode("utf-8")
        return body, {
            "Content-Type": DIRECTORY_MEDIA_TYPE,
            "Signature-Input": f"sig1={params}",
            "Signature": f"sig1=:{self._sign(base)}:",
            "Cache-Control": "no-store",
        }


def load_signer(key_file: str | None, agent: str | None) -> Signer | None:
    """ACE's signer, or None when no key or no agent is configured."""

    if not key_file or not agent:
        return None
    if not agent.startswith("https://") or agent.rstrip("/") != agent or "/" in agent[len("https://"):]:
        raise ValueError("WEB_BOT_AUTH_AGENT must be the site's origin, such as https://ace.example.")
    key = serialization.load_pem_private_key(Path(key_file).read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("WEB_BOT_AUTH_KEY_FILE must hold an Ed25519 private key.")
    return Signer(key=key, agent=agent)


@lru_cache(maxsize=1)
def configured_signer() -> Signer | None:
    """The signer the settings name, loaded once per process."""

    from backend.app.config import get_settings

    try:
        settings = get_settings()
    except Exception:  # noqa: BLE001 - no settings at all (a bare test): nothing to sign with
        return None
    # A key that is named but cannot be read raises: ACE never reads unsigned
    # by accident once the owner has set a key up.
    return load_signer(settings.web_bot_auth_key_file, settings.web_bot_auth_agent)


def sign_requests(signer: Signer | None) -> Callable[[httpx.Request], None]:
    """An httpx request hook that signs each request, or does nothing."""

    def sign(request: httpx.Request) -> None:
        if signer is None:
            return
        for name, value in signer.request_headers(authority(request.url)).items():
            request.headers[name] = value

    return sign


__all__ = [
    "DIRECTORY_MEDIA_TYPE",
    "DIRECTORY_PATH",
    "Signer",
    "authority",
    "configured_signer",
    "load_signer",
    "public_jwk",
    "sign_requests",
    "thumbprint",
]
