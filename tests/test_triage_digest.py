from agents.triage import digest
from orchestrator.telegram import chunks


def row(i, priority, title="T", auto="yes", summary="s"):
    return {"id": i, "title": title, "triage": {"priority": priority, "automatable": auto, "repo": "portale",
                                                "category": "bug", "size": "S", "summary": summary}}


def test_digest_groups_by_priority_and_escapes():
    out = digest([row(1, "P3"), row(2, "P1", title="a <b> & c", auto="no")])
    assert out.index("P1 · Urgent") < out.index("P3 · Normal")
    assert "a &lt;b&gt; &amp; c" in out
    assert "🤖 1 plan coming · 👤 1 need you" in out


def test_digest_truncates_long_titles():
    out = digest([row(1, "P2", title="x" * 200)])
    assert "x" * 70 not in out and "…" in out


def test_digest_lines_are_self_contained_html_for_chunking():
    out = digest([row(i, "P2", summary="y" * 250) for i in range(60)])
    for part in chunks(out):
        assert part.count("<b>") == part.count("</b>") and part.count("<i>") == part.count("</i>")
