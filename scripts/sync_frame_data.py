"""Sync Tekken 8 Leo frame data from reliable external sources (Wavu Wiki / TekkenDocs).

Source priority:
1. Wavu Wiki (Cargo API -> HTML movelist fallback)
2. TekkenDocs API

Fails explicitly without fabricating data if both sources fail.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

WAVU_MOVELIST_URL = "https://wavu.wiki/t/Leo_movelist"
WAVU_API_URL = "https://wavu.wiki/w/api.php"
TEKKENDOCS_API_URL = "https://tekkendocs.com/api/t8/leo/framedata"
TEKKENDOCS_PAGE_URL = "https://tekkendocs.com/t8/leo"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OVERRIDES_PATH = PROJECT_ROOT / "data" / "leo_tactical_overrides.json"
DEFAULT_OUTPUT_PATH = PROJECT_ROOT / "data" / "leo_moves.json"
DEFAULT_META_PATH = PROJECT_ROOT / "data" / "leo_moves_meta.json"

WAVU_TRACKING_THRESHOLD = 11

TRACKED_DIFF_FIELDS = (
    "startup",
    "hit_level",
    "first_hit_level",
    "parent_command",
    "max_reach",
    "reach_source",
    "on_block",
    "on_hit",
    "on_ch",
    "on_hit_raw",
    "on_ch_raw",
    "damage",
    "stance",
    "can_punish",
    "is_homing",
    "is_power_crush",
    "is_evasive",
    "is_evasive_or_parry",
    "tracks_cw",
    "tracks_ccw",
    "tracking_source",
)


def _non_null(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text == "None" else text


def normalize_command(cmd: str) -> str:
    """Normalize Tekken move notation for matching across Wavu Wiki, TekkenDocs, and local data."""
    text = cmd.strip().lower()
    if text.startswith("leo-"):
        text = text[4:]
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"(^|[.\s])f,f\+", r"\1ff+", text)
    text = text.replace("ws+", "ws")
    text = text.replace("cd.", "qcf+")
    return text


def clean_notes(raw_notes: str | None) -> str:
    """Convert raw MediaWiki/HTML move notes into a clean single-line semicolon-separated string."""
    text = _non_null(raw_notes)
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"<(?:br|li|/li|/p|/div)\b[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\[\[[^|\]]+\|([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"\[\[([^\]]+)\]\]", r"\1", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    lines: list[str] = []
    for raw_line in text.split("\n"):
        cleaned = raw_line.strip().lstrip("*").strip()
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if cleaned:
            lines.append(cleaned)
    return "; ".join(lines)


def clean_frame_raw(text: str | None) -> str:
    """Preserve raw frame advantage annotation (e.g. '+6a (-3)') without wiki link markup."""
    cleaned = _non_null(text)
    if not cleaned:
        return ""
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = re.sub(r"\[\[[^|\]]+\|([^\]]+)\]\]", r"\1", cleaned)
    cleaned = re.sub(r"\[\[([^\]]+)\]\]", r"\1", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def parse_first_int(text: str | None) -> int | None:
    """Extract the first signed integer from frame notation (stripping wiki links/tags)."""
    cleaned = clean_frame_raw(text)
    if not cleaned:
        return None
    match = re.search(r"[+-]?\d+", cleaned)
    return int(match.group(0)) if match else None


def parse_wavu_tracking(
    tracks_left: str | None, tracks_right: str | None
) -> tuple[bool | None, bool | None]:
    """Parse Wavu Wiki tracksLeft (SSR/CCW) / tracksRight (SSL/CW) into (tracks_cw, tracks_ccw)."""
    def _eval_side(raw: str | None) -> bool | None:
        cleaned = clean_frame_raw(raw)
        if not cleaned:
            return None
        if "hom" in cleaned.lower():
            return True
        val = parse_first_int(cleaned)
        if val is None:
            return None
        return val >= WAVU_TRACKING_THRESHOLD

    tracks_cw = _eval_side(tracks_right)
    tracks_ccw = _eval_side(tracks_left)
    return tracks_cw, tracks_ccw


def parse_hit_level(raw_target: str | None, fallback: str = "high") -> str:
    """Resolve final hit level ('high', 'mid', 'low') from Tekken hit level notation."""
    cleaned = _non_null(raw_target)
    if not cleaned:
        return fallback
    tokens = [tok.strip().lower() for tok in cleaned.split(",") if tok.strip()]
    if not tokens:
        return fallback
    last = tokens[-1]
    if last.startswith("sl") or last.startswith("l"):
        return "low"
    if last.startswith("sm") or last.startswith("m"):
        return "mid"
    if last.startswith("h"):
        return "high"
    return fallback


def parse_first_hit_level(raw_target: str | None, fallback: str = "high") -> str:
    """Resolve first-hit level ('high', 'mid', 'low') from Tekken hit level notation."""
    cleaned = _non_null(raw_target)
    if not cleaned:
        return fallback
    tokens = [tok.strip().lower() for tok in cleaned.split(",") if tok.strip()]
    if not tokens:
        return fallback
    first = tokens[0]
    if first.startswith("sl") or first.startswith("l"):
        return "low"
    if first.startswith("sm") or first.startswith("m"):
        return "mid"
    if first.startswith("h"):
        return "high"
    return fallback


def parse_reach(raw_reach: str | None) -> float | None:
    """Parse Wavu Wiki reach field (e.g. '2.17') into float, ignoring empty/'∞'."""
    cleaned = clean_frame_raw(raw_reach)
    if not cleaned or "∞" in cleaned or "inf" in cleaned.lower():
        return None
    match = re.search(r"\d+(?:\.\d+)?", cleaned)
    return round(float(match.group(0)), 2) if match else None


def parse_damage(raw_damage: str | None) -> int | None:
    """Sum integer damage tokens from Wavu Wiki damage text (e.g. '5,17' -> 22)."""
    cleaned = clean_frame_raw(raw_damage)
    if not cleaned:
        return None
    nums = [int(tok) for tok in re.findall(r"\d+", cleaned)]
    return sum(nums) if nums else None


def strip_char_prefix(move_id_str: str | None) -> str | None:
    """Strip '<Char>-' prefix from Cargo move ID (e.g. 'Leo-uf+1' -> 'uf+1')."""
    cleaned = _non_null(move_id_str)
    if not cleaned:
        return None
    match = re.match(r"^([A-Za-z0-9_ ]+)-(.+)$", cleaned)
    if match and not any(ch in match.group(1) for ch in "+,."):
        return match.group(2).strip() or None
    return cleaned


def detect_flags(
    notes: str, crush: str = "", tags: dict[str, Any] | None = None
) -> tuple[bool, bool, bool]:
    """Detect (is_homing, is_power_crush, is_evasive) from move notes, crush, and tags."""
    notes_lower = notes.lower()
    crush_lower = _non_null(crush).lower()
    tag_map = tags or {}

    is_homing = ("homing" in notes_lower) or ("hom" in tag_map)
    is_power_crush = (
        bool(re.search(r"\bpc\d", crush_lower))
        or ("power crush" in notes_lower)
        or ("pc" in tag_map)
    )
    is_evasive = (
        bool(re.search(r"\bps\d", crush_lower))
        or ("parr" in notes_lower)
        or ("ps" in tag_map)
    )
    return is_homing, is_power_crush, is_evasive


def detect_evasive_or_parry(
    notes: str,
    crush: str = "",
    tags: dict[str, Any] | None = None,
    *,
    is_evasive: bool = False,
) -> bool:
    """Detect intentional reversal/evasion tools (parry, low-crush jump status, BOK evasion)."""
    notes_lower = notes.lower()
    crush_lower = _non_null(crush).lower()
    tag_map = tags or {}
    return bool(
        is_evasive
        or re.search(r"\bjs\d", crush_lower)
        or "js" in tag_map
        or "bok" in notes_lower
    )


def parse_wavu_cargo_json(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Parse Wavu Wiki Cargo API JSON response into normalized source move dicts."""
    raw_rows = [item["title"] for item in payload.get("cargoquery", []) if "title" in item]
    by_id: dict[str, dict[str, Any]] = {
        row["id"]: row for row in raw_rows if _non_null(row.get("id"))
    }

    parsed: dict[str, dict[str, Any]] = {}
    for row in raw_rows:
        move_id_str = _non_null(row.get("id"))
        if not move_id_str:
            continue

        # Walk parent chain (root -> leaf) to resolve 1st-hit startup, target levels, and parent reach.
        chain: list[dict[str, Any]] = []
        visited: set[str] = set()
        curr: dict[str, Any] | None = row
        while curr is not None:
            curr_id = _non_null(curr.get("id"))
            if curr_id in visited:
                break
            if curr_id:
                visited.add(curr_id)
            chain.append(curr)
            parent_id = _non_null(curr.get("parent"))
            curr = by_id.get(parent_id) if parent_id else None
        chain.reverse()

        root_startup_raw = ""
        target_parts: list[str] = []
        damage_parts: list[str] = []
        for node in chain:
            su = _non_null(node.get("startup"))
            if su and not root_startup_raw:
                root_startup_raw = su
            tgt = _non_null(node.get("target"))
            if tgt:
                target_parts.append(tgt)
            dmg = _non_null(node.get("damage")).strip(",").strip()
            if dmg:
                damage_parts.append(dmg)

        command = (
            move_id_str[4:]
            if move_id_str.lower().startswith("leo-")
            else _non_null(row.get("input")) or move_id_str
        )
        parent_command = strip_char_prefix(row.get("parent"))

        # Reach resolution priority: parent/ancestor Wavu Wiki reach -> self Wavu Wiki reach
        max_reach_wavu: float | None = None
        reach_source_wavu: str | None = None
        for ancestor in chain[:-1]:
            ancestor_reach = parse_reach(ancestor.get("reach"))
            if ancestor_reach is not None:
                max_reach_wavu = ancestor_reach
                reach_source_wavu = "wavu_wiki_parent"
                break
        if max_reach_wavu is None:
            self_reach = parse_reach(row.get("reach"))
            if self_reach is not None:
                max_reach_wavu = self_reach
                reach_source_wavu = "wavu_wiki"

        crush_raw = _non_null(row.get("crush"))
        root_crush_raw = _non_null(chain[0].get("crush")) if chain else crush_raw
        startup = parse_first_int(root_startup_raw)
        if startup is None:
            startup = parse_first_int(crush_raw) or 0

        full_target = ",".join(target_parts)
        hit_level = parse_hit_level(full_target, fallback="")
        first_hit_level = parse_first_hit_level(full_target, fallback="")
        on_block = parse_first_int(row.get("block"))
        on_hit_raw = clean_frame_raw(row.get("hit"))
        on_ch_raw = clean_frame_raw(row.get("ch"))
        on_hit = parse_first_int(on_hit_raw)
        on_ch = parse_first_int(on_ch_raw)
        if on_ch is None:
            on_ch = on_hit

        damage_raw = ",".join(damage_parts) if damage_parts else clean_frame_raw(row.get("damage"))
        damage = parse_damage(damage_raw)

        tracks_cw_wavu, tracks_ccw_wavu = parse_wavu_tracking(
            row.get("tracksLeft"), row.get("tracksRight")
        )

        notes = clean_notes(row.get("notes"))
        is_homing, is_power_crush, is_evasive = detect_flags(notes, crush=crush_raw)
        is_evasive_or_parry = detect_evasive_or_parry(
            notes, crush=root_crush_raw, is_evasive=is_evasive
        )

        entry = {
            "wavu_id": move_id_str,
            "command": command,
            "parent_command": parent_command,
            "startup": startup,
            "hit_level": hit_level,
            "first_hit_level": first_hit_level,
            "max_reach_wavu": max_reach_wavu,
            "reach_source_wavu": reach_source_wavu,
            "on_block": on_block,
            "on_hit": on_hit,
            "on_ch": on_ch,
            "on_hit_raw": on_hit_raw,
            "on_ch_raw": on_ch_raw,
            "damage": damage,
            "damage_raw": damage_raw,
            "tracks_cw_wavu": tracks_cw_wavu,
            "tracks_ccw_wavu": tracks_ccw_wavu,
            "is_homing": is_homing,
            "is_power_crush": is_power_crush,
            "is_evasive": is_evasive,
            "is_evasive_or_parry": is_evasive_or_parry,
            "notes": notes,
        }
        parsed[normalize_command(command)] = entry

    return parsed


class _WavuMoveHTMLParser(HTMLParser):
    """Stdlib HTMLParser for Wavu Wiki movelist `<div class="movedata">` blocks."""

    FIELD_CLASSES = {
        "movedata-inputLead": "input_lead",
        "movedata-input": "input",
        "movedata-targetLead": "target_lead",
        "movedata-target": "target",
        "movedata-startupRoot": "startup_root",
        "movedata-startup": "startup",
        "movedata-reach": "reach",
        "movedata-block": "block",
        "movedata-hit": "hit",
        "movedata-ch": "ch",
        "movedata-crush": "crush",
        "movedata-notes": "notes",
    }

    def __init__(self) -> None:
        super().__init__()
        self.moves: list[dict[str, str]] = []
        self._in_move = False
        self._tag_depth = 0
        self._move_start_depth = 0
        self._current: dict[str, list[str]] = {}
        self._current_id = ""
        self._capture_stack: list[tuple[str, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        classes = (attr_map.get("class") or "").split()

        if not self._in_move and tag == "div" and "movedata" in classes:
            self._in_move = True
            self._tag_depth = 1
            self._move_start_depth = 1
            self._current_id = attr_map.get("id") or ""
            self._current = {field: [] for field in self.FIELD_CLASSES.values()}
            self._current["tracks_left"] = []
            self._current["tracks_right"] = []
            self._capture_stack = []
            return

        if not self._in_move:
            return

        self._tag_depth += 1
        if "movedata-tracks" in classes and "left" in classes:
            self._capture_stack.append(("tracks_left", self._tag_depth))
        elif "movedata-tracks" in classes and "right" in classes:
            self._capture_stack.append(("tracks_right", self._tag_depth))
        else:
            for cls in classes:
                if cls in self.FIELD_CLASSES:
                    self._capture_stack.append((self.FIELD_CLASSES[cls], self._tag_depth))
                    break

        if self._capture_stack and self._capture_stack[-1][0] == "notes":
            if tag in ("li", "br", "p"):
                self._current["notes"].append("\n")

    def handle_endtag(self, tag: str) -> None:
        if not self._in_move:
            return

        while self._capture_stack and self._capture_stack[-1][1] >= self._tag_depth:
            self._capture_stack.pop()

        self._tag_depth -= 1
        if self._tag_depth < self._move_start_depth:
            record = {
                key: "".join(parts).strip() for key, parts in self._current.items()
            }
            record["id"] = self._current_id
            self.moves.append(record)
            self._in_move = False
            self._current = {}
            self._capture_stack = []

    def handle_data(self, data: str) -> None:
        if self._in_move and self._capture_stack:
            field = self._capture_stack[-1][0]
            self._current[field].append(data)


def parse_wavu_html(html_text: str) -> dict[str, dict[str, Any]]:
    """Parse Wavu Wiki Leo movelist HTML into normalized source move dicts."""
    parser = _WavuMoveHTMLParser()
    parser.feed(html_text)
    parser.close()

    parsed: dict[str, dict[str, Any]] = {}
    for raw in parser.moves:
        move_id_str = _non_null(raw.get("id"))
        input_cmd = f"{raw.get('input_lead', '')}{raw.get('input', '')}".strip()
        command = (
            move_id_str[4:]
            if move_id_str.lower().startswith("leo-")
            else input_cmd or move_id_str
        )
        if not command:
            continue

        crush_raw = _non_null(raw.get("crush"))
        startup = parse_first_int(raw.get("startup_root"))
        if startup is None:
            startup = parse_first_int(raw.get("startup"))
        if startup is None:
            startup = parse_first_int(crush_raw) or 0

        full_target = f"{raw.get('target_lead', '')},{raw.get('target', '')}"
        hit_level = parse_hit_level(full_target, fallback="")
        first_hit_level = parse_first_hit_level(full_target, fallback="")
        self_reach = parse_reach(raw.get("reach"))
        reach_source_wavu = "wavu_wiki" if self_reach is not None else None
        on_block = parse_first_int(raw.get("block"))
        on_hit_raw = clean_frame_raw(raw.get("hit"))
        on_ch_raw = clean_frame_raw(raw.get("ch"))
        on_hit = parse_first_int(on_hit_raw)
        on_ch = parse_first_int(on_ch_raw)
        if on_ch is None:
            on_ch = on_hit

        tracks_cw_wavu, tracks_ccw_wavu = parse_wavu_tracking(
            raw.get("tracks_left"), raw.get("tracks_right")
        )

        notes = clean_notes(raw.get("notes"))
        is_homing, is_power_crush, is_evasive = detect_flags(notes, crush=crush_raw)
        is_evasive_or_parry = detect_evasive_or_parry(
            notes, crush=crush_raw, is_evasive=is_evasive
        )

        entry = {
            "command": command,
            "parent_command": None,
            "startup": startup,
            "hit_level": hit_level,
            "first_hit_level": first_hit_level,
            "max_reach_wavu": self_reach,
            "reach_source_wavu": reach_source_wavu,
            "on_block": on_block,
            "on_hit": on_hit,
            "on_ch": on_ch,
            "on_hit_raw": on_hit_raw,
            "on_ch_raw": on_ch_raw,
            "tracks_cw_wavu": tracks_cw_wavu,
            "tracks_ccw_wavu": tracks_ccw_wavu,
            "is_homing": is_homing,
            "is_power_crush": is_power_crush,
            "is_evasive": is_evasive,
            "is_evasive_or_parry": is_evasive_or_parry,
            "notes": notes,
        }
        parsed[normalize_command(command)] = entry

    return parsed


def parse_tekkendocs_json(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Parse TekkenDocs Leo frame data JSON into normalized source move dicts."""
    parsed: dict[str, dict[str, Any]] = {}
    for move in payload.get("framesNormal", []):
        command = _non_null(move.get("command"))
        if not command:
            continue
        tags = move.get("tags") or {}
        notes = clean_notes(move.get("notes"))
        is_homing, is_power_crush, is_evasive = detect_flags(notes, tags=tags)
        is_evasive_or_parry = detect_evasive_or_parry(
            notes, tags=tags, is_evasive=is_evasive
        )

        startup = parse_first_int(move.get("startup"))
        if startup is None:
            startup = parse_first_int(tags.get("ps")) or 0

        hit_level = parse_hit_level(move.get("hitLevel"), fallback="")
        first_hit_level = parse_first_hit_level(move.get("hitLevel"), fallback="")
        self_reach = parse_reach(move.get("reach"))
        reach_source_wavu = "wavu_wiki" if self_reach is not None else None
        on_block = parse_first_int(move.get("block"))
        on_hit_raw = clean_frame_raw(move.get("hit"))
        on_ch_raw = clean_frame_raw(move.get("counterHit"))
        on_hit = parse_first_int(on_hit_raw)
        on_ch = parse_first_int(on_ch_raw)
        if on_ch is None:
            on_ch = on_hit

        entry = {
            "command": command,
            "parent_command": strip_char_prefix(move.get("parent")),
            "startup": startup,
            "hit_level": hit_level,
            "first_hit_level": first_hit_level,
            "max_reach_wavu": self_reach,
            "reach_source_wavu": reach_source_wavu,
            "on_block": on_block,
            "on_hit": on_hit,
            "on_ch": on_ch,
            "on_hit_raw": on_hit_raw,
            "on_ch_raw": on_ch_raw,
            "tracks_cw_wavu": None,
            "tracks_ccw_wavu": None,
            "is_homing": is_homing,
            "is_power_crush": is_power_crush,
            "is_evasive": is_evasive,
            "is_evasive_or_parry": is_evasive_or_parry,
            "notes": notes,
        }
        parsed[normalize_command(command)] = entry
        move_id_str = _non_null(move.get("id"))
        if move_id_str:
            parsed.setdefault(normalize_command(move_id_str), entry)

    return parsed


def parse_wavu_patch_version(wikitext: str) -> str:
    """Extract the latest Tekken 8 version tag from Wavu Wiki Patches_(Tekken_8) wikitext."""
    match = re.search(r"\[\[Version\s+([0-9]+(?:\.[0-9]+)+)", wikitext)
    return match.group(1) if match else "unknown"


def fetch_text(url: str, timeout: int = 15) -> str:
    """Perform HTTP GET request using urllib and decode UTF-8 response."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "tekken8-analyzer/0.1 (+https://github.com/Rainyzoo/tekken8_analyzer)"
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fetch_wavu_source(timeout: int = 15) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Fetch Leo frame data from Wavu Wiki (Cargo API first, HTML movelist fallback)."""
    cargo_params = urllib.parse.urlencode(
        {
            "action": "cargoquery",
            "tables": "Move",
            "fields": "id,input,parent,name,target,startup,reach,damage,block,hit,ch,crush,tracksLeft,tracksRight,notes",
            "where": "id LIKE 'Leo-%'",
            "limit": "500",
            "format": "json",
        }
    )
    cargo_url = f"{WAVU_API_URL}?{cargo_params}"

    moves: dict[str, dict[str, Any]] = {}
    api_url_used = cargo_url
    cargo_error: Exception | None = None
    try:
        cargo_payload = json.loads(fetch_text(cargo_url, timeout=timeout))
        if "error" in cargo_payload:
            raise RuntimeError(f"Wavu Cargo API error: {cargo_payload['error']}")
        moves = parse_wavu_cargo_json(cargo_payload)
    except Exception as exc:  # noqa: BLE001
        cargo_error = exc

    if not moves:
        try:
            html_text = fetch_text(WAVU_MOVELIST_URL, timeout=timeout)
            moves = parse_wavu_html(html_text)
            api_url_used = WAVU_MOVELIST_URL
        except Exception as html_exc:  # noqa: BLE001
            raise RuntimeError(
                f"Wavu Wiki failed (Cargo: {cargo_error}; HTML: {html_exc})"
            ) from html_exc

    if not moves:
        raise RuntimeError("Wavu Wiki returned 0 parsed Leo moves")

    patch_version = "unknown"
    source_last_modified = ""
    try:
        patch_query = urllib.parse.urlencode(
            {
                "action": "query",
                "titles": "Patches_(Tekken_8)|Leo_movelist",
                "prop": "revisions",
                "rvprop": "content|timestamp",
                "rvslots": "main",
                "format": "json",
                "formatversion": "2",
            }
        )
        meta_payload = json.loads(fetch_text(f"{WAVU_API_URL}?{patch_query}", timeout=timeout))
        for page in meta_payload.get("query", {}).get("pages", []):
            title = page.get("title", "")
            revs = page.get("revisions", [])
            if not revs:
                continue
            if title == "Patches (Tekken 8)":
                content = revs[0].get("slots", {}).get("main", {}).get("content", "")
                patch_version = parse_wavu_patch_version(content)
            elif title == "Leo movelist":
                source_last_modified = revs[0].get("timestamp", "")
    except Exception:  # noqa: BLE001
        pass

    meta = {
        "source_name": "Wavu Wiki",
        "source_url": WAVU_MOVELIST_URL,
        "api_url": api_url_used,
        "patch_version": patch_version,
        "source_last_modified": source_last_modified,
    }
    return moves, meta


def fetch_tekkendocs_source(
    timeout: int = 15,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Fetch Leo frame data from TekkenDocs JSON API."""
    payload = json.loads(fetch_text(TEKKENDOCS_API_URL, timeout=timeout))
    moves = parse_tekkendocs_json(payload)
    if not moves:
        raise RuntimeError("TekkenDocs API returned 0 parsed Leo moves")

    meta = {
        "source_name": "TekkenDocs",
        "source_url": TEKKENDOCS_API_URL,
        "api_url": TEKKENDOCS_API_URL,
        "patch_version": f"{payload.get('game', 'T8')} (TekkenDocs)",
        "source_last_modified": "",
    }
    return moves, meta


def fetch_leo_frame_data(
    timeout: int = 15,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Fetch Leo frame data following priority: Wavu Wiki (1st) -> TekkenDocs (2nd)."""
    errors: list[str] = []
    for name, fetcher in (
        ("Wavu Wiki", fetch_wavu_source),
        ("TekkenDocs", fetch_tekkendocs_source),
    ):
        try:
            return fetcher(timeout=timeout)
        except urllib.error.HTTPError as exc:
            errors.append(f"{name}: HTTP {exc.code} {exc.reason}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {type(exc).__name__}: {exc}")

    raise RuntimeError("All reliable frame data sources failed: " + " | ".join(errors))


def merge_moves(
    source_moves: dict[str, dict[str, Any]],
    overrides: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge external frame data with local tactical overrides by command."""
    merged: list[dict[str, Any]] = []
    for override in overrides:
        lookup_raw = override.get("source_command") or override["command"]
        lookup_key = normalize_command(lookup_raw)
        if lookup_key not in source_moves:
            raise KeyError(
                f"Move {override['command']!r} (lookup={lookup_key!r}) not found in source data"
            )

        src = source_moves[lookup_key]
        on_hit = 0 if src.get("on_hit") is None else int(src["on_hit"])
        on_ch = on_hit if src.get("on_ch") is None else int(src["on_ch"])
        on_block = 0 if src.get("on_block") is None else int(src["on_block"])
        hit_level = src.get("hit_level") or override.get("default_hit_level", "high")

        is_homing = bool(src.get("is_homing", False))
        cw_wavu = src.get("tracks_cw_wavu")
        ccw_wavu = src.get("tracks_ccw_wavu")

        if is_homing:
            tracks_cw = True
            tracks_ccw = True
            weak_to_cw = False
            weak_to_ccw = False
            tracking_source = "wavu_wiki"
        elif cw_wavu is not None or ccw_wavu is not None:
            tracks_cw = cw_wavu if cw_wavu is not None else bool(override["tracks_cw"])
            tracks_ccw = ccw_wavu if ccw_wavu is not None else bool(override["tracks_ccw"])
            weak_to_cw = (
                (not tracks_cw) if cw_wavu is not None else bool(override["weak_to_cw"])
            )
            weak_to_ccw = (
                (not tracks_ccw)
                if ccw_wavu is not None
                else bool(override["weak_to_ccw"])
            )
            tracking_source = "wavu_wiki"
        else:
            tracks_cw = bool(override["tracks_cw"])
            tracks_ccw = bool(override["tracks_ccw"])
            weak_to_cw = bool(override["weak_to_cw"])
            weak_to_ccw = bool(override["weak_to_ccw"])
            tracking_source = "manual_override"

        norm_cmd = normalize_command(override["command"])
        default_stance = "ws" if norm_cmd.startswith(("ws", "iws")) else "standing"
        stance = str(override.get("stance") or default_stance)

        wavu_reach = src.get("max_reach_wavu")
        if wavu_reach is not None:
            max_reach: float | None = round(float(wavu_reach), 2)
            reach_source = str(src.get("reach_source_wavu") or "wavu_wiki")
        elif override.get("max_reach") is not None:
            max_reach = round(float(override["max_reach"]), 2)
            reach_source = "manual_override"
        else:
            max_reach = None
            reach_source = "unknown"

        first_hit_level = str(src.get("first_hit_level") or hit_level)
        parent_command = src.get("parent_command") or override.get("parent_command")
        is_evasive = bool(
            src.get("is_evasive", False) or override.get("is_evasive", False)
        )
        if "is_evasive_or_parry" in override and override["is_evasive_or_parry"] is not None:
            is_evasive_or_parry = bool(override["is_evasive_or_parry"])
        else:
            is_evasive_or_parry = bool(
                is_evasive or src.get("is_evasive_or_parry", False)
            )

        merged.append(
            {
                "move_id": int(override["move_id"]),
                "wavu_id": str(src.get("wavu_id") or override.get("wavu_id") or f"Leo-{override['command']}"),
                "name": str(override["name"]),
                "command": str(override["command"]),
                "parent_command": parent_command,
                "stance": stance,
                "can_punish": bool(override.get("can_punish", False)),
                "startup": int(src["startup"]),
                "hit_level": str(hit_level),
                "first_hit_level": first_hit_level,
                "max_reach": max_reach,
                "reach_source": reach_source,
                "on_block": on_block,
                "on_hit": on_hit,
                "on_ch": on_ch,
                "on_hit_raw": str(src.get("on_hit_raw", "")),
                "on_ch_raw": str(src.get("on_ch_raw", "")),
                "damage": src.get("damage"),
                "damage_raw": str(src.get("damage_raw", "")),
                "is_homing": is_homing,
                "is_power_crush": bool(src.get("is_power_crush", False)),
                "is_evasive": is_evasive,
                "is_evasive_or_parry": is_evasive_or_parry,
                "tracks_cw": tracks_cw,
                "tracks_ccw": tracks_ccw,
                "weak_to_cw": weak_to_cw,
                "weak_to_ccw": weak_to_ccw,
                "tracking_source": tracking_source,
                "execution_difficulty": int(override["execution_difficulty"]),
                "notes": str(src.get("notes", "")),
            }
        )

    return merged


def compute_moves_diff(
    old_moves: list[dict[str, Any]],
    new_moves: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compare old and new move lists across frame-data and property fields."""
    old_by_cmd = {m["command"]: m for m in old_moves}
    diffs: list[dict[str, Any]] = []

    for new_move in new_moves:
        cmd = new_move["command"]
        old_move = old_by_cmd.get(cmd)
        if old_move is None:
            diffs.append(
                {
                    "command": cmd,
                    "name": new_move["name"],
                    "changes": {"_added": {"old": None, "new": cmd}},
                }
            )
            continue

        changes: dict[str, dict[str, Any]] = {}
        for field in TRACKED_DIFF_FIELDS:
            old_val = old_move.get(field)
            new_val = new_move.get(field)
            if old_val != new_val:
                changes[field] = {"old": old_val, "new": new_val}

        if changes:
            diffs.append(
                {
                    "command": cmd,
                    "name": new_move["name"],
                    "changes": changes,
                }
            )

    return diffs


def sync_leo_moves(
    overrides_path: str | Path = DEFAULT_OVERRIDES_PATH,
    output_path: str | Path = DEFAULT_OUTPUT_PATH,
    meta_path: str | Path = DEFAULT_META_PATH,
    fetcher: Callable[[], tuple[dict[str, dict[str, Any]], dict[str, Any]]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """Fetch external Leo frame data, merge with tactical overrides, and write output + meta JSON."""
    overrides_p = Path(overrides_path)
    output_p = Path(output_path)
    meta_p = Path(meta_path)

    with overrides_p.open("r", encoding="utf-8") as fh:
        overrides = json.load(fh)

    old_moves: list[dict[str, Any]] = []
    if output_p.exists():
        with output_p.open("r", encoding="utf-8") as fh:
            old_moves = json.load(fh)

    fetch_fn = fetcher if fetcher is not None else fetch_leo_frame_data
    source_moves, source_meta = fetch_fn()

    merged_moves = merge_moves(source_moves, overrides)
    diffs = compute_moves_diff(old_moves, merged_moves)

    meta = {
        **source_meta,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "move_count": len(merged_moves),
    }

    output_p.parent.mkdir(parents=True, exist_ok=True)
    with output_p.open("w", encoding="utf-8") as fh:
        json.dump(merged_moves, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    meta_p.parent.mkdir(parents=True, exist_ok=True)
    with meta_p.open("w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    return merged_moves, meta, diffs


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Sync Tekken 8 Leo frame data from Wavu Wiki / TekkenDocs."
    )
    parser.add_argument("--overrides", default=str(DEFAULT_OVERRIDES_PATH))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT_PATH))
    parser.add_argument("--meta", default=str(DEFAULT_META_PATH))
    args = parser.parse_args()

    moves, meta, diffs = sync_leo_moves(
        overrides_path=args.overrides,
        output_path=args.output,
        meta_path=args.meta,
    )

    print(f"Source      : {meta['source_name']} ({meta['source_url']})")
    print(f"Patch       : {meta['patch_version']}")
    print(f"Fetched At  : {meta['fetched_at']}")
    print(f"Total Moves : {len(moves)}")
    print(f"Changed     : {len(diffs)} move(s)")
    for item in diffs:
        change_str = ", ".join(
            f"{field}: {vals['old']} -> {vals['new']}"
            for field, vals in item["changes"].items()
        )
        print(f"  - {item['command']} ({item['name']}): {change_str}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
