"""Station handlers of the 'Change request to pull request' line (ADR 0011).

Tools are deterministic Python. Agents ask the model for a structured JSON answer and validate
it with pydantic before it becomes an artifact. Model output is data: the patch is only ever
written inside a throw-away copy of the repository, and only to paths the ticket allows.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from magister import StationContext, compose_prompt
from magister.engine import Handler
from magister.structured import complete_structured
from pydantic import BaseModel, Field, ValidationError, field_validator

MAX_FILE_BYTES = 100_000
MAX_FILES_IN_PATCH = 5
SANDBOX_TIMEOUT_S = 20
_SAFE_PATH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]{0,120}$")
_JSON_BLOCK = re.compile(r"```json\s*(\{.*?\})\s*```", re.DOTALL)


# ------------------------------------------------------------------ schemas
class Spec(BaseModel):
    summary: str = Field(max_length=500)
    acceptance_criteria: list[str] = Field(min_length=1, max_length=20)
    files_to_change: list[str] = Field(min_length=1, max_length=MAX_FILES_IN_PATCH)


class FileChange(BaseModel):
    path: str
    content: str = Field(max_length=MAX_FILE_BYTES)

    @field_validator("path")
    @classmethod
    def _safe(cls, v: str) -> str:
        if not _SAFE_PATH.match(v) or ".." in v.split("/"):
            raise ValueError(f"unsafe path {v!r}")
        return v


class Patch(BaseModel):
    changes: list[FileChange] = Field(min_length=1, max_length=MAX_FILES_IN_PATCH)
    rationale: str = Field(max_length=1000)


class ReviewNote(BaseModel):
    verdict: str = Field(pattern="^(looks_good|concerns)$")
    notes: list[str] = Field(max_length=10)


def _parse(model: type[BaseModel]) -> Any:
    def parse(text: str) -> Any:
        m = _JSON_BLOCK.search(text)
        raw = m.group(1) if m else text
        try:
            return model.model_validate(json.loads(raw))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise ValueError(f"invalid {model.__name__}: {exc}") from exc

    return parse


def patch_sha256(changes: list[dict[str, str]]) -> str:
    canon = json.dumps(sorted(changes, key=lambda c: c["path"]), sort_keys=True).encode()
    return hashlib.sha256(canon).hexdigest()


# ------------------------------------------------------------------ workspace
@dataclass(frozen=True)
class Workspace:
    """Where the line reads the repository and where the simulated Bitbucket outbox lives."""

    repo: Path
    outbox: Path


def make_handlers(ws: Workspace) -> dict[str, Handler]:
    def ticket(ctx: StationContext) -> Mapping[str, Any]:
        t = ctx.initial["ticket"]
        allowed = [p for p in t["allowed_paths"] if _SAFE_PATH.match(p)]
        sources = {}
        for p in allowed:
            f = ws.repo / p
            if f.is_file() and f.stat().st_size <= MAX_FILE_BYTES:
                sources[p] = f.read_text(encoding="utf-8")
        return {
            "key": t["key"],
            "title": t["title"],
            "description": t["description"],
            "allowed_paths": allowed,
            "check_command": t["check_command"],
            "sources": sources,
        }

    def spec(ctx: StationContext) -> Mapping[str, Any]:
        tk = ctx.inputs["ticket"]
        prompt = compose_prompt(
            f"Ticket {tk['key']}: {tk['title']}\n{tk['description']}\n"
            f"Files you may change: {tk['allowed_paths']}\n"
            'Answer with ```json {"summary", "acceptance_criteria", "files_to_change"}```',
            feedback="\n".join(ctx.feedback),
        )
        result, _ = complete_structured(
            ctx.llm, system="You write precise specs.", prompt=prompt, parse=_parse(Spec)
        )
        bad = set(result.files_to_change) - set(tk["allowed_paths"])
        if bad:
            raise ValueError(f"spec touches files outside the ticket scope: {sorted(bad)}")
        return dict(result.model_dump())

    def patch(ctx: StationContext) -> Mapping[str, Any]:
        tk, sp = ctx.inputs["ticket"], ctx.inputs["spec"]
        sources = "\n".join(f"--- {p}\n{src}" for p, src in tk["sources"].items())
        prompt = compose_prompt(
            f"Spec: {json.dumps(sp)}\nCurrent sources:\n{sources}\n"
            'Answer with ```json {"changes": [{"path", "content"}], "rationale"}```',
            feedback="\n".join(ctx.feedback),
        )
        result, _ = complete_structured(
            ctx.llm,
            system="You write minimal, correct patches.",
            prompt=prompt,
            parse=_parse(Patch),
        )
        changes = [c.model_dump() for c in result.changes]
        bad = {c["path"] for c in changes} - set(tk["allowed_paths"])
        if bad:
            raise ValueError(f"patch touches files outside the ticket scope: {sorted(bad)}")
        return {"changes": changes, "rationale": result.rationale, "sha256": patch_sha256(changes)}

    def sandbox_test(ctx: StationContext) -> Mapping[str, Any]:
        # A throw-away copy, a stripped environment, a timeout, isolated Python (-I).
        # This is NOT an isolation boundary (ADR 0011): the approved code runs as this user.
        p = ctx.inputs["patch"]
        with tempfile.TemporaryDirectory(prefix="magister-sdlc-") as tmp:
            work = Path(tmp) / "repo"
            shutil.copytree(ws.repo, work)
            for c in p["changes"]:
                target = (work / c["path"]).resolve()
                if not target.is_relative_to(work.resolve()):
                    raise ValueError(f"path escapes the sandbox: {c['path']}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(c["content"], encoding="utf-8")
            script = ctx.initial["ticket"]["check_command"]
            if not _SAFE_PATH.match(script):
                raise ValueError("unsafe check command")
            try:
                proc = subprocess.run(  # noqa: S603 - fixed interpreter, no shell
                    [sys.executable, "-S", script],
                    cwd=work,
                    capture_output=True,
                    text=True,
                    timeout=SANDBOX_TIMEOUT_S,
                    env={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"},
                    check=False,
                )
                code, out = proc.returncode, (proc.stdout + proc.stderr)[-4000:]
            except subprocess.TimeoutExpired:
                code, out = -1, f"timeout after {SANDBOX_TIMEOUT_S}s"
        return {"passed": code == 0, "exit_code": code, "output": out, "patch_sha256": p["sha256"]}

    def review(ctx: StationContext) -> Mapping[str, Any]:
        prompt = compose_prompt(
            f"Spec: {json.dumps(ctx.inputs['spec'])}\n"
            f"Patch: {json.dumps(ctx.inputs['patch']['changes'])}\n"
            f"Checks: {ctx.inputs['sandbox_test']['output']}\n"
            'Answer with ```json {"verdict": "looks_good"|"concerns", "notes": []}```'
        )
        result, _ = complete_structured(
            ctx.llm,
            system="You review code changes. Advisory only.",
            prompt=prompt,
            parse=_parse(ReviewNote),
        )
        return {"advisory": True, **result.model_dump()}

    def change_summary(ctx: StationContext) -> Mapping[str, Any]:
        tk, p, t = ctx.inputs["ticket"], ctx.inputs["patch"], ctx.inputs["sandbox_test"]
        files = []
        for c in p["changes"]:
            before = tk["sources"].get(c["path"], "")
            files.append(
                {
                    "path": c["path"],
                    "lines_before": len(before.splitlines()),
                    "lines_after": len(c["content"].splitlines()),
                    "sha256": hashlib.sha256(c["content"].encode()).hexdigest(),
                }
            )
        return {
            "ticket": tk["key"],
            "target": f"bitbucket:pr from magister/{tk['key'].lower()} to main",
            "files": files,
            "patch_sha256": p["sha256"],
            "checks_passed": t["passed"],
            "checks_exit_code": t["exit_code"],
        }

    def open_pr(ctx: StationContext) -> Mapping[str, Any]:
        tk, p = ctx.inputs["ticket"], ctx.inputs["patch"]
        t, s = ctx.inputs["sandbox_test"], ctx.inputs["change_summary"]
        actual = patch_sha256(p["changes"])
        if not (actual == p["sha256"] == t["patch_sha256"] == s["patch_sha256"]):
            raise ValueError("refused: the patch differs from the one tested and approved")
        if not (t["passed"] and s["checks_passed"]):
            raise ValueError("refused: acceptance checks failed; no PR is opened")
        ws.outbox.mkdir(parents=True, exist_ok=True)
        pr = {
            "title": f"{tk['key']}: {tk['title']}",
            "source_branch": f"magister/{tk['key'].lower()}",
            "destination_branch": "main",
            "description": p["rationale"],
            "changes": p["changes"],
            "patch_sha256": actual,
            "run_id": ctx.run_id,
        }
        out = ws.outbox / f"{tk['key']}.pr.json"
        out.write_text(json.dumps(pr, indent=2), encoding="utf-8")
        return {"pr_file": out.name, "patch_sha256": actual}

    return {
        "sdlc.ticket": ticket,
        "sdlc.spec": spec,
        "sdlc.patch": patch,
        "sdlc.sandbox_test": sandbox_test,
        "sdlc.review": review,
        "sdlc.change_summary": change_summary,
        "sdlc.open_pr": open_pr,
    }
