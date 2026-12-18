"""Secrets by name, behind one interface (ADR 0021).

Code that needs a secret asks a `SecretsProvider` for it by name and gets a `Secret` back, or
None when the secret is not set. Two providers ship with the core:

- `EnvSecretsProvider` (the default): the value of the environment variable of that name.
  This is what `api_key_env` in `magister.models.yaml` always did.
- `FileSecretsProvider`: the content of the file of that name in one folder, as written by
  Docker and Kubernetes secrets, a Vault Agent template or any secret-manager sidecar. On
  POSIX the file and the folder must be private (see `FileSecretsProvider`).

Rules for every provider (the contract tests in `tests/test_secrets_contract.py` hold each
implementation to them):

- A name is 1 to 64 of `A-Z`, `0-9` and `_`, starting with a letter; anything else raises
  `SecretsError` before any lookup (no path, no glob, no expansion).
- A secret that is not set, or set to blank, is None. Surrounding whitespace is stripped.
- A value is never logged, never put in an exception message and never shown by `repr`,
  `str` or an f-string: `Secret` prints as `***`.
- A provider refuses, with `SecretsError`, a source it cannot trust (a file others can read);
  it does not fall back to another source.
"""

from __future__ import annotations

import logging
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .errors import MagisterError

log = logging.getLogger("magister.secrets")

SECRET_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")  # always used with fullmatch
MAX_SECRET_BYTES = 64 * 1024


class SecretsError(MagisterError):
    """A secret name is invalid or its source is unsafe. Never contains a secret value."""


class Secret:
    """A value that never shows itself: `repr`, `str` and f-strings give `***`."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret('***')"

    def __str__(self) -> str:
        return "***"

    def __format__(self, spec: str) -> str:
        return "***"

    def __reduce__(self) -> Any:  # never pickled with its value
        raise TypeError("a Secret cannot be pickled")


@runtime_checkable
class SecretsProvider(Protocol):
    """Resolves a secret by name. `name` says where secrets come from ("env", "file"); it is
    what `magister models list` shows as the key source, never a value."""

    @property
    def name(self) -> str: ...

    def get(self, name: str) -> Secret | None:
        """The secret called `name`, or None when it is not set. Raises `SecretsError` for an
        invalid name or an unsafe source."""
        ...


def check_name(name: str) -> str:
    if not isinstance(name, str) or not SECRET_NAME.fullmatch(name):
        raise SecretsError("a secret name is 1 to 64 of A-Z, 0-9 and _, starting with a letter")
    return name


def _secret(value: str) -> Secret | None:
    value = value.strip()
    return Secret(value) if value else None


class EnvSecretsProvider:
    """Secrets from environment variables (the beta default). `environ` defaults to a
    snapshot of `os.environ` taken when the provider is built."""

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._env: Mapping[str, str] = dict(os.environ if environ is None else environ)

    @property
    def name(self) -> str:
        return "env"

    def get(self, name: str) -> Secret | None:
        return _secret(self._env.get(check_name(name), ""))


def permissions_checkable() -> bool:
    """Whether file mode bits say who can read a file here (POSIX), so the checks apply."""
    return os.name == "posix"


class FileSecretsProvider:
    """Secrets from files: secret `NAME` is the file `<directory>/NAME`.

    On POSIX, a secret file is refused (`SecretsError`, naming the file and the fix) when:
    - it is not a regular file (after following links, as Kubernetes mounts use them);
    - others have any access to it, or its group can write to it (`chmod 600` or `640`);
    - it belongs to someone other than the current user or root;
    - its folder can be written by group or others without the sticky bit (anyone could
      swap the file).
    The folder itself is checked the same way when the provider is built.

    Where these checks cannot be made (Windows: NTFS ACLs, not mode bits, say who can read a
    file), the provider refuses to start unless `allow_unchecked=True` (the models config's
    `secrets: {allow_unchecked_permissions: true}`), an explicit decision that the folder is
    protected some other way; it then warns once per folder (Architect decision B, ADR 0021).
    See docs/security/identity-and-secrets.md.
    """

    def __init__(self, directory: str | os.PathLike[str], *, allow_unchecked: bool = False) -> None:
        self._dir = Path(directory)
        try:
            info = os.stat(self._dir)
        except OSError as exc:
            raise SecretsError(f"cannot open secrets folder {self._dir}: {exc.strerror}") from None
        if not stat.S_ISDIR(info.st_mode):
            raise SecretsError(f"secrets folder {self._dir} is not a folder")
        if permissions_checkable():
            self._check_folder(self._dir, info, what="secrets folder")
        elif not allow_unchecked:
            raise SecretsError(
                f"secrets folder {self._dir}: file permissions cannot be checked on this "
                "platform, so secret files are refused. Protect the folder with ACLs, then set "
                "secrets: {allow_unchecked_permissions: true} in the models config"
            )
        elif str(self._dir) not in _WARNED:
            _WARNED.add(str(self._dir))
            log.warning(
                "secrets folder %s: file permissions are not checked on this platform; "
                "protect it with ACLs so only this account can read it",
                self._dir,
            )

    @property
    def name(self) -> str:
        return "file"

    @staticmethod
    def _check_owner(path: Path, info: os.stat_result, *, what: str) -> None:
        if info.st_uid not in (os.geteuid(), 0):  # type: ignore[attr-defined,unused-ignore]
            raise SecretsError(f"{what} {path} belongs to another user")

    @classmethod
    def _check_folder(cls, path: Path, info: os.stat_result, *, what: str) -> None:
        cls._check_owner(path, info, what=what)
        if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
            raise SecretsError(
                f"{what} {path} can be written by group or others (they could replace a "
                "secret); chmod 700 it"
            )

    def _check_file(self, path: Path, info: os.stat_result) -> None:
        if not stat.S_ISREG(info.st_mode):
            raise SecretsError(f"secret file {path} is not a regular file")
        if not permissions_checkable():
            return  # only reachable with allow_unchecked (see __init__)
        mode = stat.S_IMODE(info.st_mode)
        if mode & 0o027:
            raise SecretsError(
                f"secret file {path} is accessible by others or writable by its group "
                f"(mode {mode:o}); run: chmod 600 {path}"
            )
        self._check_owner(path, info, what="secret file")
        real = path.resolve().parent  # after links: the folder the file really sits in
        try:
            parent = os.stat(real)
        except OSError:
            raise SecretsError(f"cannot check the folder of secret file {path}") from None
        self._check_owner(real, parent, what=f"the folder of secret file {path},")
        if parent.st_mode & 0o022 and not parent.st_mode & stat.S_ISVTX:
            raise SecretsError(
                f"secret file {path} is in a folder group or others can write to "
                "(they could replace it)"
            )

    def get(self, name: str) -> Secret | None:
        path = self._dir / check_name(name)
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)  # a FIFO cannot block the open
        try:
            fd = os.open(path, flags)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise SecretsError(f"cannot open secret file {path}: {exc.strerror}") from None
        try:
            self._check_file(path, os.fstat(fd))  # the file actually opened: no race
            try:
                with os.fdopen(fd, "rb", closefd=False) as fh:
                    data = fh.read(MAX_SECRET_BYTES + 1)
            except OSError as exc:
                raise SecretsError(f"cannot read secret file {path}: {exc.strerror}") from None
        finally:
            os.close(fd)
        if len(data) > MAX_SECRET_BYTES:
            raise SecretsError(f"secret file {path} is larger than {MAX_SECRET_BYTES} bytes")
        try:
            return _secret(data.decode("utf-8"))
        except UnicodeDecodeError:
            raise SecretsError(f"secret file {path} is not UTF-8 text") from None


SECRETS_PROVIDERS = ("env", "file")
_WARNED: set[str] = set()  # folders already warned about (Windows), once per process


def build_secrets_provider(
    kind: str = "env",
    *,
    directory: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
    allow_unchecked: bool = False,
) -> SecretsProvider:
    """The configured provider: "env" (default) or "file" (needs `directory`)."""
    if kind == "env":
        if directory is not None or allow_unchecked:
            raise SecretsError(
                "secrets: dir and allow_unchecked_permissions are only used with provider: file"
            )
        return EnvSecretsProvider(environ)
    if kind == "file":
        if directory is None:
            raise SecretsError("secrets: provider file needs dir: <folder of secret files>")
        return FileSecretsProvider(directory, allow_unchecked=allow_unchecked)
    raise SecretsError(f"secrets: unknown provider (known: {', '.join(SECRETS_PROVIDERS)})")
