from __future__ import annotations

import importlib.util

collect_ignore_glob: list[str] = []
if importlib.util.find_spec("httpx") is None:  # the live router needs the `live` extra
    collect_ignore_glob.append("test_live_*.py")
