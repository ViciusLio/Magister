"""Contract tests for `SecretsProvider` (ADR 0021), run against every implementation.

Each implementation gets a factory that builds a provider holding given secrets. The contract
tests hold every provider to the same rules; the tests after them check the file provider's
permission checks (POSIX) and its Windows behaviour, and the models-config selector.
"""

from __future__ import annotations

import logging
import os
import pickle
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from magister.live.config import (
    ModelsConfigError,
    load_models_config,
    resolve,
    secrets_provider,
)
from magister.secrets import (
    EnvSecretsProvider,
    FileSecretsProvider,
    Secret,
    SecretsError,
    SecretsProvider,
    build_secrets_provider,
)

POSIX = os.name == "posix"
VALUE = "fake-secret-value-0123456789"  # obviously fake

Factory = Callable[[Mapping[str, str]], SecretsProvider]


def _private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, exist_ok=True)
    if POSIX:
        path.chmod(0o700)
    return path


def _write(folder: Path, name: str, value: str, mode: int = 0o600) -> Path:
    target = folder / name
    target.write_text(value, encoding="utf-8")
    if POSIX:
        target.chmod(mode)
    return target


def _env(_: Path) -> Factory:
    return lambda secrets: EnvSecretsProvider(dict(secrets))


def _file(tmp: Path) -> Factory:
    def make(secrets: Mapping[str, str]) -> SecretsProvider:
        folder = _private_dir(tmp / "secrets")
        for name, value in secrets.items():
            _write(folder, name, value)
        return FileSecretsProvider(folder, allow_unchecked=not POSIX)  # decision B opt-in

    return make


IMPLEMENTATIONS: dict[str, Callable[[Path], Factory]] = {"env": _env, "file": _file}


@pytest.fixture(params=sorted(IMPLEMENTATIONS))
def make(request: pytest.FixtureRequest, tmp_path: Path) -> Factory:
    return IMPLEMENTATIONS[request.param](tmp_path)


# ------------------------------------------------------------------ the contract


def test_satisfies_the_protocol(make: Factory) -> None:
    provider = make({})
    assert isinstance(provider, SecretsProvider)
    assert provider.name in ("env", "file")


def test_a_set_secret_is_returned(make: Factory) -> None:
    found = make({"MY_KEY": VALUE}).get("MY_KEY")
    assert isinstance(found, Secret) and found.reveal() == VALUE


def test_missing_and_blank_secrets_are_none(make: Factory) -> None:
    provider = make({"BLANK": "  \n", "OTHER": VALUE})
    assert provider.get("MISSING") is None
    assert provider.get("BLANK") is None


def test_surrounding_whitespace_is_stripped(make: Factory) -> None:
    found = make({"MY_KEY": f"  {VALUE}\n"}).get("MY_KEY")
    assert found is not None and found.reveal() == VALUE


def test_names_are_case_sensitive(make: Factory) -> None:
    with pytest.raises(SecretsError):
        make({"MY_KEY": VALUE}).get("my_key")


@pytest.mark.parametrize(
    "name",
    ["", "my_key", "1KEY", "A" * 65, "A B", "A.B", "A/B", "../KEY", "..", "A\\B", "$KEY", "K\x00"],
)
def test_invalid_names_are_refused_before_any_lookup(make: Factory, name: str) -> None:
    with pytest.raises(SecretsError) as caught:
        make({"KEY": VALUE}).get(name)
    assert VALUE not in str(caught.value)


def test_values_never_show(make: Factory, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    provider = make({"MY_KEY": VALUE})
    found = provider.get("MY_KEY")
    assert found is not None
    for shown in (repr(found), str(found), f"{found}", f"{found!r}", repr(provider)):
        assert VALUE not in shown
    with pytest.raises(TypeError):
        pickle.dumps(found)
    assert VALUE not in caplog.text


def test_answers_are_stable(make: Factory) -> None:
    provider = make({"MY_KEY": VALUE})
    first, second = provider.get("MY_KEY"), provider.get("MY_KEY")
    assert first is not None and second is not None and first.reveal() == second.reveal()


# ------------------------------------------------------------------ env specifics


def test_env_snapshot_defaults_to_os_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAGISTER_TEST_SECRET", VALUE)
    found = EnvSecretsProvider().get("MAGISTER_TEST_SECRET")
    assert found is not None and found.reveal() == VALUE


# ------------------------------------------------------------------ file specifics


def test_file_provider_needs_an_existing_folder(tmp_path: Path) -> None:
    with pytest.raises(SecretsError, match="cannot open"):
        FileSecretsProvider(tmp_path / "missing")
    (tmp_path / "plain").write_text("x")
    with pytest.raises(SecretsError, match="not a folder"):
        FileSecretsProvider(tmp_path / "plain")


def test_file_provider_refuses_a_folder_entry(tmp_path: Path) -> None:
    folder = _private_dir(tmp_path / "s")
    (folder / "SUBDIR").mkdir()
    with pytest.raises(SecretsError):
        FileSecretsProvider(folder, allow_unchecked=not POSIX).get("SUBDIR")


def test_file_provider_refuses_a_huge_file(tmp_path: Path) -> None:
    folder = _private_dir(tmp_path / "s")
    _write(folder, "BIG", "x" * (64 * 1024 + 1))
    with pytest.raises(SecretsError, match="larger"):
        FileSecretsProvider(folder, allow_unchecked=not POSIX).get("BIG")


def test_file_provider_refuses_non_utf8(tmp_path: Path) -> None:
    folder = _private_dir(tmp_path / "s")
    (folder / "BIN").write_bytes(b"\xff\xfe\x00")
    if POSIX:
        (folder / "BIN").chmod(0o600)
    with pytest.raises(SecretsError, match="UTF-8"):
        FileSecretsProvider(folder, allow_unchecked=not POSIX).get("BIN")


@pytest.mark.skipif(not POSIX, reason="POSIX permission bits")
@pytest.mark.parametrize("mode", [0o644, 0o604, 0o601, 0o620, 0o660, 0o666, 0o777])
def test_file_provider_refuses_files_others_can_reach(tmp_path: Path, mode: int) -> None:
    folder = _private_dir(tmp_path / "s")
    path = _write(folder, "KEY", VALUE, mode)
    with pytest.raises(SecretsError, match="chmod 600") as caught:
        FileSecretsProvider(folder, allow_unchecked=not POSIX).get("KEY")
    assert VALUE not in str(caught.value) and str(path) in str(caught.value)


@pytest.mark.skipif(not POSIX, reason="POSIX permission bits")
@pytest.mark.parametrize("mode", [0o600, 0o400, 0o640, 0o440])
def test_file_provider_accepts_private_files(tmp_path: Path, mode: int) -> None:
    folder = _private_dir(tmp_path / "s")
    _write(folder, "KEY", VALUE, mode)
    found = FileSecretsProvider(folder, allow_unchecked=not POSIX).get("KEY")
    assert found is not None and found.reveal() == VALUE


@pytest.mark.skipif(not POSIX, reason="POSIX permission bits")
def test_file_provider_refuses_a_folder_others_can_write(tmp_path: Path) -> None:
    folder = tmp_path / "open"
    folder.mkdir()
    folder.chmod(0o777)
    with pytest.raises(SecretsError, match="written by group or others"):
        FileSecretsProvider(folder)
    folder.chmod(0o1777)  # sticky, like /tmp: others cannot swap our files
    assert FileSecretsProvider(folder, allow_unchecked=not POSIX).get("NONE") is None


@pytest.mark.skipif(not POSIX, reason="POSIX permission bits")
def test_file_provider_refuses_a_group_writable_parent_of_a_linked_file(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o770)
    target = _write(shared, "REAL", VALUE)
    folder = _private_dir(tmp_path / "s")
    (folder / "KEY").symlink_to(target)
    with pytest.raises(SecretsError, match="replace"):
        FileSecretsProvider(folder, allow_unchecked=not POSIX).get("KEY")


@pytest.mark.skipif(not POSIX, reason="POSIX permission bits")
def test_file_provider_follows_links_to_private_files(tmp_path: Path) -> None:
    # Kubernetes mounts secrets as links into a ..data folder.
    folder = _private_dir(tmp_path / "s")
    data = _private_dir(folder / "..data")
    _write(data, "KEY", VALUE)
    (folder / "KEY").symlink_to(data / "KEY")
    found = FileSecretsProvider(folder, allow_unchecked=not POSIX).get("KEY")
    assert found is not None and found.reveal() == VALUE


def test_unchecked_platforms_refuse_files_unless_opted_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Architect decision B: where permissions cannot be checked (Windows), refuse by default.
    monkeypatch.setattr("magister.secrets.permissions_checkable", lambda: False)
    folder = _private_dir(tmp_path / "s")
    _write(folder, "KEY", VALUE)
    with pytest.raises(SecretsError, match="allow_unchecked_permissions"):
        FileSecretsProvider(folder)
    with pytest.raises(SecretsError, match="allow_unchecked_permissions"):
        build_secrets_provider("file", directory=folder)
    caplog.set_level(logging.WARNING)
    provider = build_secrets_provider("file", directory=folder, allow_unchecked=True)
    assert "not checked" in caplog.text and "ACL" in caplog.text
    found = provider.get("KEY")
    assert found is not None and found.reveal() == VALUE


def test_the_opt_in_is_only_for_the_file_provider() -> None:
    with pytest.raises(SecretsError, match="only used with provider: file"):
        build_secrets_provider("env", allow_unchecked=True)


@pytest.mark.skipif(POSIX, reason="the real Windows behaviour")
def test_windows_refuses_by_default(tmp_path: Path) -> None:
    with pytest.raises(SecretsError, match="cannot be checked"):
        FileSecretsProvider(_private_dir(tmp_path / "s"))


def test_build_selects_and_validates(tmp_path: Path) -> None:
    assert build_secrets_provider().name == "env"
    folder = _private_dir(tmp_path / "s")
    assert (
        build_secrets_provider("file", directory=folder, allow_unchecked=not POSIX).name == "file"
    )
    with pytest.raises(SecretsError, match="needs dir"):
        build_secrets_provider("file")
    with pytest.raises(SecretsError, match="only used"):
        build_secrets_provider("env", directory=folder)
    with pytest.raises(SecretsError, match="unknown"):
        build_secrets_provider("vault")


# ------------------------------------------------------------------ the models config selector

MODELS = """
version: 1
providers:
  groq:
    api_key_env: GROQ_API_KEY
"""


def _models(tmp_path: Path, extra: str = "") -> Path:
    path = tmp_path / "magister.models.yaml"
    path.write_text(MODELS + extra, encoding="utf-8")
    return path


def test_models_default_to_env_as_before(tmp_path: Path) -> None:
    config = load_models_config(_models(tmp_path))
    assert config.secrets.provider == "env"
    provider = resolve(config, {"GROQ_API_KEY": VALUE})["groq"]
    assert provider.key is not None and provider.key.reveal() == VALUE
    assert provider.key_source == "env"
    assert resolve(config, {})["groq"].key is None


OPT_IN = "" if POSIX else "  allow_unchecked_permissions: true\n"


def test_models_read_keys_from_a_file_folder(tmp_path: Path) -> None:
    folder = _private_dir(tmp_path / "keys")
    _write(folder, "GROQ_API_KEY", VALUE + "\n")
    config = load_models_config(
        _models(tmp_path, "secrets:\n  provider: file\n  dir: keys\n" + OPT_IN)
    )
    assert config.secrets.dir == folder.resolve()
    provider = resolve(config, {"GROQ_API_KEY": "from-env-not-used"})["groq"]
    assert provider.key is not None and provider.key.reveal() == VALUE
    assert provider.key_source == "file"


def test_models_file_provider_errors_name_the_provider_not_the_value(tmp_path: Path) -> None:
    config = load_models_config(_models(tmp_path, "secrets:\n  provider: file\n  dir: missing\n"))
    with pytest.raises(ModelsConfigError, match="secrets folder"):
        secrets_provider(config, {})
    if POSIX:
        folder = _private_dir(tmp_path / "keys")
        _write(folder, "GROQ_API_KEY", VALUE, 0o644)
        config = load_models_config(_models(tmp_path, "secrets:\n  provider: file\n  dir: keys\n"))
        with pytest.raises(ModelsConfigError, match="provider groq") as caught:
            resolve(config, {})
        assert VALUE not in str(caught.value)


def test_models_refuse_unknown_secrets_settings(tmp_path: Path) -> None:
    with pytest.raises(ModelsConfigError):
        load_models_config(_models(tmp_path, "secrets:\n  provider: vault\n"))
    with pytest.raises(ModelsConfigError):
        load_models_config(_models(tmp_path, "secrets:\n  path: /x\n"))


def test_models_on_windows_need_the_explicit_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("magister.secrets.permissions_checkable", lambda: False)
    _private_dir(tmp_path / "keys")
    config = load_models_config(_models(tmp_path, "secrets:\n  provider: file\n  dir: keys\n"))
    with pytest.raises(ModelsConfigError, match="allow_unchecked_permissions"):
        resolve(config, {})
    opted = load_models_config(
        _models(
            tmp_path,
            "secrets:\n  provider: file\n  dir: keys\n  allow_unchecked_permissions: true\n",
        )
    )
    assert resolve(opted, {})["groq"].key is None


def test_lower_case_env_names_behave_as_in_the_beta(tmp_path: Path) -> None:
    # Architect decision C (no N-1 break): 0.1.0b1 already refused a lower-case api_key_env
    # when loading the models config ("must be an env var NAME"); that answer is unchanged,
    # so no existing config that loaded before stops loading now.
    path = tmp_path / "magister.models.yaml"
    path.write_text("version: 1\nproviders:\n  groq:\n    api_key_env: my_key\n", encoding="utf-8")
    with pytest.raises(ModelsConfigError, match="api_key_env must be an env var NAME"):
        load_models_config(path)
    upper = _models(tmp_path)  # GROQ_API_KEY, as every preset and documented example
    assert resolve(load_models_config(upper), {"GROQ_API_KEY": VALUE})["groq"].key is not None
