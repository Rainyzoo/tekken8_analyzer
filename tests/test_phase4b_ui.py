"""Phase 4-B tests: local web GUI server, static path security, API TTL caches, and cli.py ui."""

from __future__ import annotations

from contextlib import closing, contextmanager
import http.client
import json
from pathlib import Path
import subprocess
import sys
import threading
import urllib.request

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import cli  # noqa: E402
from db.database import init_db, upsert_online_match  # noqa: E402
from ui.server import create_server  # noqa: E402


@contextmanager
def running_ui_server(**kwargs):
    server = create_server(host="127.0.0.1", port=0, **kwargs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield host, port, server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def _get_json(host: str, port: int, path: str) -> tuple[int, dict]:
    with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _post_json(host: str, port: int, path: str, body: dict) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"http://{host}:{port}{path}",
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _raw_get(host: str, port: int, raw_path: str) -> tuple[int, str, bytes]:
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.request("GET", raw_path)
        resp = conn.getresponse()
        return resp.status, resp.getheader("Content-Type", ""), resp.read()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. Static Assets & Path Traversal Security Tests
# ---------------------------------------------------------------------------


def test_ui_static_files_and_path_traversal_blocked(tmp_path: Path) -> None:
    db_file = tmp_path / "missing.db"
    with running_ui_server(db_path=str(db_file), fight_id="3NJA-AGe2-fn68") as (host, port, _):
        st_root, ct_root, body_root = _raw_get(host, port, "/")
        assert st_root == 200
        assert "text/html" in ct_root
        html_text = body_root.decode("utf-8")
        assert "Tekken 8 Leo Lab" in html_text
        assert "/static/app.js" in html_text

        st_js, ct_js, body_js = _raw_get(host, port, "/static/app.js")
        assert st_js == 200
        assert "javascript" in ct_js
        assert b"initHealthAndQuickOpponents" in body_js

        st_css, ct_css, body_css = _raw_get(host, port, "/static/styles.css")
        assert st_css == 200
        assert "text/css" in ct_css
        assert b"--accent-gold" in body_css

        # Block raw and encoded traversal attempts
        for malicious in (
            "/static/../../data/schema.sql",
            "/static/%2e%2e/server.py",
            "/static/..%5cserver.py",
        ):
            st_bad, _, _ = _raw_get(host, port, malicious)
            assert st_bad in (403, 404)

        st_health, health = _get_json(host, port, "/api/health")
        assert st_health == 200
        assert health["status"] == "ok"
        assert health["fight_id"] == "3NJA-AGe2-fn68"


# ---------------------------------------------------------------------------
# 2. /api/prep & /api/video TTL Cache and Fallback Tests
# ---------------------------------------------------------------------------


def test_api_prep_ttl_cache_limit_zero_and_video_endpoint(tmp_path: Path) -> None:
    calls = {"opp": 0, "video": 0}

    def fake_fetch_opp(character: str, timeout: int = 15):
        calls["opp"] += 1
        return cli._build_demo_prep_moves(character)

    def fake_fetch_video(slug: str, command: str, timeout: int = 10):
        calls["video"] += 1
        if command == "1,1,2":
            return "https://cdn.example.test/heihachi/1,1,2.mp4?token=demo"
        if command == "uf+1":
            return "https://cdn.example.test/heihachi/uf+1.mp4?token=demo"
        if command == "fail_exc":
            raise RuntimeError("Upstream 502")
        return None

    with running_ui_server(
        db_path=str(tmp_path / "no.db"),
        fetch_opponent_fn=fake_fetch_opp,
        fetch_video_fn=fake_fetch_video,
    ) as (host, port, _):
        # First call with limit=1
        st1, prep1 = _get_json(host, port, "/api/prep?opp=Heihachi&limit=1")
        assert st1 == 200
        assert prep1["ok"] is True
        assert prep1["cached"] is False
        assert calls["opp"] == 1
        assert len(prep1["categories"]["heat_engager"]) == 1
        assert prep1["meta"]["okizeme_available"] is True
        assert prep1["meta"]["match_rate"] > 80.0

        row = prep1["categories"]["heat_engager"][0]
        for expected_key in (
            "command",
            "name",
            "ko_hit_level",
            "startup",
            "block",
            "hit",
            "visual_cues",
            "leo_response",
            "video_url",
            "okizeme_command",
            "wavu_url",
            "is_okizeme_matched",
        ):
            assert expected_key in row

        # Second call with limit=0 (unlimited) hits TTL cache -> no second fetch!
        st2, prep2 = _get_json(host, port, "/api/prep?opp=Heihachi&limit=0")
        assert st2 == 200
        assert prep2["cached"] is True
        assert prep2["limit"] == 0
        assert calls["opp"] == 1
        assert len(prep2["categories"]["heat_engager"]) == 3

        # Forced refresh=1 bypasses cache
        st3, prep3 = _get_json(host, port, "/api/prep?opp=Heihachi&limit=5&refresh=1")
        assert st3 == 200
        assert prep3["cached"] is False
        assert calls["opp"] == 2

        # /api/video success + TTL cache
        stv1, vid1 = _get_json(host, port, "/api/video?slug=heihachi&command=1,1,2")
        assert stv1 == 200
        assert vid1["ok"] is True
        assert vid1["cached"] is False
        assert vid1["presignedUrl"].startswith("https://cdn.example.test/")
        assert calls["video"] == 1

        stv2, vid2 = _get_json(host, port, "/api/video?slug=heihachi&command=1,1,2")
        assert stv2 == 200
        assert vid2["ok"] is True
        assert vid2["cached"] is True
        assert calls["video"] == 1

        # Unescaped '+' in query ('uf+1' -> 'uf 1' -> retried as 'uf+1')
        stv_plus, vid_plus = _get_json(host, port, "/api/video?slug=heihachi&command=uf+1")
        assert stv_plus == 200
        assert vid_plus["ok"] is True
        assert vid_plus["command"] == "uf+1"

        # Failure / missing returns fallback URL gracefully
        stv_fail, vid_fail = _get_json(host, port, "/api/video?slug=heihachi&command=qcf%2B2")
        assert stv_fail == 200
        assert vid_fail["ok"] is False
        assert vid_fail["fallback_url"] == "https://okizeme.gg/database/heihachi/qcf+2"

        stv_exc, vid_exc = _get_json(host, port, "/api/video?slug=heihachi&command=fail_exc")
        assert stv_exc == 200
        assert vid_exc["ok"] is False
        assert "Upstream 502" in vid_exc["error"]


# ---------------------------------------------------------------------------
# 3. /api/matchups, /api/sync-wank, /api/leo-cheatsheet & /api/replay-demo
# ---------------------------------------------------------------------------


def test_api_matchups_sync_cheatsheet_and_replay_demo(tmp_path: Path) -> None:
    db_path = tmp_path / "wank_test.db"

    def fake_fetch_history(fight_id: str) -> dict:
        return {
            "fight_id": "3NJAAGe2fn68",
            "player_name": "LeoLabPlayer",
            "platform": "psn",
            "source_url": "https://wank.wavu.wiki/player/3NJAAGe2fn68",
            "ratings": [{"char": "Leo", "mu": 1515.0, "sigma_sq": 1200.0, "games": 4}],
            "matches": [
                {
                    "battle_id": "b1",
                    "fight_id": "3NJAAGe2fn68",
                    "played_at": "2026-12-01T10:00:00Z",
                    "p1_char": "Leo",
                    "p2_char": "Heihachi",
                    "p2_fight_id": "H1",
                    "p2_name": "HeiMain",
                    "p1_rounds": 1,
                    "p2_rounds": 3,
                    "result": "loss",
                    "p1_rating_before": 1500.0,
                    "p1_rating_delta": -10.0,
                    "p2_rating_before": 1500.0,
                },
                {
                    "battle_id": "b2",
                    "fight_id": "3NJAAGe2fn68",
                    "played_at": "2026-12-01T10:05:00Z",
                    "p1_char": "Leo",
                    "p2_char": "Heihachi",
                    "p2_fight_id": "H1",
                    "p2_name": "HeiMain",
                    "p1_rounds": 0,
                    "p2_rounds": 3,
                    "result": "loss",
                    # +1 rounding drift compared to 1500 - 10 = 1490
                    "p1_rating_before": 1491.0,
                    "p1_rating_delta": -9.0,
                    "p2_rating_before": 1510.0,
                },
                {
                    "battle_id": "b3",
                    "fight_id": "3NJAAGe2fn68",
                    "played_at": "2026-12-01T10:10:00Z",
                    "p1_char": "Leo",
                    "p2_char": "Heihachi",
                    "p2_fight_id": "H1",
                    "p2_name": "HeiMain",
                    "p1_rounds": 3,
                    "p2_rounds": 2,
                    "result": "win",
                    "p1_rating_before": 1482.0,
                    "p1_rating_delta": 33.0,
                    "p2_rating_before": 1520.0,
                },
            ],
        }

    with running_ui_server(
        db_path=str(db_path),
        fight_id="3NJA-AGe2-fn68",
        fetch_history_fn=fake_fetch_history,
    ) as (host, port, _):
        # Before DB exists -> returns has_data=False and does NOT create db_path
        st_empty, mu_empty = _get_json(host, port, "/api/matchups?char=Leo")
        assert st_empty == 200
        assert mu_empty["has_data"] is False
        assert not db_path.exists()

        # POST /api/sync-wank populates SQLite and returns summary
        st_sync, sync_resp = _post_json(
            host,
            port,
            "/api/sync-wank",
            {"fight_id": "3NJA-AGe2-fn68", "char": "Leo"},
        )
        assert st_sync == 200
        assert sync_resp["ok"] is True
        assert sync_resp["fetched_games"] == 3
        assert db_path.exists()

        # /api/matchups now reads persisted SQLite records
        st_mu, mu = _get_json(host, port, "/api/matchups?fight_id=3NJA-AGe2-fn68&char=Leo")
        assert st_mu == 200
        assert mu["has_data"] is True
        summary = mu["summary"]
        # start=1500.0, end=1482+33=1515.0 -> actual_rating_change=+15.0 (not delta sum +14.0)
        assert summary["rating_summary"]["actual_rating_change"] == pytest.approx(15.0)
        assert summary["rating_summary"]["reported_delta_sum"] == pytest.approx(14.0)
        assert summary["weakest_matchups"][0]["p2_char"] == "Heihachi"
        assert summary["clutch_stats"]["wins"] == 1

        # /api/leo-cheatsheet
        st_cs, cs = _get_json(host, port, "/api/leo-cheatsheet")
        assert st_cs == 200
        assert cs["total_moves"] >= 24
        assert len(cs["standing_punishers"]) >= 5
        assert len(cs["ws_punishers"]) >= 3
        assert "remarks" in cs["moves"][0]
        assert "bucket" in cs["moves"][0]

        # /api/replay-demo
        st_rd, rd = _get_json(host, port, "/api/replay-demo")
        assert st_rd == 200
        assert rd["is_demo"] is True
        assert "PC판 메모리 로거" in rd["banner_message"]
        assert rd["overview"]["match_count"] == 6
        assert rd["punish_analysis"]["pushback_safe_excluded_count"] == 1
        assert len(rd["advantage_ev"]) >= 1
        assert len(rd["adaptation"]["rows"]) >= 1
        assert rd["counter_adjustment"]["strategy"] == "anti_step_cw"


# ---------------------------------------------------------------------------
# 4. CLI ui Subcommand Help Check
# ---------------------------------------------------------------------------


def test_cli_ui_help() -> None:
    proc = subprocess.run(
        [sys.executable, "cli.py", "ui", "--help"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    for flag in ("--host", "--port", "--db", "--fight-id", "--no-open"):
        assert flag in proc.stdout
