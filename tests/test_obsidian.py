import pytest

from collectors.obsidian import ObsidianSource, parse_note

NOTE = """---
id: TCK-106
title: "Rate limit API troppo basso per partner"
status: open
priority: high
assignee: Luca
app: API Gateway
created: 2026-10-22
tags: [api, partner]
---
# TCK-106 — Rate limit API troppo basso per partner

## Descrizione
Partner riceve 429 durante sync notturno.
"""


def vault(tmp_path, notes):
    for rel, text in notes.items():
        p = tmp_path / "Tickets" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return str(tmp_path)


def test_note_becomes_ticket_with_metadata_in_body(tmp_path):
    [t] = ObsidianSource(vault(tmp_path, {"TCK-106.md": NOTE})).fetch()
    assert (t.source, t.ext_id, t.title, t.product) == (
        "obsidian", "TCK-106", "Rate limit API troppo basso per partner", "API Gateway")
    assert t.body.startswith("Status: open\nPriority: high\nApp: API Gateway\nAssignee: Luca\nTags: api, partner\n"
                             "Created: 2026-10-22\n\n## Descrizione")
    assert "# TCK-106" not in t.body


def test_closed_hidden_and_plain_notes_handled(tmp_path):
    root = vault(tmp_path, {
        "closed.md": "---\nid: X1\nstatus: Closed\n---\nfatto",
        "sub/Stampante rotta.md": "La stampante non stampa.",
        ".trash/old.md": "---\nid: OLD\n---\nvecchio",
        "broken.md": "---\nid: [unclosed\n---\ntesto",
    })
    tickets = {t.ext_id: t for t in ObsidianSource(root).fetch()}
    assert set(tickets) == {"Stampante rotta", "broken"}
    assert tickets["Stampante rotta"].body == "La stampante non stampa."
    assert tickets["Stampante rotta"].product is None


def test_skip_status_configurable(tmp_path):
    root = vault(tmp_path, {"a.md": "---\nstatus: closed\n---\nx", "b.md": "---\nstatus: backlog\n---\ny"})
    assert [t.ext_id for t in ObsidianSource(root, skip_status=("backlog",)).fetch()] == ["a"]


def test_missing_folder_is_an_error_not_zero_tickets(tmp_path):
    with pytest.raises(FileNotFoundError):
        ObsidianSource(str(tmp_path), folder="Nope").fetch()


def test_parse_note_without_frontmatter():
    assert parse_note("# Titolo\ntesto") == ({}, "# Titolo\ntesto")
