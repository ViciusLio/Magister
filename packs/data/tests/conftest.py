from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest


@pytest.fixture
def make_dir_symlink() -> Callable[[Path, Path], None]:
    """`make_dir_symlink(link, target)`: skips the test where the host cannot create symbolic
    links (Windows without Developer Mode or the symlink privilege, WinError 1314). The code
    under test refuses symlinks everywhere; the test only needs one to exist."""

    def make(link: Path, target: Path) -> None:
        try:
            link.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            if os.name == "posix":
                raise  # on POSIX a failure here is a real error, never a reason to skip
            pytest.skip(f"cannot create symbolic links on this host: {exc}")

    return make
