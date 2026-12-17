"""The one place where the SDD pack imports from the SDLC pack (ADR 0015).

Every name the pack reuses from `magister_sdlc` is imported here and only here, so a change
in the SDLC pack touches one file of this pack.

TODO(PR #19, ViciusLio/Magister): the SDLC pack is declaring a public `magister_sdlc` API (the
names will be listed in that PR's description). When it lands, import these names from that
public API and drop the module paths below, which are internal today.
"""

from __future__ import annotations

from magister_sdlc.checks import Case, CheckSpec, run_check
from magister_sdlc.demo import shown_context
from magister_sdlc.handlers import MAX_FILE_BYTES, Patch, patch_sha256, sanitise
from magister_sdlc.paths import (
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
    "MAX_FILE_BYTES",
    "Case",
    "CheckSpec",
    "CopyLimits",
    "Patch",
    "UnsafePathError",
    "check_relpath",
    "check_unique",
    "copy_repo",
    "patch_sha256",
    "read_regular",
    "resolve_inside",
    "run_check",
    "sanitise",
    "sha256_bytes",
    "shown_context",
]
