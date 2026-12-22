"""A line from a YAML file, with no pack (ADR 0028).

`line_specs(path)` gives what an installed pack gives a host: a simulated `LineSpec` under the
line's name and, when every prompt agent's request has a bound, a live variant `<name>_live`
that a host exposes only when its configuration opts it in (ADR 0010). Built-in handlers are
stateless and read everything from the run, so both variants resume after a restart.

A Python handlers file (decision 7) is code chosen by whoever runs the CLI or writes the server
config, never named by the line YAML. It defines `HANDLERS`, a dict of names to callables.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import __version__
from .builtins import builtin_handlers, parse_answers, prompt_bytes, simulated_model
from .engine import Handler
from .errors import LineDefinitionError, MagisterError
from .hosting import LineSpec, RunBundle
from .line import AI_KINDS, LineDef, load_line
from .llm import LLMAdapter
from .prompt_spec import BUILTIN_PREFIX, BUILTINS_VERSION, SAVE

__all__ = [
    "LIVE_SUFFIX",
    "LiveTerms",
    "YamlLine",
    "handler_names",
    "line_specs",
    "live_terms",
    "load_handlers_file",
    "load_yaml_line",
]

LIVE_SUFFIX = "_live"
MAX_NAME = 36  # so that `<name>_live` fits the 41-character line key
_KEY = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
# Pack default for an AI station whose handler is Python (its prompt size is unknown here).
PYTHON_STATION_PROMPT_BYTES = 200_000


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_handlers_file(path: str | Path) -> tuple[dict[str, Handler], str]:
    """The `HANDLERS` dict of a Python file and the file's SHA-256. Imported under a unique
    module name, without changing `sys.path`."""
    path = Path(path)
    try:
        digest = _sha256_file(path)
    except OSError as exc:
        raise MagisterError(f"cannot read the handlers file: {type(exc).__name__}") from None
    name = f"magister_handlers_{digest[:16]}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise MagisterError("the handlers file is not a Python file")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses and pickling look the module up by name
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(name, None)
        raise MagisterError(
            f"the handlers file failed to load: {type(exc).__name__}: {exc}"
        ) from None
    handlers = getattr(module, "HANDLERS", None)
    if not isinstance(handlers, Mapping):
        raise MagisterError("the handlers file must define HANDLERS = {name: function, ...}")
    out: dict[str, Handler] = {}
    for key, fn in handlers.items():
        if not isinstance(key, str) or not key:
            raise MagisterError("HANDLERS: every name must be non-empty text")
        if key.startswith(BUILTIN_PREFIX):
            raise MagisterError(f"HANDLERS: '{key}' uses the reserved prefix '{BUILTIN_PREFIX}'")
        if not callable(fn):
            raise MagisterError(f"HANDLERS: '{key}' is not a function")
        out[key] = fn
    return out, digest


def handler_names(path: str | Path) -> tuple[list[str], str]:
    """The names in a handlers file's `HANDLERS` and the file's SHA-256, read without running
    the file (`magister check` runs nothing): `HANDLERS` must be a top-level dict literal with
    text keys, as `magister new line` and the docs write it."""
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise MagisterError(f"cannot read the handlers file: {type(exc).__name__}") from None
    try:
        tree = ast.parse(raw, filename=path.name)
    except (SyntaxError, ValueError) as exc:
        raise MagisterError(f"the handlers file is not valid Python: {exc}") from None
    found: ast.expr | None = None
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "HANDLERS" for t in node.targets)
        ) or (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "HANDLERS"
        ):
            found = node.value
    if not isinstance(found, ast.Dict):
        raise MagisterError(
            "the handlers file must define HANDLERS = {name: function, ...} as a dict literal "
            "at top level (magister check reads it without running the file)"
        )
    names: list[str] = []
    for key in found.keys:
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value):
            raise MagisterError("HANDLERS: every name must be non-empty text, written literally")
        if key.value.startswith(BUILTIN_PREFIX):
            raise MagisterError(
                f"HANDLERS: '{key.value}' uses the reserved prefix '{BUILTIN_PREFIX}'"
            )
        names.append(key.value)
    return names, hashlib.sha256(raw).hexdigest()


def _not_imported(name: str) -> Handler:
    def handler(ctx: Any) -> Mapping[str, Any]:
        raise MagisterError(f"handler '{name}' was only named, not imported (magister check)")

    return handler


def load_yaml_line(path: str | Path) -> LineDef:
    """The line in `path`, with every load-time check, its name usable as a host key."""
    path = Path(path)
    try:
        line = load_line(path)
    except OSError as exc:
        raise LineDefinitionError(f"cannot read {path.name}: {type(exc).__name__}") from None
    except UnicodeDecodeError:
        raise LineDefinitionError(f"{path.name} is not UTF-8 text") from None
    if not _KEY.match(line.name) or len(line.name) > MAX_NAME:
        raise LineDefinitionError(
            f"line name '{line.name}': 1 to {MAX_NAME} of a-z, 0-9 and _, starting with a letter"
        )
    return line


def bind_handlers(line: LineDef, extra: Mapping[str, Handler] | None = None) -> dict[str, Handler]:
    """The built-ins plus `extra`; refuses a line naming a handler neither provides."""
    handlers: dict[str, Handler] = {**builtin_handlers(line), **dict(extra or {})}
    for st in line.stations:
        if st.handler == SAVE:
            continue  # ADR 0031: the engine runs it itself
        if st.handler and st.handler not in handlers:
            hint = "" if st.handler.startswith(BUILTIN_PREFIX) else " (give a handlers file)"
            raise LineDefinitionError(f"station '{st.id}': no handler '{st.handler}'{hint}")
    return handlers


@dataclass(frozen=True)
class LiveTerms:
    """What the worst case (ADR 0024) needs for a YAML line, computed from the line."""

    station_prompt_bytes: dict[str, int]
    station_json_repairs: dict[str, int]


def live_terms(line: LineDef) -> LiveTerms:
    """Per AI station: its largest request and its repairs. Raises when a prompt agent reads
    a value with no bound (decision 5): give the data entry a `max_bytes`."""
    sizes: dict[str, int] = {}
    repairs: dict[str, int] = {}
    for st in line.stations:
        if st.kind not in AI_KINDS:
            continue
        if st.prompt is None:
            sizes[st.id] = PYTHON_STATION_PROMPT_BYTES
            continue
        size = prompt_bytes(line, st.id)
        if size is None:
            raise LineDefinitionError(
                f"station '{st.id}': a data value has no bound; give it max_bytes to run it "
                "with a real model"
            )
        sizes[st.id] = size
        repairs[st.id] = st.prompt.repairs
    return LiveTerms(sizes, repairs)


@dataclass(frozen=True)
class YamlLine:
    """A YAML line bound to its files, ready to run."""

    path: Path
    line: LineDef
    handlers: dict[str, Handler]
    answers: Path | None = None
    host_data: dict[str, Any] = field(default_factory=dict)
    # The answers file as read once at load: what ran is what `answers_sha256` names.
    answers_script: dict[str, list[Any]] | None = None

    def simulated_model(self) -> Any:
        return simulated_model(self.line, self.answers_script)

    @classmethod
    def load(
        cls,
        path: str | Path,
        *,
        handlers: str | Path | None = None,
        answers: str | Path | None = None,
        import_handlers: bool = True,
    ) -> YamlLine:
        """`import_handlers=False` (`magister check`): the handlers file is read, not run;
        its names are bound to stand-ins that refuse to run."""
        path = Path(path)
        line = load_yaml_line(path)
        extra: dict[str, Handler] = {}
        host: dict[str, Any] = {
            "builtins": BUILTINS_VERSION,
            "magister": __version__,
            "line_file_sha256": _sha256_file(path),
        }
        if handlers is not None and import_handlers:
            extra, digest = load_handlers_file(handlers)
            host["handlers_sha256"] = digest
        elif handlers is not None:
            names, digest = handler_names(handlers)
            extra = {n: _not_imported(n) for n in names}
            host["handlers_sha256"] = digest
        bound = bind_handlers(line, extra)
        answers_path = Path(answers) if answers is not None else None
        script: dict[str, list[Any]] | None = None
        if answers_path is not None:
            try:
                raw = answers_path.read_bytes()
                text = raw.decode("utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise MagisterError(f"cannot read the answers file: {type(exc).__name__}") from None
            host["answers_sha256"] = hashlib.sha256(raw).hexdigest()
            script = parse_answers(text)
            simulated_model(line, script)  # refuse a broken file now, not at a run
        else:
            host["answers_sha256"] = "generic"
        return cls(
            path=path,
            line=line,
            handlers=bound,
            answers=answers_path,
            host_data=host,
            answers_script=script,
        )


def line_specs(
    loaded: YamlLine,
    *,
    title: str | None = None,
    description: str = "",
    initial: Mapping[str, Any] | None = None,
) -> tuple[dict[str, LineSpec], str | None]:
    """The simulated `LineSpec` and, when its worst case can be computed, the live variant.
    Returns the specs by key and, if the live variant was left out, why."""
    line = loaded.line
    data = dict(initial or {})
    title = title or line.name

    def build(_: Path) -> RunBundle:
        return RunBundle(handlers=loaded.handlers, llm=loaded.simulated_model(), initial=data)

    def resume(_: Path, llm: LLMAdapter | None) -> RunBundle:
        model = loaded.simulated_model() if llm is None else llm
        return RunBundle(handlers=loaded.handlers, llm=model, initial={})

    sim_host = dict(loaded.host_data)
    specs = {
        line.name: LineSpec(
            name=line.name,
            title=title,
            description=description,
            line=line,
            simulated=True,
            build=build,
            resume=resume,
            host_data=sim_host,
        )
    }
    try:
        terms = live_terms(line)
    except LineDefinitionError as exc:
        return specs, str(exc)

    def needs_a_model(_: Path) -> RunBundle:
        raise MagisterError(f"{line.name}{LIVE_SUFFIX} needs a real model from the host")

    def build_live(_: Path, llm: LLMAdapter) -> RunBundle:
        return RunBundle(handlers=loaded.handlers, llm=llm, initial=data)

    def resume_live(_: Path, llm: LLMAdapter | None) -> RunBundle:
        if llm is None:
            raise MagisterError(f"{line.name}{LIVE_SUFFIX} resumes only with the host's model")
        return RunBundle(handlers=loaded.handlers, llm=llm, initial={})

    live_host = {k: v for k, v in loaded.host_data.items() if k != "answers_sha256"}
    key = f"{line.name}{LIVE_SUFFIX}"
    specs[key] = LineSpec(
        name=key,
        title=f"{title} (live models)",
        description=description,
        line=line,
        simulated=False,
        build=needs_a_model,
        build_live=build_live,
        resume=resume_live,
        live_prompt_bytes=PYTHON_STATION_PROMPT_BYTES,
        live_station_prompt_bytes=terms.station_prompt_bytes,
        live_json_repairs=1,
        live_station_json_repairs=terms.station_json_repairs,
        host_data=live_host,
    )
    return specs, None
