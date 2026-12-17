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


# ---------------------------------------------------------------------------
# Opponent Character Full-Punishable Sync (e.g. --char Jin -> data/jin_moves.json)
# ---------------------------------------------------------------------------

JIN_STAPLE_WAVU_IDS: frozenset[str] = frozenset(
    {
        "Jin-1",
        "Jin-1,2",
        "Jin-1,2,3",
        "Jin-1,2,4",
        "Jin-2",
        "Jin-2,1",
        "Jin-2+3",
        "Jin-3",
        "Jin-3,1",
        "Jin-4",
        "Jin-b+1",
        "Jin-b+2,1",
        "Jin-b+3",
        "Jin-b+3,2",
        "Jin-b+4",
        "Jin-b,f+2",
        "Jin-b,f+2,1",
        "Jin-b,f+2,1,2",
        "Jin-b,f+2,3",
        "Jin-CD.df${justFrame}2",
        "Jin-db+2,2,3",
        "Jin-db+2,3",
        "Jin-df+1",
        "Jin-df+1,4",
        "Jin-df+2",
        "Jin-df+3",
        "Jin-df+3~3",
        "Jin-df+4",
        "Jin-DVS.1",
        "Jin-DVS.2",
        "Jin-DVS.3",
        "Jin-f+1+2",
        "Jin-f+3,3",
        "Jin-f+4",
        "Jin-f,F+2",
        "Jin-f,F+3",
        "Jin-f,F+3,1",
        "Jin-f,F+4",
        "Jin-f,f,F+3",
        "Jin-H.2+3",
        "Jin-H.2+3,4",
        "Jin-H.db+1+2",
        "Jin-H.f,F+1+2",
        "Jin-uf+3",
        "Jin-ws1",
        "Jin-ws1,2",
        "Jin-ws1,3",
        "Jin-ws1,3~3",
        "Jin-ws3",
        "Jin-ws4",
        "Jin-ws4,4",
        "Jin-ZEN.1",
        "Jin-ZEN.1,3",
        "Jin-ZEN.2",
        "Jin-ZEN.3",
        "Jin-ZEN.3+4",
        "Jin-ZEN.4",
    }
)

JIN_DEFAULT_MOVE_NAMES: dict[str, str] = {
    "Jin-CD.DF+4": "나락쓸기 (Hellsweep)",
    "Jin-CD.df${justFrame}2": "초풍 (Electric Wind Hook Fist)",
    "Jin-CD.df${justFrame}1": "저스트 찌르기 어퍼 (Electric Thrusting Uppercut)",
    "Jin-d+2": "Scourge (하단 파쇄)",
    "Jin-d+3": "로우 킥 (d+3)",
    "Jin-d+3,4": "하-상 콤보 (d+3,4)",
    "Jin-db+2": "중단 견제 (db+2)",
    "Jin-db+2,2": "중-상 연타 (db+2,2)",
    "Jin-b+2": "중단 장타 (b+2)",
    "Jin-DVS.4": "데빌 스탠스 하단 (DVS.4)",
    "Jin-ub+4": "뒤 컷킥 (ub+4)",
    "Jin-ws1,3,2": "기상 1,3,2",
    "Jin-ws1,3,2,1": "기상 1,3,2,1",
    "Jin-ws1,3,2,1,4": "기상 1,3,2,1,4 (하단)",
}

PUNISH_BUCKET_ORDER: tuple[str, ...] = ("10F", "11~12F", "13F", "14F", "15F+")


def classify_punish_bucket(punish_window: int | None) -> str | None:
    """Map an integer punish window (10+) to its canonical frame bracket."""
    if punish_window is None or punish_window < 10:
        return None
    if punish_window == 10:
        return "10F"
    if punish_window <= 12:
        return "11~12F"
    if punish_window == 13:
        return "13F"
    if punish_window == 14:
        return "14F"
    return "15F+"


def parse_block_punish_info(raw_block: str | None) -> dict[str, Any]:
    """Parse Wavu Wiki block frame notation (single, range, forced crouch) into punish metadata."""
    cleaned = clean_frame_raw(raw_block)
    if not cleaned:
        return {
            "block_raw": "",
            "on_block": None,
            "on_block_best": None,
            "is_punishable": False,
            "punish_window": None,
            "punish_window_min": None,
            "punish_window_max": None,
            "punish_bucket": None,
            "punish_note": "",
            "forces_defender_crouch": False,
        }

    # Evaluate primary block expression before optional parenthetical notes
    primary_part = cleaned.split("(", 1)[0].strip() or cleaned
    nums = [int(tok) for tok in re.findall(r"[+-]?\d+", primary_part)]
    if not nums:
        nums = [int(tok) for tok in re.findall(r"[+-]?\d+", cleaned)]
    if not nums:
        return {
            "block_raw": cleaned,
            "on_block": None,
            "on_block_best": None,
            "is_punishable": False,
            "punish_window": None,
            "punish_window_min": None,
            "punish_window_max": None,
            "punish_bucket": None,
            "punish_note": "",
            "forces_defender_crouch": False,
        }

    worst_block = min(nums)
    best_block = max(nums)
    forces_crouch = bool(re.search(r"[+-]?\d+\s*c\b", primary_part.lower()))
    is_punishable = worst_block <= -10

    if not is_punishable:
        return {
            "block_raw": cleaned,
            "on_block": worst_block,
            "on_block_best": best_block,
            "is_punishable": False,
            "punish_window": None,
            "punish_window_min": None,
            "punish_window_max": None,
            "punish_bucket": None,
            "punish_note": "",
            "forces_defender_crouch": forces_crouch,
        }

    notes_parts: list[str] = []
    max_window = abs(worst_block)
    if worst_block == best_block:
        punish_window = max_window
        min_window = max_window
    elif best_block <= -10:
        # Punishable at all ranges (e.g. -12~-10): safe guaranteed minimum = abs(best_block)
        min_window = abs(best_block)
        punish_window = min_window
        notes_parts.append(
            f"끝거리 변동 ({cleaned}): 안전 최소 확정 {min_window}F / 근거리 최대 {max_window}F"
        )
    else:
        # Punishable close/early, safe at tip/late (e.g. -11~-2, -10~-9)
        min_window = 0
        punish_window = max_window
        notes_parts.append(
            f"끝거리 변동 ({cleaned}): 근거리 최대 {max_window}F 딜캐 가능 (끝거리 {best_block:+d}F 안전)"
        )

    if forces_crouch:
        notes_parts.append("가드 시 강제 앉음 (기상 딜캐)")

    return {
        "block_raw": cleaned,
        "on_block": worst_block,
        "on_block_best": best_block,
        "is_punishable": True,
        "punish_window": punish_window,
        "punish_window_min": min_window,
        "punish_window_max": max_window,
        "punish_bucket": classify_punish_bucket(punish_window),
        "punish_note": "; ".join(notes_parts),
        "forces_defender_crouch": forces_crouch,
    }


def parse_last_guarded_hit_level(raw_target: str | None) -> str:
    """Determine the guarded hit level ('low'|'mid'|'high'|'throw') of the final blocked hit."""
    cleaned = _non_null(raw_target)
    if not cleaned:
        return "mid"
    tokens = [tok.strip().lower() for tok in cleaned.split(",") if tok.strip()]
    if not tokens:
        return "mid"

    # Strip trailing hit-throw markers (e.g. 'L,t' or 'm,t') because throws only happen on hit
    strike_tokens = [
        tok for tok in tokens if not (tok == "t" or tok.startswith("th"))
    ]
    if not strike_tokens:
        return "throw"

    last = strike_tokens[-1]
    if last.startswith("sl") or last.startswith("l"):
        return "low"
    if last.startswith("sm") or last.startswith("m"):
        return "mid"
    if last.startswith("h"):
        return "high"
    return "mid"


def _detect_defender_forced_crouch(
    *, block_forces_crouch: bool, notes: str
) -> bool:
    if block_forces_crouch:
        return True
    return bool(
        re.search(
            r"opponent\s+recovers?\s+crouch|forces?\s+(?:opponent\s+)?(?:into\s+)?crouch",
            notes.lower(),
        )
    )


def _detect_opp_recovers_crouching(
    *,
    command: str,
    notes: str,
    crush: str,
    punish_stance: str,
) -> bool:
    notes_lower = notes.lower()
    if re.search(
        r"(?<!opponent\s)(?:recovers?\s+crouch|ends?\s+in\s+(?:fc|crouch)|transition\s+to\s+r\d+\s+fc)",
        notes_lower,
    ):
        return True
    if punish_stance == "standing":
        crush_clean = clean_notes(crush).lower()
        # Open-ended face-down / grounded state (e.g. Jin 4~3 'fs32~') avoids high standing punishes
        if re.search(r"\bfs\d+~(?!\d)", crush_clean):
            return True
    return False


def compute_leo_punish_for_move(
    punish_window: int | None,
    punish_stance: str,
    leo_moves: list[dict[str, Any]],
    *,
    opp_recovers_crouching: bool = False,
    max_options: int = 3,
) -> list[str]:
    """Match optimal Leo punishes from data/leo_moves.json for a given frame window and guard stance."""
    if punish_window is None or int(punish_window) < 10:
        return []
    window = int(punish_window)
    stance_norm = str(punish_stance or "standing").lower()
    allowed_stances = ("ws", "crouching") if stance_norm == "crouching" else ("standing",)

    candidates = [
        m
        for m in leo_moves
        if m.get("can_punish") is True
        and str(m.get("stance", "standing")).lower() in allowed_stances
        and int(m.get("startup", 999)) <= window
        and (
            not (stance_norm == "standing" and opp_recovers_crouching)
            or str(m.get("first_hit_level") or m.get("hit_level") or "mid").lower() != "high"
        )
    ]
    # Prefer core <=15F launchers/punishers over 16F long-range whiff punishers when both fit
    candidates.sort(
        key=lambda m: (
            0 if int(m.get("startup", 999)) <= 15 else 1,
            -int(m.get("startup", 0)),
            -int(m.get("on_hit", 0)),
            int(m.get("move_id", 999)),
        )
    )
    picked = candidates[:max_options]
    return [f"{m['command']} ({int(m['startup'])}F)" for m in picked]


def format_character_command(wavu_id: str, char_prefix: str) -> tuple[str, list[str]]:
    """Format a Cargo wavu_id into a clean display command and searchable aliases."""
    prefix_dash = f"{char_prefix}-"
    raw = (
        wavu_id[len(prefix_dash) :]
        if wavu_id.lower().startswith(prefix_dash.lower())
        else (wavu_id.split("-", 1)[1] if "-" in wavu_id else wavu_id)
    ).strip()

    aliases: list[str] = []
    display = raw

    # Normalize Tekken crouch-dash / just-frame notations (e.g. CD.DF+4 -> f,n,d,df+4)
    if "${justFrame}" in display:
        clean_hash = display.replace("${justFrame}", "#")
        aliases.append(clean_hash)
        display = re.sub(
            r"^CD\.df\$\{justFrame\}",
            "f,n,d,df:",
            display,
            flags=re.IGNORECASE,
        )
        display = display.replace("${justFrame}", ":")
    elif re.match(r"^CD\.df\+", display, flags=re.IGNORECASE):
        aliases.append(display)
        display = re.sub(r"^CD\.df\+", "f,n,d,df+", display, flags=re.IGNORECASE)

    if re.match(r"^ws\d", display, flags=re.IGNORECASE):
        ws_plus = re.sub(r"^ws(\d)", r"ws+\1", display, flags=re.IGNORECASE)
        if ws_plus not in aliases and ws_plus != display:
            aliases.append(ws_plus)

    return display, aliases


def _is_ten_hit_combo(name: str, notes: str) -> bool:
    combined = f"{name} {notes}".lower()
    return bool(re.search(r"\b10[\s-]*hit\b|\bten[\s-]*hit\b", combined))


def build_character_moves_from_cargo(
    character: str,
    cargo_payload: dict[str, Any],
    leo_moves: list[dict[str, Any]],
    *,
    include_all_punishable: bool = True,
    staple_wavu_ids: frozenset[str] | set[str] | None = None,
    id_base: int = 2001,
) -> list[dict[str, Any]]:
    """Build a structured character move DB with 100% punishable coverage + key staples."""
    raw_rows = [
        item["title"]
        for item in cargo_payload.get("cargoquery", [])
        if isinstance(item, dict) and "title" in item
    ]
    by_id: dict[str, dict[str, Any]] = {
        str(r["id"]): r for r in raw_rows if _non_null(r.get("id"))
    }

    char_lower = character.strip().lower()
    effective_staples = (
        staple_wavu_ids
        if staple_wavu_ids is not None
        else (JIN_STAPLE_WAVU_IDS if char_lower == "jin" else frozenset())
    )
    default_names = JIN_DEFAULT_MOVE_NAMES if char_lower == "jin" else {}

    records: list[dict[str, Any]] = []
    next_id = int(id_base)

    for row in raw_rows:
        wavu_id = _non_null(row.get("id"))
        if not wavu_id:
            continue

        # Walk parent -> child chain for complete multi-hit target, 1st-hit startup, and damage
        chain: list[dict[str, Any]] = []
        visited: set[str] = set()
        curr: dict[str, Any] | None = row
        while curr is not None:
            cid = _non_null(curr.get("id"))
            if cid in visited:
                break
            if cid:
                visited.add(cid)
            chain.append(curr)
            pid = _non_null(curr.get("parent"))
            curr = by_id.get(pid) if pid else None
        chain.reverse()

        root_startup_raw = ""
        target_parts: list[str] = []
        damage_parts: list[str] = []
        for node in chain:
            su = _non_null(node.get("startup"))
            if su and not root_startup_raw:
                root_startup_raw = su
            tgt = _non_null(node.get("target")).strip(",")
            if tgt:
                target_parts.append(tgt)
            dmg = _non_null(node.get("damage")).strip(",").strip()
            if dmg:
                damage_parts.append(dmg)

        full_target = ",".join(target_parts)
        last_guarded_level = parse_last_guarded_hit_level(full_target)
        first_hit_level = parse_first_hit_level(full_target, fallback=last_guarded_level)
        notes = clean_notes(row.get("notes"))
        raw_name = html.unescape(_non_null(row.get("name")))
        move_name = raw_name or default_names.get(wavu_id, "")

        # Skip pure throws, non-attack stance entries, and explicit 10-hit combos
        if last_guarded_level == "throw" or _is_ten_hit_combo(move_name, notes):
            continue
        if not full_target and not clean_frame_raw(row.get("block")):
            continue

        blk_info = parse_block_punish_info(row.get("block"))
        is_punishable = bool(blk_info["is_punishable"])
        is_staple = wavu_id in effective_staples

        if include_all_punishable:
            if not (is_punishable or is_staple or not effective_staples):
                continue
        elif effective_staples and not is_staple:
            continue

        command, aliases = format_character_command(wavu_id, character)
        parent_id = _non_null(row.get("parent"))
        parent_command = (
            format_character_command(parent_id, character)[0] if parent_id else None
        )

        crush_raw = _non_null(row.get("crush"))
        root_crush_raw = _non_null(chain[0].get("crush")) if chain else crush_raw
        startup = parse_first_int(root_startup_raw) or 0

        on_hit_raw = clean_frame_raw(row.get("hit"))
        on_ch_raw = clean_frame_raw(row.get("ch"))
        on_hit = parse_first_int(on_hit_raw)
        on_ch = parse_first_int(on_ch_raw)
        if on_ch is None:
            on_ch = on_hit

        damage_raw = ",".join(damage_parts) if damage_parts else clean_frame_raw(row.get("damage"))
        damage = parse_damage(damage_raw)

        # Reach resolution: parent first, then self
        max_reach: float | None = None
        reach_source = "unknown"
        for ancestor in chain[:-1]:
            ar = parse_reach(ancestor.get("reach"))
            if ar is not None:
                max_reach = ar
                reach_source = "wavu_wiki_parent"
                break
        if max_reach is None:
            sr = parse_reach(row.get("reach"))
            if sr is not None:
                max_reach = sr
                reach_source = "wavu_wiki"

        tracks_cw_wavu, tracks_ccw_wavu = parse_wavu_tracking(
            row.get("tracksLeft"), row.get("tracksRight")
        )
        is_homing, is_power_crush, is_evasive = detect_flags(notes, crush=crush_raw)
        is_evasive_or_parry = detect_evasive_or_parry(
            notes, crush=root_crush_raw, is_evasive=is_evasive
        )

        forces_defender_crouch = _detect_defender_forced_crouch(
            block_forces_crouch=bool(blk_info["forces_defender_crouch"]),
            notes=notes,
        )
        punish_stance = (
            "crouching"
            if (last_guarded_level == "low" or forces_defender_crouch)
            else "standing"
        )
        opp_recovers_crouching = _detect_opp_recovers_crouching(
            command=command,
            notes=notes,
            crush=crush_raw,
            punish_stance=punish_stance,
        )
        punish_note = str(blk_info["punish_note"])
        if is_punishable and forces_defender_crouch and "강제 앉음" not in punish_note:
            extra = "가드 시 강제 앉음 (기상 딜캐)"
            punish_note = f"{punish_note}; {extra}" if punish_note else extra
        leo_punish = (
            compute_leo_punish_for_move(
                blk_info["punish_window"],
                punish_stance,
                leo_moves,
                opp_recovers_crouching=opp_recovers_crouching,
            )
            if is_punishable
            else []
        )

        records.append(
            {
                "move_id": next_id,
                "wavu_id": wavu_id,
                "character": character,
                "name": move_name,
                "command": command,
                "aliases": aliases,
                "parent_command": parent_command,
                "target": full_target,
                "startup": startup,
                "startup_raw": clean_frame_raw(root_startup_raw),
                "hit_level": last_guarded_level,
                "first_hit_level": first_hit_level,
                "max_reach": max_reach,
                "reach_source": reach_source,
                "on_block": blk_info["on_block"],
                "on_block_best": blk_info["on_block_best"],
                "block_raw": blk_info["block_raw"],
                "on_hit": on_hit,
                "on_ch": on_ch,
                "on_hit_raw": on_hit_raw,
                "on_ch_raw": on_ch_raw,
                "damage": damage,
                "damage_raw": damage_raw,
                "is_punishable": is_punishable,
                "punish_window": blk_info["punish_window"],
                "punish_window_min": blk_info["punish_window_min"],
                "punish_window_max": blk_info["punish_window_max"],
                "punish_bucket": blk_info["punish_bucket"],
                "punish_note": punish_note,
                "punish_stance": punish_stance,
                "forces_defender_crouch": forces_defender_crouch,
                "opp_recovers_crouching": opp_recovers_crouching,
                "leo_punish": leo_punish,
                "is_homing": is_homing,
                "is_power_crush": is_power_crush,
                "is_evasive": is_evasive,
                "is_evasive_or_parry": is_evasive_or_parry,
                "is_staple": is_staple,
                "tracks_cw": bool(is_homing or tracks_cw_wavu),
                "tracks_ccw": bool(is_homing or tracks_ccw_wavu),
                "notes": notes,
            }
        )
        next_id += 1

    return records


def summarize_punish_buckets(moves: list[dict[str, Any]]) -> dict[str, int]:
    """Count punishable moves by frame bracket ('10F', '11~12F', '13F', '14F', '15F+')."""
    counts = {bucket: 0 for bucket in PUNISH_BUCKET_ORDER}
    for m in moves:
        if not m.get("is_punishable"):
            continue
        bucket = m.get("punish_bucket") or classify_punish_bucket(m.get("punish_window"))
        if bucket in counts:
            counts[bucket] += 1
    return counts


def fetch_character_wavu_cargo(
    character: str, timeout: int = 15
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fetch full Wavu Wiki Cargo Move payload and patch metadata for any Tekken 8 character."""
    char_clean = character.strip()
    wavu_page = char_clean.replace(" ", "_")
    movelist_url = f"https://wavu.wiki/t/{wavu_page}_movelist"

    cargo_query = urllib.parse.urlencode(
        {
            "action": "cargoquery",
            "tables": "Move",
            "fields": "id,input,parent,name,target,startup,reach,block,hit,ch,damage,crush,tracksLeft,tracksRight,notes",
            "where": f"id LIKE '{char_clean}-%'",
            "limit": "500",
            "format": "json",
        }
    )
    cargo_url = f"{WAVU_API_URL}?{cargo_query}"
    cargo_payload = json.loads(fetch_text(cargo_url, timeout=timeout))
    if not cargo_payload.get("cargoquery"):
        raise RuntimeError(
            f"Wavu Wiki Cargo returned 0 moves for character {char_clean!r} ({cargo_url})"
        )

    patch_version = "unknown"
    source_last_modified = ""
    meta_query = urllib.parse.urlencode(
        {
            "action": "query",
            "titles": f"Patches (Tekken 8)|{char_clean} movelist",
            "prop": "revisions",
            "rvprop": "timestamp|content",
            "rvslots": "main",
            "format": "json",
            "formatversion": "2",
        }
    )
    try:
        meta_payload = json.loads(fetch_text(f"{WAVU_API_URL}?{meta_query}", timeout=timeout))
        for page in meta_payload.get("query", {}).get("pages", []):
            title = page.get("title", "")
            revs = page.get("revisions", [])
            if not revs:
                continue
            if title == "Patches (Tekken 8)":
                content = revs[0].get("slots", {}).get("main", {}).get("content", "")
                patch_version = parse_wavu_patch_version(content)
            elif title.lower() == f"{char_clean.lower()} movelist":
                source_last_modified = revs[0].get("timestamp", "")
    except Exception:  # noqa: BLE001
        pass

    meta = {
        "character": char_clean,
        "source_name": "Wavu Wiki",
        "source_url": movelist_url,
        "api_url": cargo_url,
        "patch_version": patch_version,
        "source_last_modified": source_last_modified,
    }
    return cargo_payload, meta


def sync_character_moves(
    character: str,
    *,
    output_path: str | Path | None = None,
    meta_path: str | Path | None = None,
    leo_moves_path: str | Path = DEFAULT_OUTPUT_PATH,
    cargo_fetcher: Callable[[str], tuple[dict[str, Any], dict[str, Any]]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Sync a full opponent character DB (100% punishable + key staples) with Leo punish mapping."""
    slug = re.sub(r"[^a-z0-9]+", "_", character.strip().lower()).strip("_")
    out_p = Path(output_path) if output_path is not None else PROJECT_ROOT / "data" / f"{slug}_moves.json"
    meta_p = Path(meta_path) if meta_path is not None else PROJECT_ROOT / "data" / f"{slug}_moves_meta.json"

    with Path(leo_moves_path).open("r", encoding="utf-8") as fh:
        leo_moves = json.load(fh)

    fetcher = cargo_fetcher or fetch_character_wavu_cargo
    cargo_payload, source_meta = fetcher(character)

    moves = build_character_moves_from_cargo(
        character,
        cargo_payload,
        leo_moves,
        include_all_punishable=True,
    )
    bucket_counts = summarize_punish_buckets(moves)
    punishable_count = sum(1 for m in moves if m.get("is_punishable"))

    meta = {
        **source_meta,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "move_count": len(moves),
        "punishable_count": punishable_count,
        "punish_window_counts": bucket_counts,
    }

    out_p.parent.mkdir(parents=True, exist_ok=True)
    with out_p.open("w", encoding="utf-8") as fh:
        json.dump(moves, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    meta_p.parent.mkdir(parents=True, exist_ok=True)
    with meta_p.open("w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    return moves, meta


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Sync Tekken 8 character frame data from Wavu Wiki / TekkenDocs."
    )
    parser.add_argument(
        "--char",
        default="Leo",
        help="Character name to sync (default: Leo; e.g. --char Jin -> data/jin_moves.json)",
    )
    parser.add_argument("--overrides", default=str(DEFAULT_OVERRIDES_PATH))
    parser.add_argument("--output", default=None)
    parser.add_argument("--meta", default=None)
    args = parser.parse_args()

    if args.char.strip().lower() == "leo":
        moves, meta, diffs = sync_leo_moves(
            overrides_path=args.overrides,
            output_path=args.output or DEFAULT_OUTPUT_PATH,
            meta_path=args.meta or DEFAULT_META_PATH,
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

    moves, meta = sync_character_moves(
        args.char,
        output_path=args.output,
        meta_path=args.meta,
    )
    buckets = meta["punish_window_counts"]
    print(f"Character   : {meta['character']}")
    print(f"Source      : {meta['source_name']} ({meta['source_url']})")
    print(f"Patch       : {meta['patch_version']}")
    print(f"Fetched At  : {meta['fetched_at']}")
    print(f"Total Moves : {meta['move_count']}")
    print(f"Punishable  : {meta['punishable_count']} (-10F 이하 전수 수록)")
    print(
        "Buckets     : "
        + ", ".join(f"{k}={buckets[k]}" for k in PUNISH_BUCKET_ORDER)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
