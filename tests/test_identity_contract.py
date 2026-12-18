"""Contract tests for `IdentityProvider` (ADR 0021), run against every implementation.

Each implementation gets a harness that knows how to present valid credentials for a
principal. The contract tests then hold every provider to the same rules; the tests after
them check what is specific to one provider (the trusted-header threat model, mostly).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from magister.principals import Principal, PrincipalKind
from magister.server.config import PrincipalConfig, ServerConfig, TokenDirectory, hash_token
from magister.server.identity import (
    Credentials,
    IdentityConfigError,
    IdentityProvider,
    TokenDigestIdentity,
    TrustedHeaderIdentity,
    build_identity,
)
from magister.server.identity_config import (
    DEMO_REFUSAL,
    IdentityConfig,
    identity_provider_kind,
)

TOKENS = {  # obviously fake
    "anna": "fake-token-anna-architect-0000000000",
    "vera": "fake-token-vera-validator-0000000000",
    "bot": "fake-token-bot-agent-000000000000000",
}
ENTRIES = (
    PrincipalConfig(id="anna", role="architect", token_sha256=hash_token(TOKENS["anna"])),
    PrincipalConfig(id="vera", role="validator", token_sha256=hash_token(TOKENS["vera"])),
    PrincipalConfig(id="bot", kind="agent", token_sha256=hash_token(TOKENS["bot"])),
)
HEADER = "x-forwarded-email"
DIRECT: dict[str, Any] = {"peer_is_direct": True, "environ": {}}  # magister serve
PROXY = "127.0.0.1"
PEOPLE = ("anna", "vera")


@dataclass
class Harness:
    provider: IdentityProvider
    valid: Callable[[str], Credentials]  # credentials that prove this principal


def _tokens() -> Harness:
    return Harness(TokenDigestIdentity(ENTRIES), lambda who: Credentials(token=TOKENS[who]))


def _trusted_header() -> Harness:
    provider = TrustedHeaderIdentity(
        header=HEADER,
        trusted_proxies=[PROXY],
        principals=[e.principal() for e in ENTRIES],
    )
    return Harness(provider, lambda who: Credentials(headers={HEADER: (who,)}, peer=PROXY))


IMPLEMENTATIONS: dict[str, Callable[[], Harness]] = {
    "tokens": _tokens,
    "trusted_header": _trusted_header,
}


@pytest.fixture(params=sorted(IMPLEMENTATIONS))
def harness(request: pytest.FixtureRequest) -> Harness:
    return IMPLEMENTATIONS[request.param]()


# ------------------------------------------------------------------ the contract

JUNK: list[Credentials] = [
    Credentials(),
    Credentials(token=""),
    Credentials(token="x" * 100_000),
    Credentials(token=chr(0) + chr(0x202E) + chr(0xD800)),  # NUL, bidi override, lone surrogate
    Credentials(token="Bearer " + TOKENS["anna"]),  # the scheme is not part of the token
    Credentials(token=TOKENS["anna"].upper()),
    Credentials(headers={HEADER: ()}, peer=PROXY),
    Credentials(headers={HEADER: ("",)}, peer=PROXY),
    Credentials(headers={HEADER: ("mallory-unlisted",)}, peer=PROXY),
    Credentials(headers={HEADER: ("anna\x00",)}, peer=PROXY),
    Credentials(headers={HEADER: ("a" * 10_000,)}, peer=PROXY),
    Credentials(headers={HEADER: ("anna",)}, peer=None),
    Credentials(headers={HEADER: ("anna",)}, peer="not an address"),
    Credentials(headers={HEADER: ("anna",)}, peer="9" * 1000),
    Credentials(headers={"authorization": ("Bearer x",)}, peer=PROXY),
]


def test_satisfies_the_protocol(harness: Harness) -> None:
    assert isinstance(harness.provider, IdentityProvider)
    assert harness.provider.name
    assert all(isinstance(p, Principal) for p in harness.provider.principals())


def test_valid_credentials_prove_the_principal(harness: Harness) -> None:
    known = {p.id: p for p in harness.provider.principals()}
    for who in PEOPLE:
        found = harness.provider.authenticate(harness.valid(who))
        assert found is not None and found == known[who]
        assert found.kind is PrincipalKind.HUMAN and found.role is not None


def test_answers_are_stable(harness: Harness) -> None:
    first = [harness.provider.authenticate(harness.valid(w)) for w in PEOPLE]
    again = [harness.provider.authenticate(harness.valid(w)) for w in PEOPLE]
    assert first == again


@pytest.mark.parametrize("credentials", JUNK, ids=range(len(JUNK)))
def test_junk_gives_none_and_never_raises(harness: Harness, credentials: Credentials) -> None:
    assert harness.provider.authenticate(credentials) is None


def test_one_principals_credentials_never_prove_another(harness: Harness) -> None:
    for who in PEOPLE:
        found = harness.provider.authenticate(harness.valid(who))
        assert found is not None and found.id == who


def test_every_answer_is_a_known_principal(harness: Harness) -> None:
    known = set(harness.provider.principals())
    for creds in [*JUNK, *(harness.valid(w) for w in PEOPLE)]:
        found = harness.provider.authenticate(creds)
        assert found is None or found in known


def test_never_logs_credentials(harness: Harness, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    for creds in [*JUNK, *(harness.valid(w) for w in PEOPLE)]:
        harness.provider.authenticate(creds)
    for secret in [*TOKENS.values(), "mallory-unlisted"]:
        assert secret not in caplog.text
    for who in PEOPLE:  # header values are personal data: not in logs either
        assert f"'{who}'" not in caplog.text and f" {who}" not in caplog.text


def test_asserts_identity_is_consistent_with_authenticate(harness: Harness) -> None:
    for creds in [*JUNK, *(harness.valid(w) for w in PEOPLE)]:
        found = harness.provider.authenticate(creds)
        claimed = harness.provider.asserts_identity(creds)
        if creds.token is not None:
            assert not claimed  # a token is presented, never asserted by the request itself
        elif found is not None:
            assert claimed  # an identity read from the request is a claim


def test_a_hostile_headers_mapping_is_no_identity(harness: Harness) -> None:
    class Hostile(dict[str, tuple[str, ...]]):
        def get(self, *_: Any, **__: Any) -> Any:
            raise RuntimeError("boom")

    assert harness.provider.authenticate(Credentials(headers=Hostile(), peer=PROXY)) is None


# ------------------------------------------------------------------ tokens (the default)


def test_tokens_matches_the_token_directory_it_replaces() -> None:
    provider = TokenDigestIdentity(ENTRIES)
    directory = TokenDirectory(ENTRIES)
    for token in [*TOKENS.values(), "", "wrong-" * 10, "x" * 600]:
        assert provider.authenticate(Credentials(token=token)) == directory.lookup(token)


def test_tokens_ignore_identity_headers() -> None:
    creds = Credentials(headers={HEADER: ("anna",)}, peer=PROXY)
    assert TokenDigestIdentity(ENTRIES).authenticate(creds) is None


def test_tokens_still_identify_agents() -> None:
    found = TokenDigestIdentity(ENTRIES).authenticate(Credentials(token=TOKENS["bot"]))
    assert found == Principal.agent("bot")


def test_tokens_are_the_default_provider() -> None:
    config = ServerConfig.model_validate(
        {"principals": [e.model_dump() for e in ENTRIES]},
    )
    assert config.identity.provider == "tokens"
    provider = build_identity(config.identity, config.principals, bind_host="0.0.0.0")
    assert isinstance(provider, TokenDigestIdentity)


# ------------------------------------------------------------------ trusted header


def _header_provider(**kw: Any) -> TrustedHeaderIdentity:
    args: dict[str, Any] = {
        "header": HEADER,
        "trusted_proxies": [PROXY],
        "principals": [e.principal() for e in ENTRIES],
        "tokens": TokenDigestIdentity(ENTRIES),
    }
    args.update(kw)
    return TrustedHeaderIdentity(**args)


def test_header_from_an_untrusted_address_is_ignored() -> None:
    provider = _header_provider()
    for peer in ("10.0.0.7", "127.0.0.2", "::1", "192.168.1.1"):
        assert provider.authenticate(Credentials(headers={HEADER: ("anna",)}, peer=peer)) is None


def test_trusted_networks_and_ipv4_mapped_peers() -> None:
    provider = _header_provider(trusted_proxies=["10.1.0.0/16"])
    for peer in ("10.1.2.3", "::ffff:10.1.2.3", "[::ffff:10.1.2.3]"):
        found = provider.authenticate(Credentials(headers={HEADER: ("vera",)}, peer=peer))
        assert found is not None and found.id == "vera"
    assert provider.authenticate(Credentials(headers={HEADER: ("vera",)}, peer="10.2.0.1")) is None


def test_header_sent_twice_is_refused() -> None:
    creds = Credentials(headers={HEADER: ("anna", "vera")}, peer=PROXY)
    assert _header_provider().authenticate(creds) is None
    creds = Credentials(headers={HEADER: ("anna", "anna")}, peer=PROXY)
    assert _header_provider().authenticate(creds) is None


def test_header_value_is_matched_ignoring_case_and_spaces() -> None:
    found = _header_provider().authenticate(Credentials(headers={HEADER: ("  ANNA ",)}, peer=PROXY))
    assert found is not None and found.id == "anna"


def test_header_cannot_name_an_agent_or_a_person_without_a_role() -> None:
    people = [e.principal() for e in ENTRIES] + [Principal.human("norole")]
    provider = _header_provider(principals=people)
    for who in ("bot", "norole"):
        assert provider.authenticate(Credentials(headers={HEADER: (who,)}, peer=PROXY)) is None


def test_a_presented_token_decides_alone() -> None:
    provider = _header_provider()
    header = {HEADER: ("anna",)}
    wrong = Credentials(token="wrong-" * 10, headers=header, peer=PROXY)
    assert provider.authenticate(wrong) is None  # not rescued by the header
    right = Credentials(token=TOKENS["vera"], headers=header, peer=PROXY)
    found = provider.authenticate(right)
    assert found is not None and found.id == "vera"  # the token, not the header
    bot = provider.authenticate(Credentials(token=TOKENS["bot"], peer="10.9.9.9"))
    assert bot == Principal.agent("bot")  # scripts keep using tokens, from anywhere
    no_tokens = _header_provider(tokens=None)
    assert no_tokens.authenticate(Credentials(token=TOKENS["vera"], peer=PROXY)) is None


def test_untrusted_header_is_logged_without_its_value(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    _header_provider().authenticate(
        Credentials(headers={HEADER: ("secret-person",)}, peer="10.0.0.7")
    )
    assert "untrusted" in caplog.text and "secret-person" not in caplog.text


@pytest.mark.parametrize(
    "header",
    ["authorization", "cookie", "host", "x-forwarded-for", "x-csrf-token", "x-real-ip", "x y"],
)
def test_header_name_must_be_a_custom_one(header: str) -> None:
    with pytest.raises(ValueError):
        _header_provider(header=header)
    with pytest.raises(ValueError):
        IdentityConfig(provider="trusted_header", header=header)


def test_needs_a_trusted_proxy() -> None:
    with pytest.raises(ValueError):
        _header_provider(trusted_proxies=[])


def test_config_refuses_a_proxy_list_covering_everyone() -> None:
    for everyone in ("0.0.0.0/0", "::/0"):
        with pytest.raises(ValueError):
            IdentityConfig(provider="trusted_header", header=HEADER, trusted_proxies=(everyone,))
    with pytest.raises(ValueError):
        IdentityConfig(provider="trusted_header", header=HEADER, trusted_proxies=("nope",))


def test_build_refuses_without_an_explicit_proxy_list_even_on_loopback() -> None:
    # A proxy on the same host makes every remote user a loopback client: loopback is never
    # trusted unless listed.
    config = IdentityConfig(provider="trusted_header", header=HEADER)
    for host in ("127.0.0.1", "::1", "localhost", "0.0.0.0", "192.168.1.5", "::", None):
        with pytest.raises(IdentityConfigError, match="trusted_proxies"):
            build_identity(config, ENTRIES, bind_host=host)


def test_build_with_loopback_listed_trusts_only_loopback() -> None:
    config = IdentityConfig(
        provider="trusted_header", header=HEADER, trusted_proxies=("127.0.0.1", "::1")
    )
    provider = build_identity(config, ENTRIES, bind_host="127.0.0.1", **DIRECT)
    assert provider.name == "trusted_header"
    ok = provider.authenticate(Credentials(headers={HEADER: ("anna",)}, peer="::1"))
    assert ok is not None and ok.id == "anna"
    far = provider.authenticate(Credentials(headers={HEADER: ("anna",)}, peer="10.0.0.1"))
    assert far is None


def test_config_ids_with_capitals_match_headers_in_any_case() -> None:
    entries = (
        PrincipalConfig(id="Anna", role="architect", token_sha256=hash_token(TOKENS["anna"])),
        PrincipalConfig(id="Vera.Rossi@Example.org", role="validator", token_sha256="0" * 64),
    )
    config = IdentityConfig(provider="trusted_header", header=HEADER, trusted_proxies=(PROXY,))
    provider = build_identity(config, entries, bind_host="127.0.0.1", **DIRECT)
    for sent, expected in [
        ("Anna", "anna"),
        ("anna", "anna"),
        ("ANNA", "anna"),
        ("vera.rossi@example.org", "vera.rossi@example.org"),
        ("VERA.ROSSI@EXAMPLE.ORG", "vera.rossi@example.org"),
    ]:
        found = provider.authenticate(Credentials(headers={HEADER: (sent,)}, peer=PROXY))
        assert found is not None and found.id == expected, sent
    direct = TrustedHeaderIdentity(
        header=HEADER, trusted_proxies=[PROXY], principals=[Principal.human("Anna", None)]
    )
    assert direct.authenticate(Credentials(headers={HEADER: ("anna",)}, peer=PROXY)) is None


def test_build_with_a_proxy_list_allows_a_remote_bind() -> None:
    config = IdentityConfig(provider="trusted_header", header=HEADER, trusted_proxies=("10.0.0.5",))
    provider = build_identity(config, ENTRIES, bind_host="0.0.0.0", **DIRECT)
    ok = provider.authenticate(Credentials(headers={HEADER: ("vera",)}, peer="10.0.0.5"))
    assert ok is not None and ok.id == "vera"
    # With an explicit list, loopback is no longer trusted by default.
    assert provider.authenticate(Credentials(headers={HEADER: ("vera",)}, peer=PROXY)) is None


def test_build_refuses_header_settings_with_tokens() -> None:
    with pytest.raises(IdentityConfigError):
        build_identity(IdentityConfig(header=HEADER), ENTRIES, bind_host="127.0.0.1")
    with pytest.raises(IdentityConfigError):
        build_identity(
            IdentityConfig(trusted_proxies=("10.0.0.5",)), ENTRIES, bind_host="127.0.0.1"
        )
    with pytest.raises(IdentityConfigError, match="header"):
        build_identity(IdentityConfig(provider="trusted_header"), ENTRIES, bind_host="::1")


def test_a_failed_header_is_still_a_claim() -> None:
    provider = _header_provider()
    for creds in (
        Credentials(headers={HEADER: ("mallory",)}, peer=PROXY),
        Credentials(headers={HEADER: ("anna", "anna")}, peer=PROXY),
        Credentials(headers={HEADER: ("anna",)}, peer="10.0.0.7"),
    ):
        assert provider.authenticate(creds) is None and provider.asserts_identity(creds)
    assert not provider.asserts_identity(Credentials(peer=PROXY))
    assert not TokenDigestIdentity(ENTRIES).asserts_identity(
        Credentials(headers={HEADER: ("anna",)}, peer=PROXY)
    )


@pytest.mark.parametrize("value", ["10.0.0.5/8", "0.0.0.0/1", "10.0.0.0/15", "fd00::/47"])
def test_config_refuses_typos_and_wide_proxy_networks(value: str) -> None:
    with pytest.raises(ValueError, match="trusted_proxies"):
        IdentityConfig(provider="trusted_header", header=HEADER, trusted_proxies=(value,))


def test_config_accepts_narrow_proxy_networks() -> None:
    config = IdentityConfig(
        provider="trusted_header",
        header=HEADER,
        trusted_proxies=("10.244.0.0/16", "10.0.0.5", "fd00:1::/48", "::1"),
    )
    assert config.trusted_proxies == ("10.244.0.0/16", "10.0.0.5/32", "fd00:1::/48", "::1/128")


@pytest.mark.parametrize(
    "header", ["x-forwarded-port", "x-forwarded-prefix", "x-requested-with", "x-original-url"]
)
def test_connection_headers_cannot_carry_identity(header: str) -> None:
    with pytest.raises(ValueError):
        IdentityConfig(provider="trusted_header", header=header)


@pytest.mark.parametrize(
    "header", ["x-forwarded-email", "x-forwarded-user", "x-auth-request-email", "x-remote-user"]
)
def test_identity_headers_are_accepted(header: str) -> None:
    assert IdentityConfig(provider="trusted_header", header=header).header == header


def test_warnings_any_client_can_trigger_are_throttled(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    provider = _header_provider()
    for _ in range(50):
        provider.authenticate(Credentials(headers={HEADER: ("x",)}, peer="10.0.0.7"))
    assert caplog.text.count("untrusted address") == 1


# ------------------------------------------------------------------ Architect decisions (ADR 0021)


def _header_config() -> IdentityConfig:
    return IdentityConfig(provider="trusted_header", header=HEADER, trusted_proxies=(PROXY,))


def test_header_mode_fails_closed_without_a_direct_peer() -> None:
    # Decision 2: a launcher that may rewrite the client address from X-Forwarded-For must
    # not run a header identity; only an explicit statement (magister serve) allows it.
    with pytest.raises(IdentityConfigError, match="magister serve"):
        build_identity(_header_config(), ENTRIES, bind_host="127.0.0.1", environ={})
    with pytest.raises(IdentityConfigError, match="magister serve"):
        build_identity(_header_config(), ENTRIES, bind_host="127.0.0.1", peer_is_direct=False)


@pytest.mark.parametrize("value", ["*", "127.0.0.1", ""])
def test_header_mode_is_refused_while_forwarded_allow_ips_is_set(value: str) -> None:
    env = {"FORWARDED_ALLOW_IPS": value}
    with pytest.raises(IdentityConfigError, match="FORWARDED_ALLOW_IPS"):
        build_identity(
            _header_config(), ENTRIES, bind_host="127.0.0.1", peer_is_direct=True, environ=env
        )


def test_header_mode_reads_the_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    with pytest.raises(IdentityConfigError, match="FORWARDED_ALLOW_IPS"):
        build_identity(_header_config(), ENTRIES, bind_host="127.0.0.1", peer_is_direct=True)
    monkeypatch.delenv("FORWARDED_ALLOW_IPS")
    provider = build_identity(_header_config(), ENTRIES, bind_host="127.0.0.1", peer_is_direct=True)
    assert provider.name == "trusted_header"


def test_tokens_mode_needs_no_launcher_statement() -> None:
    provider = build_identity(
        IdentityConfig(), ENTRIES, bind_host="0.0.0.0", environ={"FORWARDED_ALLOW_IPS": "*"}
    )
    assert provider.name == "tokens"  # unchanged default behaviour


def test_demo_mode_can_ask_which_identity_provider_runs() -> None:
    # Decision A: the --demo check of ADR 0020 (PR #28) refuses trusted_header with this.
    plain = ServerConfig.model_validate({"principals": [e.model_dump() for e in ENTRIES]})
    assert identity_provider_kind(plain) == "tokens"
    header = plain.model_copy(update={"identity": _header_config()})
    assert identity_provider_kind(header) == "trusted_header"
    assert "--demo" in DEMO_REFUSAL and "trusted_header" in DEMO_REFUSAL
