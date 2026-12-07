"""ACE's Web Bot Auth signature (adapters/web_bot_auth.py), owner 2026-12-07.

The known answers come from draft-meunier-web-bot-auth-architecture-02,
Appendix A.2, which signs with the public Ed25519 test key of RFC 9421
(Appendix B.1.4). Ed25519 signatures are deterministic, so ACE's signature
base must match the draft's byte for byte. Every other key here is made up
for the test.
"""

from __future__ import annotations

import base64
import json
import re

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from backend.app.adapters import web_bot_auth
from backend.app.adapters.web_bot_auth import (
    DIRECTORY_MEDIA_TYPE,
    Signer,
    authority,
    load_signer,
    public_jwk,
    sign_requests,
    thumbprint,
)
from backend.app.adapters.workday import workday_client

# RFC 9421, Appendix B.1.4: "test-key-ed25519", a published test key.
TEST_KEY_D = "n4Ni-HpISpVObnQMW0wOhCKROaIKqKtW_2ZYb2p9KcU"
TEST_KEY_X = "JrQLj5P_89iXES9-vFgrIy29clF9CC_oPPsw3c5D0bs"
TEST_KEYID = "poqkLGiymh_W0uP6PZFw-dvez3QJT5SolqXBCW38r0U"


def _unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def draft_signer() -> Signer:
    return Signer(key=Ed25519PrivateKey.from_private_bytes(_unb64url(TEST_KEY_D)), agent="https://signature-agent.test")


def _verify(public: Ed25519PublicKey, base: str, signature_header: str) -> None:
    found = re.fullmatch(r"sig1=:([A-Za-z0-9+/=]+):", signature_header)
    assert found, signature_header
    public.verify(base64.b64decode(found.group(1)), base.encode("ascii"))


def test_the_test_keys_thumbprint_is_the_drafts() -> None:
    signer = draft_signer()
    assert signer.jwk == {"kty": "OKP", "crv": "Ed25519", "x": TEST_KEY_X}
    assert thumbprint(signer.jwk) == TEST_KEYID == signer.keyid


def test_a_signed_request_matches_the_drafts_worked_example() -> None:
    # draft-meunier-web-bot-auth-architecture-02, A.2.2: Signature-Agent present.
    headers = draft_signer().request_headers(
        "example.com",
        created=1735689600,
        expires=1735693200,
        nonce="e8N7S2MFd/qrd6T2R3tdfAuuANngKI7LFtKYI/vowzk4lAZYadIX6wW25MwG7DCT9RUKAJ0qVkU0mEeLElW1qg==",
    )

    assert headers["Signature-Agent"] == '"https://signature-agent.test"'
    assert headers["Signature-Input"] == (
        'sig1=("@authority" "signature-agent");created=1735689600'
        ';keyid="poqkLGiymh_W0uP6PZFw-dvez3QJT5SolqXBCW38r0U";alg="ed25519";expires=1735693200'
        ';nonce="e8N7S2MFd/qrd6T2R3tdfAuuANngKI7LFtKYI/vowzk4lAZYadIX6wW25MwG7DCT9RUKAJ0qVkU0mEeLElW1qg=="'
        ';tag="web-bot-auth"'
    )
    assert headers["Signature"] == (
        "sig1=:jdq0SqOwHdyHr9+r5jw3iYZH6aNGKijYp/EstF4RQTQdi5N5YYKrD+mCT1HA1nZDsi6nJKuHxUi/5Syp3rLWBA==:"
    )


def test_a_signature_lives_a_minute_and_carries_a_fresh_nonce() -> None:
    signer = draft_signer()
    first = signer.request_headers("fabrikam.wd5.myworkdayjobs.example", created=1_800_000_000)
    second = signer.request_headers("fabrikam.wd5.myworkdayjobs.example", created=1_800_000_000)

    assert ";created=1800000000;" in first["Signature-Input"]
    assert ";expires=1800000060;" in first["Signature-Input"]
    assert first["Signature-Input"] != second["Signature-Input"]

    params = first["Signature-Input"].removeprefix("sig1=")
    base = (
        '"@authority": fabrikam.wd5.myworkdayjobs.example\n'
        '"signature-agent": "https://signature-agent.test"\n'
        f'"@signature-params": {params}'
    )
    _verify(signer.key.public_key(), base, first["Signature"])


def test_the_key_list_is_signed_for_the_host_it_is_served_on() -> None:
    signer = draft_signer()
    body, headers = signer.directory("ace.example", created=1_800_000_000)

    assert json.loads(body) == {"keys": [{"kty": "OKP", "crv": "Ed25519", "x": TEST_KEY_X}]}
    assert headers["Content-Type"] == DIRECTORY_MEDIA_TYPE
    assert headers["Signature-Input"].startswith('sig1=("@authority";req);created=1800000000;')
    assert f';keyid="{TEST_KEYID}";' in headers["Signature-Input"]
    assert headers["Signature-Input"].endswith(';tag="http-message-signatures-directory"')

    params = headers["Signature-Input"].removeprefix("sig1=")
    _verify(signer.key.public_key(), f'"@authority";req: ace.example\n"@signature-params": {params}', headers["Signature"])
    assert b'"d"' not in body


def test_authority_is_the_host_with_a_port_only_when_it_is_not_the_default() -> None:
    assert authority(httpx.URL("https://Fabrikam.WD5.myworkdayjobs.example/External/job/1")) == (
        "fabrikam.wd5.myworkdayjobs.example"
    )
    assert authority(httpx.URL("https://fabrikam.example:443/a")) == "fabrikam.example"
    assert authority(httpx.URL("https://fabrikam.example:8443/a")) == "fabrikam.example:8443"


def test_the_request_hook_signs_each_request_and_does_nothing_without_a_key() -> None:
    request = httpx.Request("GET", "https://contoso.wd1.myworkdayjobs.example/wday/cxs/contoso/Careers/jobs")
    sign_requests(draft_signer())(request)
    assert request.headers["Signature-Agent"] == '"https://signature-agent.test"'
    assert request.headers["Signature-Input"].startswith('sig1=("@authority" "signature-agent")')
    assert request.headers["Signature"].startswith("sig1=:")

    bare = httpx.Request("GET", "https://contoso.wd1.myworkdayjobs.example/wday/cxs/contoso/Careers/jobs")
    sign_requests(None)(bare)
    assert "Signature" not in bare.headers and "Signature-Agent" not in bare.headers


def test_every_workday_request_carries_the_signature_once_a_key_is_set_up() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"jobPostings": [], "total": 0})

    with workday_client(transport=httpx.MockTransport(answer), signer=draft_signer()) as http:
        http.get("https://contoso.wd1.myworkdayjobs.example/wday/cxs/contoso/Careers/jobs")
    with workday_client(transport=httpx.MockTransport(answer), signer=None) as http:
        http.get("https://contoso.wd1.myworkdayjobs.example/wday/cxs/contoso/Careers/jobs")

    signed, unsigned = seen
    assert signed.headers["User-Agent"].startswith("ACE/0.1 ")
    assert signed.headers["Signature-Agent"] == '"https://signature-agent.test"'
    params = signed.headers["Signature-Input"].removeprefix("sig1=")
    base = (
        '"@authority": contoso.wd1.myworkdayjobs.example\n'
        '"signature-agent": "https://signature-agent.test"\n'
        f'"@signature-params": {params}'
    )
    _verify(draft_signer().key.public_key(), base, signed.headers["Signature"])
    assert "Signature" not in unsigned.headers


def test_a_key_is_loaded_from_its_file_and_a_bad_setting_is_refused(tmp_path) -> None:
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    path = tmp_path / "fictional-key.pem"
    path.write_bytes(pem)

    signer = load_signer(str(path), "https://ace.example")
    assert signer is not None and signer.agent == "https://ace.example"
    assert signer.jwk == public_jwk(key.public_key())

    assert load_signer(None, "https://ace.example") is None
    assert load_signer(str(path), None) is None
    for agent in ("http://ace.example", "https://ace.example/", "https://ace.example/bot"):
        with pytest.raises(ValueError):
            load_signer(str(path), agent)


def test_the_key_list_route_is_public_and_answers_404_without_a_key(monkeypatch) -> None:
    from backend.app.api.routers import bot
    from backend.app.auth.guard import PUBLIC

    assert bot.KEY_DIRECTORY_ROUTE in PUBLIC

    monkeypatch.setattr(bot, "configured_signer", lambda: None)
    assert bot.key_directory().status_code == 404

    signer = Signer(key=draft_signer().key, agent="https://ace.example")
    monkeypatch.setattr(bot, "configured_signer", lambda: signer)
    response = bot.key_directory()
    assert response.status_code == 200
    assert response.headers["content-type"] == DIRECTORY_MEDIA_TYPE
    params = response.headers["signature-input"].removeprefix("sig1=")
    _verify(signer.key.public_key(), f'"@authority";req: ace.example\n"@signature-params": {params}',
            response.headers["signature"])


def test_no_settings_means_nothing_is_signed(monkeypatch) -> None:
    import backend.app.config as config

    def broken():
        raise RuntimeError("no settings in this test")

    web_bot_auth.configured_signer.cache_clear()
    monkeypatch.setattr(config, "get_settings", broken)
    try:
        assert web_bot_auth.configured_signer() is None
    finally:
        web_bot_auth.configured_signer.cache_clear()
