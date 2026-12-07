"""ACE's public key list for Web Bot Auth (adapters/web_bot_auth.py).

The website answers ``/.well-known/http-message-signatures-directory`` by
asking this route. It is public on purpose: it holds only the public half of
ACE's key, and a reader such as Cloudflare checks ACE's signatures against
it. The list is signed for the host it is served on, the site the key is
registered for. With no key configured it answers 404.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import APIRouter, Response

from backend.app.adapters.web_bot_auth import configured_signer

KEY_DIRECTORY_ROUTE = "/api/bot/key-directory"

router = APIRouter()


@router.get(KEY_DIRECTORY_ROUTE, include_in_schema=False)
def key_directory() -> Response:
    """The signed key list, or 404 when ACE signs nothing."""

    signer = configured_signer()

    if signer is None:
        return Response(status_code=404)

    body, headers = signer.directory(urlsplit(signer.agent).netloc.lower())

    return Response(content=body, headers=headers)
