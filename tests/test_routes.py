"""Tests for Flask routes."""

from unittest.mock import patch

from claudio.parsers import parse_session


def test_index_lists_sessions(client, sample_jsonl):
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"

    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/")

    assert resp.status_code == 200
    assert b"Fix the login bug" in resp.data


def test_session_view_invalid_id(client):
    resp = client.get("/session/does-not-exist")
    assert resp.status_code == 400


def test_session_view_not_found(client):
    resp = client.get("/session/ffffffff-ffff-ffff-ffff-ffffffffffff")
    assert resp.status_code == 404


def test_session_view_renders(client, sample_jsonl, tmp_path, monkeypatch):
    """Patch PROJECTS_DIR so the route can find the fixture session."""
    import claudio.parsers as parsers_module

    monkeypatch.setattr(parsers_module, "PROJECTS_DIR", sample_jsonl.parent.parent)
    resp = client.get("/session/aaaabbbb-0000-0000-0000-000000000001")
    assert resp.status_code == 200
    assert b"Fix the login bug" in resp.data
    assert b"Can you fix the login bug?" in resp.data


def test_index_session_title_precomputed(client, sample_jsonl):
    """Route must set s['title'] before passing sessions to the template."""
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    assert "title" not in session  # not set by parser

    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/")

    assert resp.status_code == 200
    assert "title" in session  # route must have set it
    assert session["title"] == "Fix the login bug."


def test_session_cards_are_links(client, sample_jsonl):
    """Session cards must be <a> elements, not <div onclick>, for keyboard/a11y."""
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"

    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/")

    html = resp.data.decode()
    assert 'onclick="location.href' not in html
    assert '<a class="session-card"' in html
    assert 'href="/session/' in html


# ---------------------------------------------------------------------------
# /memory route
# ---------------------------------------------------------------------------


def test_memory_route_invalid_slug(client):
    # Slug with spaces/special chars: Flask won't route slashes but other chars reach the guard
    resp = client.get("/memory/has spaces")
    assert resp.status_code in (400, 404)  # Flask may 404 before slug guard fires


def test_memory_route_invalid_slug_chars(client):
    # Slug with angle bracket: must be rejected by the _SLUG_RE guard
    resp = client.get("/memory/bad%3Cslug%3E")
    assert resp.status_code == 400


def test_memory_route_invalid_slug_all_dashes(client):
    # All-dash slug passes character set but has no alphanumeric: must be rejected
    resp = client.get("/memory/---")
    assert resp.status_code == 400


def test_memory_route_not_found(client):
    with patch(
        "claudio.app.load_project_memory", return_value={"count": 0, "index": None, "files": []}
    ):
        resp = client.get("/memory/some-valid-slug")
    assert resp.status_code == 404


def test_memory_route_renders(client):
    memory = {
        "count": 1,
        "index": "# Memory Index",
        "files": [
            {
                "filename": "user_profile.md",
                "name": "User Profile",
                "description": "Who the user is",
                "type": "user",
                "body": "Senior engineer, prefers Python.",
            }
        ],
    }
    with patch("claudio.app.load_project_memory", return_value=memory):
        resp = client.get("/memory/some-valid-slug")
    assert resp.status_code == 200
    assert b"User Profile" in resp.data
    assert b"Senior engineer" in resp.data


# ---------------------------------------------------------------------------
# /session: additional branches
# ---------------------------------------------------------------------------


def test_session_view_with_pr_link(client, sample_jsonl, monkeypatch):
    import claudio.parsers as parsers_module

    monkeypatch.setattr(parsers_module, "PROJECTS_DIR", sample_jsonl.parent.parent)
    original = parse_session(sample_jsonl)
    original["pr_link"] = "https://github.com/org/repo/pull/42"
    with patch("claudio.app.parse_session", return_value=original):
        resp = client.get("/session/aaaabbbb-0000-0000-0000-000000000001")
    assert resp.status_code == 200
    assert b"github.com/org/repo/pull/42" in resp.data


def test_session_view_cost_unknown_rendered(client, sample_jsonl, monkeypatch):
    import claudio.parsers as parsers_module

    monkeypatch.setattr(parsers_module, "PROJECTS_DIR", sample_jsonl.parent.parent)
    original = parse_session(sample_jsonl)
    original["cost_unknown"] = True
    original["cost_usd"] = None
    with patch("claudio.app.parse_session", return_value=original):
        resp = client.get("/session/aaaabbbb-0000-0000-0000-000000000001")
    assert resp.status_code == 200
    assert b"unknown model" in resp.data


def test_session_view_sidechain_not_in_transcript(client, tmp_path, monkeypatch):
    import claudio.parsers as parsers_module

    proj_dir = tmp_path / "projects" / "-Users-test-myproject"
    proj_dir.mkdir(parents=True)
    session_id = "cccccccc-0000-0000-0000-000000000001"
    jf = proj_dir / f"{session_id}.jsonl"
    jf.write_text(
        '{"type":"user","isSidechain":false,"message":{"role":"user","content":[{"type":"text","text":"normal msg"}]},'
        '"timestamp":"2026-01-01T10:00:00.000Z","cwd":"/Users/test/myproject"}\n'
        '{"type":"user","isSidechain":true,"message":{"role":"user","content":[{"type":"text","text":"SIDECHAIN SECRET"}]},'
        '"timestamp":"2026-01-01T10:00:01.000Z"}\n'
    )
    monkeypatch.setattr(parsers_module, "PROJECTS_DIR", tmp_path / "projects")
    resp = client.get(f"/session/{session_id}")
    assert resp.status_code == 200
    assert b"normal msg" in resp.data
    assert b"SIDECHAIN SECRET" not in resp.data


def test_session_view_with_compaction(client, tmp_path, monkeypatch):
    import claudio.parsers as parsers_module

    proj_dir = tmp_path / "projects" / "-Users-test-myproject"
    proj_dir.mkdir(parents=True)
    session_id = "dddddddd-0000-0000-0000-000000000001"
    jf = proj_dir / f"{session_id}.jsonl"
    jf.write_text(
        '{"type":"system","subtype":"compact_boundary","content":"Conversation compacted","timestamp":"2026-01-01T10:00:00.000Z"}\n'
        '{"type":"user","isSidechain":false,"message":{"role":"user","content":[{"type":"text","text":"hi"}]},'
        '"timestamp":"2026-01-01T10:00:01.000Z","cwd":"/Users/test/myproject"}\n'
    )
    monkeypatch.setattr(parsers_module, "PROJECTS_DIR", tmp_path / "projects")
    resp = client.get(f"/session/{session_id}")
    assert resp.status_code == 200
    assert b"compacted 1" in resp.data


# ---------------------------------------------------------------------------
# /stats route
# ---------------------------------------------------------------------------


def test_stats_empty_sessions(client):
    with patch("claudio.app.load_all_sessions", return_value=([], [])):
        resp = client.get("/stats")
    assert b"No session data" in resp.data


def test_stats_contains_chart_canvases(client, sample_jsonl):
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/stats")
    assert resp.status_code == 200
    html = resp.data.decode()
    assert "projectChart" in html
    assert "costChart" in html


def test_stats_payload_keys(client, sample_jsonl):
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/stats")
    html = resp.data.decode()
    assert "sessions_raw" in html
    assert "top_by_cost" in html
    assert "by_project" in html


def test_stats_nav_button_present(client):
    with patch("claudio.app.load_all_sessions", return_value=([], [])):
        resp = client.get("/")
    assert b"stats-btn" in resp.data
    assert b"/stats" in resp.data


def test_stats_date_filter_limits_sessions(client, sample_jsonl):
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        # Filter to a future range; session started 2026-01-01, so nothing should appear
        resp = client.get("/stats?from=2030-01-01&to=2030-12-31")
    assert resp.status_code == 200
    assert b"No session data" in resp.data


def test_stats_date_filter_shows_sessions_in_range(client, sample_jsonl):
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/stats?from=2025-01-01&to=2030-12-31")
    assert resp.status_code == 200
    assert b"No session data for this period." not in resp.data


def test_stats_date_filter_invalid_ignored(client, sample_jsonl):
    # Invalid date strings must be silently discarded; session should still appear unfiltered
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/stats?from=not-a-date&to=also-bad")
    assert resp.status_code == 200
    assert b"No session data for this period." not in resp.data


def test_stats_date_filter_inverted_range_swapped(client, sample_jsonl):
    """from > to should be silently swapped so the filter still matches."""
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        # Session is from 2026-01-01; supply inverted range that covers it after swapping
        resp = client.get("/stats?from=2030-12-31&to=2025-01-01")
    assert resp.status_code == 200
    # After swap: from=2025-01-01, to=2030-12-31 -- session is within range
    assert b"No session data for this period." not in resp.data


def test_stats_has_date_picker(client):
    with patch("claudio.app.load_all_sessions", return_value=([], [])):
        resp = client.get("/stats")
    html = resp.data.decode()
    assert 'type="date"' in html
    assert 'id="applyBtn"' in html


def test_stats_date_picker_prefilled(client):
    with patch("claudio.app.load_all_sessions", return_value=([], [])):
        resp = client.get("/stats?from=2026-01-01&to=2026-03-31")
    html = resp.data.decode()
    assert "2026-01-01" in html
    assert "2026-03-31" in html


def test_stats_heatmap_present_with_sessions(client, sample_jsonl):
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/stats")
    html = resp.data.decode()
    assert "heatmapChart" in html
    assert "Activity heatmap" in html


def test_stats_heatmap_absent_when_no_sessions(client):
    with patch("claudio.app.load_all_sessions", return_value=([], [])):
        resp = client.get("/stats")
    assert b"heatmapChart" not in resp.data


def test_stats_cumulative_chart_present(client, sample_jsonl):
    """Cumulative cost chart must appear when sessions exist."""
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/stats")
    assert b"cumulativeCostChart" in resp.data


def test_stats_cumulative_chart_absent_when_no_sessions(client):
    """Cumulative cost chart must not render when there are no sessions."""
    with patch("claudio.app.load_all_sessions", return_value=([], [])):
        resp = client.get("/stats")
    assert b"cumulativeCostChart" not in resp.data


def test_stats_shows_avg_cost_and_messages(client, sample_jsonl):
    # Verifies computed values appear in the page, not just that the labels exist
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/stats")
    html = resp.data.decode()
    # sample session: cost=$0.00315 (renders as $0.0032), message_count=5
    assert "$0.0032" in html
    assert ">5<" in html


# ---------------------------------------------------------------------------
# Phase 2: graceful degradation
# ---------------------------------------------------------------------------

_FAILURE = {
    "path": "/Users/test/.claude/projects/-Users-test-myproject/bad.jsonl",
    "filename": "bad.jsonl",
    "project_slug": "-Users-test-myproject",
    "error": "corrupt file",
}


def test_stats_failure_asterisk_on_session_count(client, sample_jsonl):
    """Asterisk must appear next to session count when there are parse failures."""
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [_FAILURE])):
        resp = client.get("/stats")
    html = resp.data.decode()
    assert ">1*<" in html


def test_stats_failure_chart_note(client, sample_jsonl):
    """'Based on N of M sessions' note must appear below charts when failures > 0."""
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [_FAILURE])):
        resp = client.get("/stats")
    assert b"Based on 1 of 2 sessions" in resp.data


def test_stats_no_asterisk_when_no_failures(client, sample_jsonl):
    """No asterisk must appear when all sessions parsed successfully."""
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/stats")
    html = resp.data.decode()
    assert ">1*<" not in html
    assert b"could not be parsed" not in resp.data


def test_index_failure_rows_rendered(client, sample_jsonl):
    """Parse error rows must appear on the index when failures are present."""
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [_FAILURE])):
        resp = client.get("/")
    assert b"bad.jsonl" in resp.data
    assert b"parse error" in resp.data


def test_index_no_failure_section_when_clean(client, sample_jsonl):
    """No parse error section must appear when all sessions parsed successfully."""
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["title"] = "Fix the login bug."
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/")
    assert b"parse error" not in resp.data


def test_session_view_serves_gzipped_session(client, tmp_path, monkeypatch):
    """An archive-only (cold, gzipped) session is found and rendered."""
    import gzip

    import claudio.parsers as parsers_module

    store = tmp_path / "store"
    proj = store / "-Users-test-myproject"
    proj.mkdir(parents=True)
    sid = "ffffffff-0000-0000-0000-000000000009"
    with gzip.open(proj / f"{sid}.jsonl.gz", "wt", encoding="utf-8") as fh:
        fh.write(
            '{"type":"user","message":{"role":"user","content":'
            '[{"type":"text","text":"cold session transcript"}]},'
            '"timestamp":"2026-01-01T10:00:00.000Z"}\n'
        )
    monkeypatch.setattr(parsers_module, "STORE_PROJECTS_DIR", store)

    resp = client.get(f"/session/{sid}")
    assert resp.status_code == 200
    assert b"cold session transcript" in resp.data


def test_index_shows_archive_only_badge(client, sample_jsonl):
    session = parse_session(sample_jsonl)
    session["project_slug"] = "-Users-test-myproject"
    session["archive_only"] = True
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/")
    assert b"badge-archive" in resp.data
    assert b">archived<" in resp.data


def test_session_view_shows_archive_badge(client, sample_jsonl, monkeypatch):
    import claudio.parsers as parsers_module

    monkeypatch.setattr(parsers_module, "PROJECTS_DIR", sample_jsonl.parent.parent)
    with patch("claudio.app.is_archive_only", return_value=True):
        resp = client.get("/session/aaaabbbb-0000-0000-0000-000000000001")
    assert b"badge-archive" in resp.data


# ---------------------------------------------------------------------------
# /search route (full-text search inside chats)
# ---------------------------------------------------------------------------


def _search_session(sid, messages, **extra):
    s = {
        "session_id": sid,
        "project_slug": "-Users-test-myproject",
        "cwd": "/Users/test/myproject",
        "messages": [{"role": r, "text": t} for r, t in messages],
        "message_count": len(messages),
        "compact_title": None,
        "ai_title": None,
    }
    s.update(extra)
    return s


def test_search_no_query_shows_prompt(client):
    resp = client.get("/search")
    assert resp.status_code == 200
    assert b"Enter a search term" in resp.data


def test_search_returns_matches_with_highlight_and_count(client):
    session = _search_session(
        "aaaabbbb-0000-0000-0000-000000000001",
        [("user", "fix the login bug"), ("assistant", "login patched")],
    )
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/search?q=login")
    assert resp.status_code == 200
    html = resp.data.decode()
    assert "<mark>login</mark>" in html
    assert "2 hits" in html  # two occurrences across the session


def test_search_too_short_query_skips_scan(client):
    # A 1-2 char query must short-circuit before load_all_sessions runs.
    with patch("claudio.app.load_all_sessions") as loader:
        resp = client.get("/search?q=ab")
    assert resp.status_code == 200
    assert b"at least 3 characters" in resp.data
    loader.assert_not_called()


def test_search_three_char_query_is_searched(client):
    session = _search_session("aaaabbbb-0000-0000-0000-000000000004", [("user", "cat nap")])
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/search?q=cat")
    assert resp.status_code == 200
    assert b"<mark>cat</mark>" in resp.data
    assert b"at least 3 characters" not in resp.data


def test_search_no_match_shows_empty_message(client):
    session = _search_session("aaaabbbb-0000-0000-0000-000000000002", [("user", "hello world")])
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/search?q=nonexistentterm")
    assert resp.status_code == 200
    assert b"No chats matched" in resp.data


def test_search_escapes_html_in_snippet(client):
    # A transcript containing markup must render escaped, never as live HTML.
    session = _search_session(
        "aaaabbbb-0000-0000-0000-000000000003",
        [("user", "say <script>alert(1)</script> now")],
    )
    with patch("claudio.app.load_all_sessions", return_value=([session], [])):
        resp = client.get("/search?q=alert")
    html = resp.data.decode()
    assert "&lt;script&gt;" in html  # the payload is escaped in the snippet
    assert "<script>alert" not in html  # and never injected raw


def test_index_search_box_posts_to_search(client):
    with patch("claudio.app.load_all_sessions", return_value=([], [])):
        resp = client.get("/")
    assert b'action="/search"' in resp.data
