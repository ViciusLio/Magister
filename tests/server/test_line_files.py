"""YAML lines hosted by the Control Room (ADR 0028, decision 1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from .conftest import MakeServer, toy_lines

pytest.importorskip("fastapi")

from magister.server.app import yaml_lines
from magister.server.config import ConfigError, ServerConfig, load_config

LINE = """
name: greet
version: 1
max_tokens: 300
stations:
  - id: draft
    kind: agent
    handler: builtin.prompt_agent
    prompt:
      instructions: Greet the person in the section "who".
      data: {who: {path: initial.who, max_bytes: 100}}
      output_schema: {type: object, properties: {text: {type: string, maxLength: 200}}}
  - {id: review, kind: gate, reviews: [draft]}
"""
PRINCIPAL = {"id": "x", "role": "manager", "token_sha256": "a" * 64}


def config(tmp_path: Path, *entries: dict[str, object]) -> ServerConfig:
    return ServerConfig.model_validate({"principals": [PRINCIPAL], "line_files": list(entries)})


def test_paths_are_relative_to_the_config_file(tmp_path: Path) -> None:
    (tmp_path / "lines").mkdir()
    (tmp_path / "lines" / "greet.yaml").write_text(LINE, encoding="utf-8")
    (tmp_path / "server.yaml").write_text(
        "principals:\n  - {id: x, role: manager, token_sha256: " + "a" * 64 + "}\n"
        "line_files:\n  - {file: lines/greet.yaml, title: Greetings, initial: {who: Ada}}\n",
        encoding="utf-8",
    )
    loaded = load_config(tmp_path / "server.yaml")
    assert loaded.line_files[0].file == tmp_path / "lines" / "greet.yaml"
    specs = yaml_lines(loaded, set())
    assert sorted(specs) == ["greet", "greet_live"]
    assert specs["greet"].title == "Greetings"


def test_a_key_used_twice_stops_the_server(tmp_path: Path) -> None:
    path = tmp_path / "greet.yaml"
    path.write_text(LINE, encoding="utf-8")
    with pytest.raises(ConfigError, match="line 'greet' is already defined"):
        yaml_lines(config(tmp_path, {"file": path}, {"file": path}), set())
    with pytest.raises(ConfigError, match="already defined"):
        yaml_lines(config(tmp_path, {"file": path}), {"greet"})


def test_a_broken_file_stops_the_server_with_the_reason(tmp_path: Path) -> None:
    path = tmp_path / "greet.yaml"
    path.write_text(LINE.replace("max_tokens: 300\n", ""), encoding="utf-8")
    with pytest.raises(ConfigError, match=r"greet.yaml: station 'draft': a prompt agent needs"):
        yaml_lines(config(tmp_path, {"file": path}), set())


def test_a_yaml_line_runs_in_the_control_room(tmp_path: Path, make_server: MakeServer) -> None:
    path = tmp_path / "greet.yaml"
    path.write_text(LINE, encoding="utf-8")
    specs = yaml_lines(config(tmp_path, {"file": path, "initial": {"who": "Ada"}}), set())
    server = make_server(lines={**toy_lines(), "greet": specs["greet"]})
    run = server.start("greet")
    assert run["status"] == "awaiting_gate" and run["pending_gate"]["gate_id"] == "review"
    res = server.decide(run["id"], "vera", "approve")
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "completed"
    room = server.client.app.state.magister.room  # type: ignore[attr-defined]
    files = room.run(run["id"]).host_data["line_files"]  # saved with the run (ADR 0013)
    assert files["builtins"] == "prompt_agent/1" and files["answers_sha256"] == "generic"
