"""Offline unit tests for scripts/sync_frame_data.py using local HTML/JSON fixtures."""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path

import pytest

from scripts import sync_frame_data as sync


WAVU_CARGO_FIXTURE = {
    "cargoquery": [
        {
            "title": {
                "id": "Leo-1",
                "input": "1",
                "parent": "None",
                "name": "Left Jab",
                "target": "h",
                "startup": "i10",
                "block": "+1",
                "hit": "+8",
                "ch": "None",
                "crush": "None",
                "notes": "Recovers 2f faster on hit or block",
            }
        },
        {
            "title": {
                "id": "Leo-1,2",
                "input": ",2",
                "parent": "Leo-1",
                "name": "He Zi Shou",
                "target": ",h",
                "startup": "i12",
                "block": "-3",
                "hit": "+8",
                "ch": "None",
                "crush": "None",
                "notes": "* Jail from 1st block\n* Combo from 1st hit",
            }
        },
        {
            "title": {
                "id": "Leo-b+1+4",
                "input": "b+1+4",
                "parent": "None",
                "name": "Zuo Zhang",
                "target": "h,l",
                "startup": "i19, i2",
                "block": "-12~-10",
                "hit": "+3",
                "ch": "[[Leo combos#Mini-combos|+14]]",
                "crush": "None",
                "notes": "None",
            }
        },
        {
            "title": {
                "id": "Leo-df+3",
                "input": "df+3",
                "parent": "None",
                "name": "Homing Kick",
                "target": "m",
                "startup": "i17~19",
                "block": "-9~-7",
                "hit": "+6a (-3)",
                "ch": "+27a (-9)",
                "crush": "None",
                "notes": "<div>* Homing\n* Balcony Break</div>",
            }
        },
        {
            "title": {
                "id": "Leo-ws4",
                "input": "ws4",
                "parent": "None",
                "name": "Rising Kick",
                "target": "m",
                "startup": "i11~12",
                "block": "-9~-8",
                "hit": "+2",
                "ch": "None",
                "crush": "None",
                "notes": "Alternate input CD.4",
            }
        },
        {
            "title": {
                "id": "Leo-ws4,1+2",
                "input": ",1+2",
                "parent": "Leo-ws4",
                "name": "Rising Combo",
                "target": ",m",
                "startup": "i25~27",
                "block": "-12~-10",
                "hit": "+4d",
                "ch": "None",
                "crush": "None",
                "notes": "* Heat Engager\n* Shoulder",
            }
        },
        {
            "title": {
                "id": "Leo-ws2",
                "input": "ws2",
                "parent": "None",
                "name": "Rising Upper",
                "target": "m",
                "startup": "i15~16",
                "block": "-13~-12",
                "hit": "[[Leo combos#Staples|+28a (+18)]]",
                "ch": "None",
                "crush": "None",
                "notes": "None",
            }
        },
        {
            "title": {
                "id": "Leo-1+2",
                "input": "1+2",
                "parent": "None",
                "name": "Shuang Zhang",
                "target": "m",
                "startup": "i22",
                "block": "-12",
                "hit": "+11a (+2)",
                "ch": "None",
                "crush": "pc7~21",
                "notes": "* Balcony Break\n* Absorbing attack in power crush state",
            }
        },
        {
            "title": {
                "id": "Leo-b+1+3",
                "input": "b+1+3",
                "parent": "None",
                "name": "Parry",
                "target": "None",
                "startup": "None",
                "block": "None",
                "hit": "None",
                "ch": "None",
                "crush": "ps5~12",
                "notes": "* Parries high and mid punches and kicks",
            }
        },
    ]
}

WAVU_HTML_FIXTURE = """
<div class="movedata hover-bg-grey-03" id="Leo-df+1">
  <div class="movedata-labels">
    <div class="movedata-input-ctn">
      <p><span class="movedata-inputLead"></span><span class="movedata-input">df+1</span></p>
    </div>
  </div>
  <div class="movedata-threat">
    <div class="movedata-target-ctn"><span class="movedata-targetLead"></span><span class="movedata-target">m</span></div>
  </div>
  <div class="movedata-frames">
    <div class="movedata-block">-1~0</div>
    <div class="movedata-hit">+7</div>
    <div class="movedata-ch"></div>
    <div class="movedata-startupRoot"></div>
    <div class="movedata-startup">i13~14</div>
    <div class="movedata-crush"></div>
  </div>
  <div class="movedata-notes"></div>
</div>
<div class="movedata hover-bg-grey-03" id="Leo-1,2">
  <div class="movedata-labels">
    <div class="movedata-input-ctn">
      <p><span class="movedata-inputLead">1</span><span class="movedata-input">,2</span></p>
    </div>
  </div>
  <div class="movedata-threat">
    <div class="movedata-target-ctn"><span class="movedata-targetLead">h</span><span class="movedata-target">,h</span></div>
  </div>
  <div class="movedata-frames">
    <div class="movedata-block">-3</div>
    <div class="movedata-hit">+8</div>
    <div class="movedata-ch"></div>
    <div class="movedata-startupRoot">i10</div>
    <div class="movedata-startup">i12</div>
    <div class="movedata-crush"></div>
  </div>
  <div class="movedata-notes"><ul><li>Jail from 1st block</li></ul></div>
</div>
<div class="movedata hover-bg-grey-03" id="Leo-df+3">
  <div class="movedata-labels">
    <div class="movedata-input-ctn">
      <p><span class="movedata-inputLead"></span><span class="movedata-input">df+3</span></p>
    </div>
  </div>
  <div class="movedata-threat">
    <div class="movedata-target-ctn"><span class="movedata-targetLead"></span><span class="movedata-target">m</span></div>
  </div>
  <div class="movedata-frames">
    <div class="movedata-block">-9~-7</div>
    <div class="movedata-hit"><a href="#combos">+6a (-3)</a></div>
    <div class="movedata-ch">+27a (-9)</div>
    <div class="movedata-startupRoot"></div>
    <div class="movedata-startup">i17~19</div>
    <div class="movedata-crush"></div>
  </div>
  <div class="movedata-notes"><ul><li>Homing</li><li>Balcony Break</li></ul></div>
</div>
"""

TEKKENDOCS_FIXTURE = {
    "characterName": "leo",
    "game": "T8",
    "framesNormal": [
        {
            "id": "Leo-df+3",
            "command": "df+3",
            "hitLevel": "m",
            "startup": "i17~19",
            "block": "-9~-7",
            "hit": "+6a (-3)",
            "counterHit": "+27a (-9)",
            "notes": "* Homing\r\n* Balcony Break",
            "tags": {"hom": "", "bbr": ""},
        },
        {
            "id": "Leo-f,F+2",
            "command": "f,F+2",
            "hitLevel": "m",
            "startup": "i14~15",
            "block": "-9~-8",
            "hit": "+8a",
            "counterHit": "",
            "notes": "* Balcony Break\r\n* 5 chip damage on block",
            "tags": {"bbr": "", "chp": "5"},
        },
        {
            "id": "Leo-1+2",
            "command": "1+2",
            "hitLevel": "m",
            "startup": "i22",
            "block": "-12",
            "hit": "+11a (+2)",
            "counterHit": "",
            "notes": "* Balcony Break",
            "tags": {"bbr": "", "pc": "7~21"},
        },
        {
            "id": "Leo-b+1+3",
            "command": "b+1+3",
            "hitLevel": "",
            "startup": "",
            "block": "",
            "hit": "",
            "counterHit": "",
            "notes": "* Parries high and mid punches and kicks",
            "tags": {"ps": "5~12"},
        },
    ],
}


def test_normalization_and_parsing_helpers() -> None:
    assert sync.normalize_command("f,F+2") == "ff+2"
    assert sync.normalize_command("Leo-ws4,1+2") == "ws4,1+2"
    assert sync.normalize_command("ws+4, 1+2") == "ws4,1+2"
    assert sync.normalize_command("CD.1") == "qcf+1"

    assert sync.parse_first_int("i13~14") == 13
    assert sync.parse_first_int("-12~-10") == -12
    assert sync.parse_first_int("[[Leo combos#Staples|+28a (+18)]]") == 28
    assert sync.parse_first_int("None") is None

    assert sync.parse_hit_level("h,l") == "low"
    assert sync.parse_hit_level("m,m") == "mid"
    assert sync.parse_hit_level("h,h") == "high"
    assert sync.parse_hit_level("None", fallback="") == ""

    assert sync.clean_notes("&lt;div&gt;* Homing\n* [[Stage|Balcony Break]]&lt;/div&gt;") == (
        "Homing; Balcony Break"
    )
    assert sync.parse_wavu_patch_version("| <big>[[Version 3.03.01|3.03.01]]</big>") == "3.03.01"


def test_parse_wavu_cargo_json_parent_chain_and_flags() -> None:
    parsed = sync.parse_wavu_cargo_json(WAVU_CARGO_FIXTURE)

    # Parent chain resolution: Leo-1,2 uses Leo-1's i10 startup, not i12 delay
    assert parsed["1,2"]["startup"] == 10
    assert parsed["1,2"]["hit_level"] == "high"
    assert parsed["1,2"]["on_block"] == -3
    assert parsed["1,2"]["on_hit"] == 8

    # Parent chain resolution: Leo-ws4,1+2 uses ws4's i11 startup
    assert parsed["ws4,1+2"]["startup"] == 11
    assert parsed["ws4,1+2"]["hit_level"] == "mid"
    assert parsed["ws4,1+2"]["on_hit"] == 4

    # Multi-hit h,l resolves to low; CH wiki link resolves to +14
    assert parsed["b+1+4"]["startup"] == 19
    assert parsed["b+1+4"]["hit_level"] == "low"
    assert parsed["b+1+4"]["on_block"] == -12
    assert parsed["b+1+4"]["on_hit"] == 3
    assert parsed["b+1+4"]["on_ch"] == 14

    # Homing and Power Crush detection
    assert parsed["df+3"]["is_homing"] is True
    assert parsed["df+3"]["is_power_crush"] is False
    assert parsed["df+3"]["on_hit_raw"] == "+6a (-3)"
    assert parsed["df+3"]["on_ch_raw"] == "+27a (-9)"
    assert parsed["1+2"]["is_power_crush"] is True
    assert parsed["1+2"]["startup"] == 22

    # Parry startup from ps5~12 and empty hit_level deferred to override default
    assert parsed["b+1+3"]["startup"] == 5
    assert parsed["b+1+3"]["is_evasive"] is True
    assert parsed["b+1+3"]["hit_level"] == ""


def test_parse_wavu_html_fixture() -> None:
    parsed = sync.parse_wavu_html(WAVU_HTML_FIXTURE)

    assert parsed["df+1"]["startup"] == 13
    assert parsed["df+1"]["hit_level"] == "mid"
    assert parsed["df+1"]["on_block"] == -1
    assert parsed["df+1"]["on_hit"] == 7

    assert parsed["1,2"]["startup"] == 10
    assert parsed["1,2"]["hit_level"] == "high"
    assert "Jail from 1st block" in parsed["1,2"]["notes"]

    assert parsed["df+3"]["is_homing"] is True
    assert parsed["df+3"]["on_hit"] == 6
    assert parsed["df+3"]["on_ch"] == 27
    assert parsed["df+3"]["on_hit_raw"] == "+6a (-3)"
    assert parsed["df+3"]["on_ch_raw"] == "+27a (-9)"


def test_parse_tekkendocs_json_fixture() -> None:
    parsed = sync.parse_tekkendocs_json(TEKKENDOCS_FIXTURE)

    assert parsed["df+3"]["is_homing"] is True
    assert parsed["ff+2"]["startup"] == 14
    assert parsed["ff+2"]["on_block"] == -9
    assert parsed["ff+2"]["on_hit"] == 8
    assert parsed["1+2"]["is_power_crush"] is True
    assert parsed["b+1+3"]["startup"] == 5
    assert parsed["b+1+3"]["is_evasive"] is True


def test_merge_moves_and_missing_command_error() -> None:
    source_moves = sync.parse_wavu_cargo_json(WAVU_CARGO_FIXTURE)
    source_moves["1,2"]["tracks_cw_wavu"] = True
    source_moves["1,2"]["tracks_ccw_wavu"] = False
    overrides = [
        {
            "move_id": 101,
            "command": "1,2",
            "name": "원투",
            "stance": "standing",
            "can_punish": True,
            "tracks_cw": False,
            "tracks_ccw": False,
            "weak_to_cw": True,
            "weak_to_ccw": True,
            "execution_difficulty": 1,
        },
        {
            "move_id": 116,
            "command": "b+1+3",
            "name": "반격기",
            "stance": "standing",
            "can_punish": False,
            "default_hit_level": "high",
            "tracks_cw": False,
            "tracks_ccw": False,
            "weak_to_cw": True,
            "weak_to_ccw": True,
            "execution_difficulty": 4,
        },
        {
            "move_id": 118,
            "command": "iws+2",
            "source_command": "ws+2",
            "name": "즉발 기상어퍼",
            "stance": "ws",
            "can_punish": False,
            "tracks_cw": False,
            "tracks_ccw": True,
            "weak_to_cw": True,
            "weak_to_ccw": False,
            "execution_difficulty": 5,
        },
    ]

    merged = sync.merge_moves(source_moves, overrides)
    assert len(merged) == 3
    assert merged[0]["tracking_source"] == "wavu_wiki"
    assert merged[0]["tracks_cw"] is True
    assert merged[0]["can_punish"] is True
    assert merged[1]["hit_level"] == "high"
    assert merged[1]["is_evasive"] is True
    assert merged[1]["tracking_source"] == "manual_override"
    assert merged[2]["command"] == "iws+2"
    assert merged[2]["stance"] == "ws"
    assert merged[2]["startup"] == 15
    assert merged[2]["on_hit"] == 28
    assert merged[2]["on_hit_raw"] == "+28a (+18)"

    with pytest.raises(KeyError):
        sync.merge_moves(
            source_moves,
            [
                {
                    "move_id": 999,
                    "command": "non_existent+9",
                    "name": "없는 기술",
                    "tracks_cw": False,
                    "tracks_ccw": False,
                    "weak_to_cw": True,
                    "weak_to_ccw": True,
                    "execution_difficulty": 1,
                }
            ],
        )


def test_fetch_priority_fallback_and_total_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_wavu(timeout: int = 15):
        raise urllib.error.HTTPError(
            sync.WAVU_MOVELIST_URL, 503, "Service Unavailable", hdrs=None, fp=None
        )

    def ok_tekkendocs(timeout: int = 15):
        return (
            sync.parse_tekkendocs_json(TEKKENDOCS_FIXTURE),
            {
                "source_name": "TekkenDocs",
                "source_url": sync.TEKKENDOCS_API_URL,
                "patch_version": "T8 (TekkenDocs)",
            },
        )

    monkeypatch.setattr(sync, "fetch_wavu_source", fail_wavu)
    monkeypatch.setattr(sync, "fetch_tekkendocs_source", ok_tekkendocs)

    moves, meta = sync.fetch_leo_frame_data()
    assert meta["source_name"] == "TekkenDocs"
    assert "1+2" in moves

    def fail_tekkendocs(timeout: int = 15):
        raise urllib.error.URLError("DNS failure")

    monkeypatch.setattr(sync, "fetch_tekkendocs_source", fail_tekkendocs)
    with pytest.raises(RuntimeError) as exc_info:
        sync.fetch_leo_frame_data()
    assert "Wavu Wiki: HTTP 503" in str(exc_info.value)
    assert "TekkenDocs: URLError" in str(exc_info.value)


def test_sync_leo_moves_offline_end_to_end_and_diff(tmp_path: Path) -> None:
    overrides_file = tmp_path / "overrides.json"
    output_file = tmp_path / "leo_moves.json"
    meta_file = tmp_path / "leo_moves_meta.json"

    overrides = [
        {
            "move_id": 103,
            "command": "b+1+4",
            "name": "좌장",
            "tracks_cw": True,
            "tracks_ccw": False,
            "weak_to_cw": False,
            "weak_to_ccw": True,
            "execution_difficulty": 1,
        },
        {
            "move_id": 115,
            "command": "1+2",
            "name": "쌍장 (파워 크러시)",
            "tracks_cw": True,
            "tracks_ccw": False,
            "weak_to_cw": False,
            "weak_to_ccw": True,
            "execution_difficulty": 1,
        },
    ]
    overrides_file.write_text(json.dumps(overrides, ensure_ascii=False), encoding="utf-8")

    # Seed older manual values to verify diff detection
    old_seed = [
        {
            "move_id": 103,
            "name": "좌장",
            "command": "b+1+4",
            "startup": 19,
            "hit_level": "low",
            "on_block": -13,
            "on_hit": 4,
            "on_ch": 14,
            "is_homing": False,
            "is_power_crush": False,
            "is_evasive": False,
        },
        {
            "move_id": 115,
            "name": "쌍장",
            "command": "1+2",
            "startup": 17,
            "hit_level": "mid",
            "on_block": -12,
            "on_hit": 22,
            "on_ch": 22,
            "is_homing": False,
            "is_power_crush": False,
            "is_evasive": False,
        },
    ]
    output_file.write_text(json.dumps(old_seed, ensure_ascii=False), encoding="utf-8")

    def offline_fetcher():
        return (
            sync.parse_wavu_cargo_json(WAVU_CARGO_FIXTURE),
            {
                "source_name": "Wavu Wiki",
                "source_url": sync.WAVU_MOVELIST_URL,
                "patch_version": "3.03.01",
            },
        )

    merged, meta, diffs = sync.sync_leo_moves(
        overrides_path=overrides_file,
        output_path=output_file,
        meta_path=meta_file,
        fetcher=offline_fetcher,
    )

    assert len(merged) == 2
    assert output_file.exists()
    assert meta_file.exists()

    written_moves = json.loads(output_file.read_text(encoding="utf-8"))
    assert isinstance(written_moves, list)
    assert written_moves[0]["on_block"] == -12
    assert written_moves[1]["is_power_crush"] is True

    written_meta = json.loads(meta_file.read_text(encoding="utf-8"))
    assert written_meta["source_url"] == sync.WAVU_MOVELIST_URL
    assert written_meta["patch_version"] == "3.03.01"
    assert written_meta["fetched_at"] == meta["fetched_at"]

    diff_by_cmd = {d["command"]: d["changes"] for d in diffs}
    assert diff_by_cmd["b+1+4"]["on_block"] == {"old": -13, "new": -12}
    assert diff_by_cmd["b+1+4"]["on_hit"] == {"old": 4, "new": 3}
    assert diff_by_cmd["1+2"]["startup"] == {"old": 17, "new": 22}
    assert diff_by_cmd["1+2"]["is_power_crush"] == {"old": False, "new": True}
