"""The public API of the SDLC pack: what other packs (for example `magister-sdd`) may reuse.

Import from here, not from the pack's modules: the names below are kept stable within a minor
version and changes are listed in the changelog; everything else in `magister_sdlc` is internal
and may change without notice.

- Line inputs and AI output schemas: `Ticket`, `Spec`, `FileChange`, `Patch`, `ReviewNote`,
  their limits, and `patch_sha256` (the hash every acting step recomputes).
- Path rules (one rule for ticket, check, patch, copy and PR): `check_relpath`, `check_unique`,
  `resolve_inside`, `read_regular`, `copy_repo`, `CopyLimits`, `sha256_bytes`,
  `UnsafePathError`.
- Checks run out of the engine's process and judged in it: `CheckSpec`, `Case`,
  `parse_check`, `run_check` (with an optional `Boundary`), `MAX_CHECK_FILE_BYTES`.
- Check isolation (ADR 0014): the `Boundary` Protocol, `ProcessBoundary` (a command-prefix
  boundary), `SeparateUser`, `prove` (fail-closed self-test), `summary`, `Launch`,
  `BoundaryError`. A pack accepts a live model only next to a proof where `passed`,
  `isolating` and the boundary's `kind` all hold; see `handlers._require_model_allowed`.
- Pull request text and payload: `sanitise`, `build_pr_payload`.
- Gate pages (ADR 0009): `shown_context`, the context hashes a decision binds.
- The line itself: `Workspace`, `make_handlers`.
"""

from __future__ import annotations

from .checks import MAX_CHECK_FILE_BYTES, Case, CheckSpec, parse_check, run_check
from .demo import shown_context
from .handlers import (
    MAX_ALLOWED_PATHS,
    MAX_FILE_BYTES,
    MAX_FILES_IN_PATCH,
    MAX_PATCH_BYTES,
    FileChange,
    Patch,
    ReviewNote,
    Spec,
    Ticket,
    Workspace,
    build_pr_payload,
    make_handlers,
    patch_sha256,
    sanitise,
)
from .isolation import (
    Boundary,
    BoundaryError,
    Launch,
    ProcessBoundary,
    SeparateUser,
    prove,
    summary,
)
from .paths import (
    CopyLimits,
    UnsafePathError,
    check_relpath,
    check_unique,
    copy_repo,
    read_regular,
    resolve_inside,
    sha256_bytes,
)

__all__ = [
    "MAX_ALLOWED_PATHS",
    "MAX_CHECK_FILE_BYTES",
    "MAX_FILES_IN_PATCH",
    "MAX_FILE_BYTES",
    "MAX_PATCH_BYTES",
    "Boundary",
    "BoundaryError",
    "Case",
    "CheckSpec",
    "CopyLimits",
    "FileChange",
    "Launch",
    "Patch",
    "ProcessBoundary",
    "ReviewNote",
    "SeparateUser",
    "Spec",
    "Ticket",
    "UnsafePathError",
    "Workspace",
    "build_pr_payload",
    "check_relpath",
    "check_unique",
    "copy_repo",
    "make_handlers",
    "parse_check",
    "patch_sha256",
    "prove",
    "read_regular",
    "resolve_inside",
    "run_check",
    "sanitise",
    "sha256_bytes",
    "shown_context",
    "summary",
]
