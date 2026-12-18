"""The `request` station: reading a change request from the inbox."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from magister_spec.handlers import MAX_REQUEST_BYTES, parse_request, read_request_file
from magister_spec.schemas import Request


def _jira(**fields: object) -> bytes:
    base: dict[str, object] = {"summary": "Title", "description": "Body"}
    base.update(fields)
    return json.dumps({"key": "ABC-12", "fields": base}).encode()


def test_jira_issue_with_objects_and_labels() -> None:
    data = _jira(issuetype={"name": "Story"}, priority={"name": "High"}, labels=["a", "b"])
    fields = parse_request("ABC-12.json", data)
    assert fields["key"] == "ABC-12" and fields["issue_type"] == "Story"
    assert fields["priority"] == "High" and fields["labels"] == ["a", "b"]


def test_jira_export_with_one_issue() -> None:
    data = json.dumps({"issues": [json.loads(_jira())]}).encode()
    assert parse_request("x.json", data)["title"] == "Title"
    two = json.dumps({"issues": [json.loads(_jira()), json.loads(_jira())]}).encode()
    with pytest.raises(ValueError, match="exactly one issue"):
        parse_request("x.json", two)


def test_atlassian_document_format_is_refused() -> None:
    with pytest.raises(ValueError, match="plain text"):
        parse_request("x.json", _jira(description={"type": "doc", "content": []}))


@pytest.mark.parametrize("data", [b"not json", b"[1, 2]", b'{"key": "A-1"}', b"\xff\xfe"])
def test_malformed_json_is_refused(data: bytes) -> None:
    with pytest.raises(ValueError, match="refused"):
        parse_request("x.json", data)


def test_markdown_key_comes_from_the_file_name() -> None:
    fields = parse_request("PAY-31.md", b"\n# Pay by link\n\nCustomers pay by link.\n")
    assert (fields["key"], fields["title"]) == ("PAY-31", "Pay by link")
    assert fields["description"] == "Customers pay by link."


def test_other_suffixes_are_refused() -> None:
    with pytest.raises(ValueError, match="unsupported"):
        parse_request("x.py", b"print(1)")


def test_an_invalid_key_fails_validation() -> None:
    fields = parse_request("notes.md", b"# t\nd")
    with pytest.raises(ValueError, match="ABC-123"):
        Request.model_validate({**fields, "source_file": "notes.md", "source_sha256": "0" * 64})


def test_control_characters_are_refused() -> None:
    fields = parse_request("AB-1.md", "# t‮\nd".encode())
    with pytest.raises(ValueError, match="invisible"):
        Request.model_validate({**fields, "source_file": "AB-1.md", "source_sha256": "0" * 64})


@pytest.mark.parametrize("name", ["../x.json", "a/b.json", "..", ".hidden", "", 3, None])
def test_only_plain_names_in_the_inbox(tmp_path: Path, name: object) -> None:
    with pytest.raises(ValueError, match="refused"):
        read_request_file(tmp_path, name)


def test_missing_and_oversized_files(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no request file"):
        read_request_file(tmp_path, "AB-1.md")
    (tmp_path / "AB-2.md").write_bytes(b"x" * (MAX_REQUEST_BYTES + 1))
    with pytest.raises(ValueError, match="larger than"):
        read_request_file(tmp_path, "AB-2.md")


def test_links_are_refused(tmp_path: Path) -> None:
    target = tmp_path / "secret.txt"
    target.write_text("secret")
    try:
        os.symlink(target, tmp_path / "AB-3.md")
    except (OSError, NotImplementedError):
        pytest.skip("this platform or user cannot create symbolic links")
    with pytest.raises(ValueError, match="link"):
        read_request_file(tmp_path, "AB-3.md")
