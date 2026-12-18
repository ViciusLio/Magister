"""The models config (ADR 0007). These tests need neither httpx nor network."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from magister.cli import main
from magister.live import PRESETS, ModelRegistry, resolve_path
from magister.live.config import (
    ModelsConfigError,
    Secret,
    expanded_base_url,
    load_models_config,
)

REPO = Path(__file__).resolve().parents[1]
INLINE_KEY = "sk-inline-SECRET-abcdefghijklmnop"


def write(tmp_path: Path, text: str, mode: int = 0o600) -> Path:
    p = tmp_path / "magister.models.yaml"
    p.write_text(text, encoding="utf-8")
    p.chmod(mode)
    return p


INLINE = f"providers:\n  groq:\n    api_key: {INLINE_KEY}\n"


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660])
def test_inline_key_in_a_readable_file_is_refused(tmp_path: Path, mode: int) -> None:
    p = write(tmp_path, INLINE, mode)
    with pytest.raises(ModelsConfigError, match="chmod 600") as info:
        load_models_config(p)
    assert INLINE_KEY not in str(info.value)


def test_inline_key_in_a_private_file_is_accepted(tmp_path: Path) -> None:
    reg = ModelRegistry(load_models_config(write(tmp_path, INLINE)), env={})
    provider = reg.provider("groq")
    assert provider.key is not None and provider.key.reveal() == INLINE_KEY
    assert provider.key_source == "inline"
    assert INLINE_KEY not in repr(provider) and INLINE_KEY not in repr(reg.summaries())


def test_env_keys_in_a_readable_file_are_fine(tmp_path: Path) -> None:
    p = write(tmp_path, "providers:\n  groq: {}\n", 0o644)
    reg = ModelRegistry(load_models_config(p), env={"GROQ_API_KEY": "gsk_test_0123456789"})
    row = reg.summaries()[0]
    assert (row.key_env, row.key_present, row.key_source) == ("GROQ_API_KEY", "yes", "env")
    assert row.model == PRESETS["groq"].default_model


def test_secret_never_shows_itself() -> None:
    s = Secret("abc")
    assert repr(s) == "Secret('***')" and str(s) == "***" and f"{s}" == "***"


@pytest.mark.parametrize(
    "text, match",
    [
        ("providers:\n  x: {kind: openai}\n", "preset, or both kind and base_url"),
        ("providers:\n  groq: {preset: nope}\n", "unknown preset"),
        ("providers:\n  Bad: {}\n", "invalid provider name"),
        ("providers:\n  groq: {api_key_env: 'lower'}\n", "env var NAME"),
        ("providers:\n  groq: {surprise: 1}\n", "Extra inputs"),
        ("providers:\n  groq: {base_url: 'https://u:p@h/v1'}\n", "credentials"),
        ("providers:\n  groq: {base_url: 'ftp://h/v1'}\n", "http"),
        ("providers:\n  groq: {prices: {m: {input: -1, output: 1}}}\n", "greater than"),
        ("version: 2\n", "version"),
        (": : :\n", "YAML"),
    ],
)
def test_invalid_configs(tmp_path: Path, text: str, match: str) -> None:
    with pytest.raises(ModelsConfigError, match=match):
        load_models_config(write(tmp_path, text))


def test_validation_errors_do_not_echo_an_inline_key(tmp_path: Path) -> None:
    p = write(tmp_path, f"providers:\n  groq: {{api_key: {INLINE_KEY}, max_tokens: lots}}\n")
    with pytest.raises(ModelsConfigError) as info:
        load_models_config(p)
    assert INLINE_KEY not in str(info.value)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ModelsConfigError, match="not found"):
        load_models_config(tmp_path / "nope.yaml")


def test_path_resolution() -> None:
    assert resolve_path("a.yaml", {"MAGISTER_MODELS": "b.yaml"}) == Path("a.yaml")
    assert resolve_path(None, {"MAGISTER_MODELS": "b.yaml"}) == Path("b.yaml")
    assert resolve_path(None, {}) == Path("magister.models.yaml")


def test_cloudflare_account_placeholder(tmp_path: Path) -> None:
    reg = ModelRegistry(load_models_config(write(tmp_path, "providers:\n  cloudflare: {}\n")), {})
    p = reg.provider("cloudflare")
    with pytest.raises(ModelsConfigError, match="CLOUDFLARE_ACCOUNT_ID is not set"):
        expanded_base_url(p, {})
    with pytest.raises(ModelsConfigError, match="letters, digits"):
        expanded_base_url(p, {"CLOUDFLARE_ACCOUNT_ID": "evil.com/x"})
    url = expanded_base_url(p, {"CLOUDFLARE_ACCOUNT_ID": "abc123"})
    assert url == "https://api.cloudflare.com/client/v4/accounts/abc123/ai/v1"


def test_presets_are_https_or_loopback_and_cite_docs() -> None:
    for preset in PRESETS.values():
        assert preset.doc_url.startswith("https://")
        assert preset.base_url.startswith(("https://", "http://localhost:"))
    assert set(PRESETS) >= {
        "openai", "anthropic", "gemini", "groq", "openrouter", "mistral", "cloudflare",
        "nvidia", "cohere", "sambanova", "ollama", "lmstudio",
    }  # fmt: skip


def test_example_config_lists_every_preset_and_loads(tmp_path: Path) -> None:
    text = (REPO / "magister.models.example.yaml").read_text(encoding="utf-8")
    for name in PRESETS:
        assert f"{name}:" in text
    # uncomment everything: the example must be a valid config once filled in
    lines = [ln.removeprefix("# ") if ln.startswith("#   ") else ln for ln in text.splitlines()]
    reg = ModelRegistry(load_models_config(write(tmp_path, "\n".join(lines), 0o644)), {})
    assert set(reg.names()) == {*PRESETS, "my-gateway"}


def test_real_config_name_is_git_ignored() -> None:
    assert "magister.models.yaml" in (REPO / ".gitignore").read_text(encoding="utf-8")


def test_models_list_without_httpx_needs_no_extra(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = write(tmp_path, "providers:\n  ollama: {}\n  groq: {budget_usd: 2}\n")
    assert main(["models", "--models", str(p), "list"]) == 0
    out = capsys.readouterr().out
    assert "not needed" in out and "cap $2" in out and "price unknown" in out


def test_models_cli_reports_config_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["models", "--models", str(tmp_path / "none.yaml"), "list"]) == 2
    assert "not found" in capsys.readouterr().err


# ------------------------------------------------ review fixes (2026-12-04), no httpx needed
SHAPELESS = "Zq9XvT4mB7eK2pL8wR5yN3cH6dJ1fG0a"


@pytest.mark.parametrize(
    "text",
    [
        f"providers:\n  groq:\n    {SHAPELESS}: 1\n",  # key pasted as a field name
        f"providers:\n  {SHAPELESS}:\n    preset: groq\n",  # as a provider name
        f"providers:\n  x:\n    preset: {SHAPELESS}\n",  # as a preset
    ],
)
def test_l3_misplaced_keys_are_not_echoed(tmp_path: Path, text: str) -> None:
    with pytest.raises(ModelsConfigError) as info:
        load_models_config(write(tmp_path, text))
    assert SHAPELESS not in str(info.value)


@pytest.mark.parametrize(
    "text",
    [
        'providers:\n  "groq\\n":\n    preset: groq\n',
        'providers:\n  groq:\n    api_key_env: "PATH\\n"\n',
        "providers:\n  groq:\n    budget_usd: .inf\n",
        "providers:\n  groq:\n    prices: {m: {input: true, output: '3'}}\n",
        "providers: " + "[" * 5000 + "]" * 5000 + "\n",
    ],
)
def test_l3_names_need_a_full_match_and_numbers_must_be_finite(tmp_path: Path, text: str) -> None:
    with pytest.raises(ModelsConfigError):
        load_models_config(write(tmp_path, text))


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_l3_non_regular_files_are_refused_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "fifo.yaml"
    os.mkfifo(fifo)
    with pytest.raises(ModelsConfigError, match="not a regular file"):
        load_models_config(fifo)  # O_NONBLOCK: returns at once although no writer exists


@pytest.mark.parametrize(
    "url, match",
    [
        ("https://api.example.com/${SECRET_TOKEN}/v1", "_ACCOUNT_ID"),
        ("https://${X_ACCOUNT_ID}/v1", "not allowed in the host"),
        ("http://localhost\\@evil.com/v1", "malformed"),
        ("http://loc\u0430lhost/v1", "printable ASCII"),
    ],
)
def test_l3_placeholders_only_for_account_ids_in_the_path(
    tmp_path: Path, url: str, match: str
) -> None:
    text = f"providers:\n  x:\n    kind: openai\n    base_url: '{url}'\n"
    with pytest.raises(ModelsConfigError, match=match):
        load_models_config(write(tmp_path, text))


@pytest.mark.skipif(os.name != "posix", reason="POSIX ownership")
def test_l3_inline_key_owned_by_someone_else_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = write(tmp_path, INLINE)
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(p).st_uid + 1)
    with pytest.raises(ModelsConfigError, match="another user"):
        load_models_config(p)


def test_l1_invalid_keys_show_as_invalid_in_list(tmp_path: Path) -> None:
    reg = ModelRegistry(
        load_models_config(write(tmp_path, "providers:\n  groq: {}\n", 0o644)),
        env={"GROQ_API_KEY": "\u201c" + SHAPELESS + "\u201d"},
    )
    row = reg.summaries()[0]
    assert row.key_present.startswith("invalid") and SHAPELESS not in repr(row)
