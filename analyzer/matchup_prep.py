"""Visual-cue opponent matchup prep builder with Okizeme.gg video and Wavu Wiki integration."""

from __future__ import annotations

import gzip
import html
import json
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from scripts.sync_frame_data import (
    PUNISH_BUCKET_ORDER,
    classify_punish_bucket,
    clean_frame_raw,
    clean_notes,
    compute_leo_punish_for_move,
    parse_block_punish_info,
    parse_first_int,
    parse_wavu_tracking,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WAVU_API_URL = "https://wavu.wiki/w/api.php"
OKIZEME_BASE_URL = "https://okizeme.gg"
USER_AGENT = "tekken8-analyzer/1.0 (+https://github.com/Rainyzoo/tekken8_analyzer)"

# Canonical display / Wavu / Okizeme slug aliases for common Tekken 8 character inputs
CHARACTER_ALIASES: dict[str, dict[str, str]] = {
    "armor king": {
        "display": "Armor King",
        "wavu_prefix": "Armor King",
        "wavu_page": "Armor_King",
        "okizeme_slug": "armor-king",
    },
    "armorking": {
        "display": "Armor King",
        "wavu_prefix": "Armor King",
        "wavu_page": "Armor_King",
        "okizeme_slug": "armor-king",
    },
    "devil jin": {
        "display": "Devil Jin",
        "wavu_prefix": "Devil Jin",
        "wavu_page": "Devil_Jin",
        "okizeme_slug": "devil-jin",
    },
    "deviljin": {
        "display": "Devil Jin",
        "wavu_prefix": "Devil Jin",
        "wavu_page": "Devil_Jin",
        "okizeme_slug": "devil-jin",
    },
    "jack 8": {
        "display": "Jack-8",
        "wavu_prefix": "Jack-8",
        "wavu_page": "Jack-8",
        "okizeme_slug": "jack-8",
    },
    "jack8": {
        "display": "Jack-8",
        "wavu_prefix": "Jack-8",
        "wavu_page": "Jack-8",
        "okizeme_slug": "jack-8",
    },
    "miary zo": {
        "display": "Miary Zo",
        "wavu_prefix": "Miary Zo",
        "wavu_page": "Miary_Zo",
        "okizeme_slug": "miary-zo",
    },
}

# General character weak-side fallback chart keyed by okizeme_slug.
# Value: (direction 'cw'|'ccw'|'both', display label)
# Tekken top-down standard: CW = SSL/SWL (1P Up), CCW = SSR/SWR (1P Down).
CHAR_DEFAULT_SIDESTEP: dict[str, tuple[str, str]] = {
    "alisa": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "anna": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "armor-king": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "asuka": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "azucena": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "bryan": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "claudio": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "clive": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "devil-jin": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "dragunov": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "eddy": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "fahkumram": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "feng": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "heihachi": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "hwoarang": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "jack-8": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "jin": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "jun": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "kazuya": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "king": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "kuma": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "lars": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "law": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "lee": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "leo": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "leroy": ("both", "양쪽 (기술별 상이 — 실측 권장)"),
    "lidia": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "lili": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "miary-zo": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "nina": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "panda": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "paul": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "raven": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "reina": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "shaheen": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
    "steve": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "victor": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "xiaoyu": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "yoshimitsu": ("ccw", "반시계 방향 (CCW/SSR — 1P 기준 아래)"),
    "zafina": ("cw", "시계 방향 (CW/SSL — 1P 기준 위)"),
}

EVASION_TAG_LABELS_KO: dict[str, str] = {
    "SSR": "반시계 횡신(SSR)",
    "SWR": "반시계 횡보(SWR)",
    "SSL": "시계 횡신(SSL)",
    "SWL": "시계 횡보(SWL)",
    "BOTH_SS": "양방향 횡신",
    "TRACKS_BOTH": "양쪽 추적",
}

USER_EVASION_TAG_LABELS_KO: dict[str, str] = {
    "SSR": "반시계(SSR)",
    "SWR": "반시계 횡보(SWR)",
    "SSL": "시계(SSL)",
    "SWL": "시계 횡보(SWL)",
    "BOTH_SS": "양방향 횡신",
    "TRACKS_BOTH": "양쪽 추적",
}

HIT_LEVEL_KO_SHORT = {
    "h": "상",
    "m": "중",
    "l": "하",
    "sm": "특중",
    "sl": "특하",
    "t": "잡기",
    "th": "잡기",
}

HIT_LEVEL_KO_SINGLE = {
    "h": "상단",
    "m": "중단",
    "l": "하단",
    "sm": "특중",
    "sl": "특하",
    "t": "잡기",
    "th": "잡기",
}


def resolve_character_names(character: str) -> dict[str, str]:
    """Resolve user character name into Wavu Cargo prefix, Wiki page, and Okizeme slug."""
    raw = re.sub(r"\s+", " ", (character or "").strip())
    if not raw:
        raise ValueError("Opponent character name must not be empty")

    key = raw.lower().replace("-", " ").replace("_", " ")
    key = re.sub(r"\s+", " ", key).strip()
    if key in CHARACTER_ALIASES:
        return dict(CHARACTER_ALIASES[key])

    words = [w.capitalize() if not w.isdigit() else w for w in key.split(" ")]
    display = " ".join(words)
    wavu_page = "_".join(words)
    okizeme_slug = "-".join(w.lower() for w in words)
    return {
        "display": display,
        "wavu_prefix": display,
        "wavu_page": wavu_page,
        "okizeme_slug": okizeme_slug,
    }


def get_default_sidestep_label(character_or_slug: str | None) -> str:
    """Return human-readable default weak sidestep label for an opponent character or slug."""
    if not character_or_slug:
        return "미확인"
    raw = str(character_or_slug).strip().lower().replace("_", "-").replace(" ", "-")
    entry = CHAR_DEFAULT_SIDESTEP.get(raw)
    if entry is None:
        try:
            slug = resolve_character_names(str(character_or_slug))["okizeme_slug"]
            entry = CHAR_DEFAULT_SIDESTEP.get(slug)
        except ValueError:
            entry = None
    return entry[1] if entry else "횡신 방향 미확인"


def explain_frame_notation(raw_frame: str | int | None, *, is_block: bool = True) -> str:
    """Translate Tekken frame notations (+11g, +31a (+10), +0d, +8c, -13) into concise Korean."""
    if raw_frame is None:
        return ""
    cleaned = clean_frame_raw(str(raw_frame))
    if not cleaned or cleaned == "-":
        return ""

    head = cleaned.split("(")[0].strip()
    main_match = re.match(r"^([+-]?\d+)(?:\s*~\s*[+-]?\d+)?\s*([a-zA-Z]+)?", head)
    eff_match = re.search(r"\(\s*([+-]?\d+)\s*\)", cleaned)
    eff_str = eff_match.group(1) if eff_match else None

    if not main_match:
        low = cleaned.lower()
        if "knd" in low or "down" in low:
            return "다운(KND) / 기상 심리"
        if "launch" in low or "cs" in low:
            return f"특수 히트 판정 ({cleaned})"
        return cleaned

    main_val = int(main_match.group(1))
    suffix = (main_match.group(2) or "").lower()
    signed_main = f"{main_val:+d}" if main_val != 0 else "+0"
    if head.lstrip().startswith("-0"):
        signed_main = "0"

    if suffix.startswith("g"):
        if is_block:
            if main_val >= 0:
                return f"상대 {signed_main}F 유리 (g: 가드 가능 — 개기면 피격, 막기는 가능)"
            return f"상대 {main_val}F (g: 가드 가능 구간)"
        return f"히트 시 상대 {signed_main}F 유리 (g: 다음 공격은 가드 가능)"

    if suffix.startswith("a"):
        eff_part = f" (괄호 {eff_str}: 밀림 감안 실질 이득)" if eff_str else ""
        return f"공중 띄우기/날림(a) {signed_main}F{eff_part}"

    if suffix.startswith("d"):
        if eff_str:
            return f"바닥 다운(d) {signed_main}F (괄호 {eff_str}: 밀림·기상 기준 실질 이득)"
        return f"바닥 다운(d) {signed_main}F / 기상 심리" if main_val != 0 else "바닥 다운(d) / 기상 심리"

    if suffix.startswith("c"):
        if main_val >= 0:
            return f"상대 {signed_main}F 유리 + 강제 앉힘(c)"
        if is_block and main_val <= -10:
            return f"가드 {main_val}F 불리 + 강제 앉힘(c) ({abs(main_val)}F 이하 딜캐)"
        return f"{main_val:+d}F + 강제 앉힘(c)"

    if is_block:
        if main_val <= -15:
            return f"가드 {main_val}F 큰 불리 (15F 띄우기 확정 딜캐 구간)"
        if main_val <= -10:
            return f"가드 {main_val}F 불리 ({abs(main_val)}F 이하 확정 딜캐 가능)"
        if main_val <= 0:
            return f"가드 {main_val}F 안전 (확정 딜캐 불가 — 턴 회복)"
        return f"상대 가드 이득 {main_val:+d}F (개기기 금지 — 프레임 트랩 주의)"

    eff_part = f" (괄호 {eff_str}: 밀림 감안 실질 이득)" if eff_str else ""
    if main_val >= 10:
        return f"히트 시 상대 {main_val:+d}F 강유리{eff_part} (추가타/강심리 주의)"
    if main_val >= 1:
        return f"히트 시 상대 {main_val:+d}F 유리{eff_part}"
    if main_val < 0:
        return f"히트 시 상대 {main_val}F 불리{eff_part}"
    return f"히트 시 0F (동등){eff_part}"


def format_user_evasion_hint(tags: list[str], note: str = "") -> str:
    """Format user-verified SQLite evasion tags into a concise '<direction> · 내 실측' hint."""
    clean_tags = [str(t).strip().upper() for t in (tags or []) if str(t).strip()]
    clean_note = str(note or "").strip()

    if "TRACKS_BOTH" in clean_tags:
        return "양쪽 추적 · 내 실측"
    if clean_tags == ["BOTH_SS"]:
        return "양방향 횡신 · 내 실측"
    if clean_tags:
        parts = [USER_EVASION_TAG_LABELS_KO.get(t, t) for t in clean_tags]
        return f"{'/'.join(parts)} · 내 실측"
    if clean_note:
        return "메모 기록 · 내 실측"
    return ""


def parse_sidestep_notes(notes: str | None) -> dict[str, Any] | None:
    """Parse Wavu Wiki notes mentioning SSR/SWR/SSL/SWL weakness or tracking."""
    raw = str(notes or "").strip()
    if not raw:
        return None

    weak_tokens: list[str] = []
    tracked_cw = False
    tracked_ccw = False
    tracks_both = False

    def _add_weak(tok: str) -> None:
        if tok not in weak_tokens:
            weak_tokens.append(tok)

    clauses = [c.strip() for c in re.split(r"[;\n]+", raw) if c.strip()]
    for clause in clauses:
        low = clause.lower()
        if any(p in low for p in ("tracks both", "cannot be sidestepped", "unsteppable")):
            tracks_both = True
            continue

        found_tokens = [tok.upper() for tok in re.findall(r"\b(SWR|SWL|SSR|SSL)\b", clause, re.I)]
        if "right sidewalk" in low or "sidewalk right" in low:
            found_tokens.append("SWR")
        if "left sidewalk" in low or "sidewalk left" in low:
            found_tokens.append("SWL")
        if ("right sidestep" in low or "sidestep right" in low) and "SSR" not in found_tokens:
            found_tokens.append("SSR")
        if ("left sidestep" in low or "sidestep left" in low) and "SSL" not in found_tokens:
            found_tokens.append("SSL")

        is_weak_clause = any(
            kw in low
            for kw in (
                "weak",
                "whiff",
                "steppable",
                "walkable",
                "evad",
                "avoid",
                "loses to",
                "can be sidestep",
                "can be sidewalk",
            )
        )
        is_track_clause = any(
            kw in low
            for kw in (
                "track",
                "catch",
                "pseudo homing",
                "pseudo-homing",
            )
        )

        if is_weak_clause and not is_track_clause:
            for tok in found_tokens:
                _add_weak(tok)
            if not found_tokens:
                if "cw" in re.findall(r"\bcw\b", low):
                    _add_weak("SSL")
                if "ccw" in re.findall(r"\bccw\b", low):
                    _add_weak("SSR")
        elif is_track_clause:
            has_cw = any(t in ("SSR", "SWR") for t in found_tokens) or "right" in low
            has_ccw = any(t in ("SSL", "SWL") for t in found_tokens) or "left" in low
            if has_cw and has_ccw:
                tracks_both = True
            elif has_cw:
                tracked_cw = True
            elif has_ccw:
                tracked_ccw = True

    if weak_tokens:
        if set(weak_tokens) == {"SSR", "SSL"}:
            hint = "양방향 횡신 · Wavu"
        else:
            labels = [EVASION_TAG_LABELS_KO.get(t, t) for t in weak_tokens]
            hint = f"{'/'.join(labels)} · Wavu"
        return {
            "sidestep_hint": hint,
            "sidestep_source": "wavu_notes",
            "evasion_tags": weak_tokens,
            "tracked_cw": tracked_cw,
            "tracked_ccw": tracked_ccw,
        }

    if tracks_both:
        return {
            "sidestep_hint": "양쪽 추적 · Wavu",
            "sidestep_source": "wavu_notes",
            "evasion_tags": ["TRACKS_BOTH"],
            "tracked_cw": True,
            "tracked_ccw": True,
        }

    if tracked_cw or tracked_ccw:
        return {
            "sidestep_hint": (
                "시계 횡신(SSL) · Wavu"
                if tracked_cw
                else "반시계 횡신(SSR) · Wavu"
            ),
            "sidestep_source": "wavu_notes",
            "evasion_tags": ["SSL"] if tracked_cw else ["SSR"],
            "tracked_cw": tracked_cw,
            "tracked_ccw": tracked_ccw,
        }

    return None


def infer_sidestep_info(move: dict[str, Any], char_slug: str = "") -> dict[str, Any]:
    """Infer concise '<direction> · <source>' sidestep hint and provenance."""
    if move.get("is_homing"):
        return {
            "sidestep_hint": "횡 불가 · Wavu(호밍)",
            "sidestep_source": "homing",
            "evasion_tags": ["TRACKS_BOTH"],
            "evasion_note": "",
        }

    cw_val = move.get("tracks_cw")
    ccw_val = move.get("tracks_ccw")

    note_info = parse_sidestep_notes(move.get("notes"))
    if note_info is not None:
        # If notes only stated one-side tracking, check if numeric Cargo tracking catches the opposite side too
        if note_info["evasion_tags"] == ["SSL"] and cw_val is True:
            return {
                "sidestep_hint": "양쪽 추적 · Wavu",
                "sidestep_source": "wavu_notes",
                "evasion_tags": ["TRACKS_BOTH"],
                "evasion_note": "",
            }
        if note_info["evasion_tags"] == ["SSR"] and ccw_val is True:
            return {
                "sidestep_hint": "양쪽 추적 · Wavu",
                "sidestep_source": "wavu_notes",
                "evasion_tags": ["TRACKS_BOTH"],
                "evasion_note": "",
            }
        return {
            "sidestep_hint": note_info["sidestep_hint"],
            "sidestep_source": "wavu_notes",
            "evasion_tags": list(note_info["evasion_tags"]),
            "evasion_note": "",
        }

    if cw_val is not None or ccw_val is not None:
        if cw_val is True and ccw_val is True:
            return {
                "sidestep_hint": "양쪽 추적 · Wavu",
                "sidestep_source": "wavu_tracking",
                "evasion_tags": ["TRACKS_BOTH"],
                "evasion_note": "",
            }
        if cw_val is True:
            return {
                "sidestep_hint": "반시계(SSR) · Wavu",
                "sidestep_source": "wavu_tracking",
                "evasion_tags": ["SSR"],
                "evasion_note": "",
            }
        if ccw_val is True:
            return {
                "sidestep_hint": "시계(SSL) · Wavu",
                "sidestep_source": "wavu_tracking",
                "evasion_tags": ["SSL"],
                "evasion_note": "",
            }
        if cw_val is False and ccw_val is False:
            return {
                "sidestep_hint": "양방향 횡신 · Wavu",
                "sidestep_source": "wavu_tracking",
                "evasion_tags": ["BOTH_SS"],
                "evasion_note": "",
            }
        if cw_val is False:
            return {
                "sidestep_hint": "시계(SSL) · Wavu",
                "sidestep_source": "wavu_tracking",
                "evasion_tags": ["SSL"],
                "evasion_note": "",
            }
        if ccw_val is False:
            return {
                "sidestep_hint": "반시계(SSR) · Wavu",
                "sidestep_source": "wavu_tracking",
                "evasion_tags": ["SSR"],
                "evasion_note": "",
            }

    slug = (char_slug or "").strip().lower().replace("_", "-").replace(" ", "-")
    default_entry = CHAR_DEFAULT_SIDESTEP.get(slug)
    if default_entry is not None:
        dir_code, _full = default_entry
        if dir_code == "both":
            hint = "양쪽(기술별 상이) · 미확인"
        elif dir_code == "cw":
            hint = "시계(SSL) · 미확인"
        else:
            hint = "반시계(SSR) · 미확인"
        return {
            "sidestep_hint": hint,
            "sidestep_source": "char_default",
            "evasion_tags": [],
            "evasion_note": "",
        }

    return {
        "sidestep_hint": "미확인",
        "sidestep_source": "unknown",
        "evasion_tags": [],
        "evasion_note": "",
    }


def _fetch_text(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json,text/html,*/*",
            "Accept-Encoding": "gzip",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return raw.decode("utf-8", errors="replace")


def normalize_prep_command(command: str | None) -> str:
    """Normalize command notation across Wavu Wiki and Okizeme.gg for matching."""
    text = html.unescape(str(command or ""))
    text = text.replace("\u200b", "").strip()
    if not text:
        return ""

    # Strip '<Char>-' prefix when passed a full Wavu ID
    match = re.match(r"^([A-Za-z0-9_ .-]+?)-(.+)$", text)
    if match and not any(ch in match.group(1) for ch in "+,"):
        text = match.group(2)

    text = re.sub(r"\$\{justframe\}", ":", text, flags=re.IGNORECASE)
    text = text.lower().replace(" ", "")
    text = text.replace("f,f,f", "fff").replace("f,f", "ff")
    text = text.replace("ws+", "ws").replace("fc.", "fc")
    return text


def format_display_command(command: str | None) -> str:
    """Format raw Wavu command cleanly for Markdown reports."""
    text = html.unescape(str(command or "")).replace("\u200b", "").strip()
    text = re.sub(r"\$\{justframe\}", ":", text, flags=re.IGNORECASE)
    return text


def encode_okizeme_command(command: str) -> str:
    """Encode Okizeme move command using Okizeme.gg's route-safe character rules (also safe for Markdown)."""
    # Okizeme keeps , + : - ~ . _ / * [ ] literal, while escaping spaces, parens, ?, #, etc.
    return urllib.parse.quote(command, safe=",+:-~._/*[]")


def build_okizeme_move_url(slug: str, okizeme_command: str) -> str:
    """Build direct Okizeme.gg move detail & video player URL."""
    return f"{OKIZEME_BASE_URL}/database/{slug}/{encode_okizeme_command(okizeme_command)}"


def build_wavu_anchor_url(wavu_page: str, wavu_id: str) -> str:
    """Build Wavu Wiki movelist anchor fallback URL."""
    frag = urllib.parse.quote(wavu_id, safe=":-_.~+,")
    return f"https://wavu.wiki/t/{wavu_page}_movelist#{frag}"


def parse_okizeme_moves(raw_moves: list[dict[str, Any]], slug: str) -> dict[str, Any]:
    """Build lookup indices from Okizeme.gg /api/<slug> JSON list."""
    by_exact_wavu_id: dict[str, dict[str, Any]] = {}
    by_exact_command: dict[str, dict[str, Any]] = {}
    by_wavu_id: dict[str, dict[str, Any]] = {}
    by_norm_command: dict[str, dict[str, Any]] = {}
    by_norm_wavu_cmd: dict[str, dict[str, Any]] = {}
    moves_list: list[dict[str, Any]] = []

    for item in raw_moves:
        if not isinstance(item, dict):
            continue
        cmd = str(item.get("command") or "").strip()
        wavu_id = str(item.get("wavu_id") or "").strip()
        if not cmd and not wavu_id:
            continue

        route_cmd = cmd or (wavu_id.split("-", 1)[1] if "-" in wavu_id else wavu_id)
        tags_raw = str(item.get("tags") or "").strip()
        tags = [tok.strip().lower() for tok in tags_raw.split() if tok.strip()]

        entry = {
            "command": cmd,
            "wavu_id": wavu_id,
            "tags": tags,
            "video_url": build_okizeme_move_url(slug, route_cmd),
        }
        moves_list.append(entry)

        if wavu_id:
            by_exact_wavu_id.setdefault(wavu_id, entry)
            by_wavu_id.setdefault(wavu_id.lower(), entry)
            norm_wid = normalize_prep_command(wavu_id)
            if norm_wid:
                by_norm_wavu_cmd.setdefault(norm_wid, entry)
        if cmd:
            by_exact_command.setdefault(cmd, entry)
            norm_cmd = normalize_prep_command(cmd)
            if norm_cmd:
                by_norm_command.setdefault(norm_cmd, entry)

    return {
        "available": True,
        "error": None,
        "slug": slug,
        "character_url": f"{OKIZEME_BASE_URL}/database/{slug}",
        "total_okizeme_moves": len(moves_list),
        "by_exact_wavu_id": by_exact_wavu_id,
        "by_exact_command": by_exact_command,
        "by_wavu_id": by_wavu_id,
        "by_norm_command": by_norm_command,
        "by_norm_wavu_cmd": by_norm_wavu_cmd,
    }


def fetch_okizeme_videos(character: str, timeout: int = 15) -> dict[str, Any]:
    """Fetch character move index & video links from Okizeme.gg JSON API with graceful fallback."""
    names = resolve_character_names(character)
    slug = names["okizeme_slug"]
    character_url = f"{OKIZEME_BASE_URL}/database/{slug}"
    api_url = f"{OKIZEME_BASE_URL}/api/{slug}"

    try:
        payload_text = _fetch_text(api_url, timeout=timeout)
        raw_moves = json.loads(payload_text)
        if not isinstance(raw_moves, list):
            raise ValueError(f"Unexpected Okizeme API payload type: {type(raw_moves).__name__}")
        return parse_okizeme_moves(raw_moves, slug)
    except Exception as exc:  # noqa: BLE001
        return {
            "available": False,
            "error": f"{type(exc).__name__}: {exc}",
            "slug": slug,
            "character_url": character_url,
            "total_okizeme_moves": 0,
            "by_exact_wavu_id": {},
            "by_exact_command": {},
            "by_wavu_id": {},
            "by_norm_command": {},
            "by_norm_wavu_cmd": {},
        }


def fetch_okizeme_presigned_url(
    slug: str, command: str, timeout: int = 10
) -> str | None:
    """Optionally resolve short-lived Okizeme CDN .mp4 presigned URL for a specific move."""
    api_url = f"{OKIZEME_BASE_URL}/api/{slug}/{encode_okizeme_command(command)}"
    try:
        payload = json.loads(_fetch_text(api_url, timeout=timeout))
        url = payload.get("presignedUrl")
        return str(url) if url else None
    except Exception:  # noqa: BLE001
        return None


def _tokenize_target(raw_target: str | None) -> list[str]:
    text = html.unescape(str(raw_target or "")).strip()
    if not text or text.lower() == "none":
        return []
    tokens: list[str] = []
    for raw_tok in text.split(","):
        tok = raw_tok.strip().lower()
        if not tok:
            continue
        # Handle notation like "t(a)", "th(h)", "h(c)", "m!", "h!"
        tok = re.sub(r"\([^)]*\)", "", tok).replace("!", "").strip()
        if not tok:
            continue
        if tok in HIT_LEVEL_KO_SHORT:
            tokens.append(tok)
        elif tok.startswith("sl"):
            tokens.append("sl")
        elif tok.startswith("sm"):
            tokens.append("sm")
        elif tok.startswith("th") or tok.startswith("t"):
            tokens.append("t")
        elif tok.startswith("l"):
            tokens.append("l")
        elif tok.startswith("m"):
            tokens.append("m")
        elif tok.startswith("h"):
            tokens.append("h")
    return tokens


def format_hit_levels_ko(raw_target: str | None) -> str:
    """Convert Wavu target notation (e.g. 'h,m,m', 'l') to Korean strike labels ('상-중-중 (3타)')."""
    tokens = _tokenize_target(raw_target)
    if not tokens:
        return "특수/기타"
    if len(tokens) == 1:
        label = HIT_LEVEL_KO_SINGLE.get(tokens[0], tokens[0])
        return f"{label} (1타)"
    parts = [HIT_LEVEL_KO_SHORT.get(tok, tok) for tok in tokens]
    return f"{'-'.join(parts)} ({len(tokens)}타)"


def _classify_single_hit_level(token: str | None) -> str:
    if not token:
        return ""
    if token == "h":
        return "high"
    if token == "m":
        return "mid"
    if token == "l":
        return "low"
    if token == "sm":
        return "special_mid"
    if token == "sl":
        return "special_low"
    if token in ("t", "th"):
        return "throw"
    return ""


def _parse_forces_defender_crouch(block_raw: str) -> bool:
    cleaned = block_raw.strip().lower()
    return bool(re.search(r"[+-]?\d+\s*c\b", cleaned))


def _parse_opp_recovers_crouching(
    crush_clean: str, notes: str, tags: list[str]
) -> bool:
    crush_l = crush_clean.lower()
    notes_l = notes.lower()
    # Unbounded cs<N>~ (no ending frame, e.g. cs8~ or cs1~) stays crouching through recovery
    if re.search(r"\bcs\d+~(?=$|\s|;)", crush_l):
        return True
    if any(re.fullmatch(r"cs\d+~", t) for t in tags):
        return True
    return ("enter fc" in notes_l) or ("recovers crouching" in notes_l)


def extract_visual_cues(move: dict[str, Any]) -> list[str]:
    """Extract concise Korean visual-cue tags from move notes, crush, and Okizeme tags."""
    cues: list[str] = []
    notes = str(move.get("notes") or "")
    notes_l = notes.lower()
    note_items = [part.strip().lower() for part in notes.split(";") if part.strip()]
    crush_l = str(move.get("crush") or "").lower()
    tags = [str(t).lower() for t in (move.get("okizeme_tags") or [])]

    def _add(tag: str) -> None:
        if tag not in cues:
            cues.append(tag)

    is_heat_engager = ("heat engager" in notes_l) or ("he" in tags)
    is_heat_burst = ("heat burst" in notes_l) or ("hb" in tags)
    is_heat_smash = ("heat smash" in notes_l) or ("hs" in tags)
    is_power_crush = (
        bool(re.search(r"\bpc\d", crush_l))
        or any(t.startswith("pc") for t in tags)
        or any(item.startswith("power crush") for item in note_items)
    )
    is_rage_art = ("rage art" in notes_l) or str(move.get("command") or "").lower().startswith("r.")
    is_homing = ("hom" in tags) or any(item.startswith("homing") for item in note_items)
    is_tornado = ("tornado" in notes_l) or ("trn" in tags)
    is_guard_break = ("guard break" in notes_l) or ("gb" in tags)
    has_stance = any(
        item.startswith(("enter ", "transition")) or "stance" in item
        for item in note_items
    )

    if is_rage_art:
        _add("레이지 아츠(연출)")
    if is_heat_engager:
        _add("히트 발동(붉은 돌진)")
    if is_heat_burst:
        _add("히트 버스트(백열 충격)")
    if is_heat_smash:
        _add("히트 스매시(연타/강압박)")
    if is_power_crush and not is_rage_art:
        _add("아머기(하얀 갑옷)")
    if is_homing:
        _add("호밍(파란 궤적)")
    if is_tornado:
        _add("토네이도")
    if is_guard_break:
        _add("가드 브레이크(가불 압박)")
    if has_stance:
        _add("자세 이행")
    if move.get("forces_defender_crouch"):
        _add("가드 시 강제 앉음")
    if move.get("opp_recovers_crouching"):
        _add("상대 앉아 회복")
    if str(move.get("block_raw") or "").strip().lower().endswith("g"):
        _add("가드 가능(+g)")

    return cues


def parse_wavu_opponent_cargo(
    payload: dict[str, Any],
    character_names: dict[str, str],
    okizeme_index: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse Wavu Wiki Cargo Move rows for any opponent and merge Okizeme.gg video URLs."""
    raw_rows = [
        item["title"]
        for item in payload.get("cargoquery", [])
        if isinstance(item, dict) and "title" in item
    ]
    by_id: dict[str, dict[str, Any]] = {
        str(r["id"]): r for r in raw_rows if r.get("id") and str(r["id"]) != "None"
    }

    wavu_prefix = character_names["wavu_prefix"]
    wavu_page = character_names["wavu_page"]
    oki = okizeme_index or {
        "available": False,
        "error": None,
        "character_url": f"{OKIZEME_BASE_URL}/database/{character_names['okizeme_slug']}",
        "by_exact_wavu_id": {},
        "by_exact_command": {},
        "by_wavu_id": {},
        "by_norm_command": {},
        "by_norm_wavu_cmd": {},
    }

    parsed_moves: list[dict[str, Any]] = []
    matched_count = 0

    for row in raw_rows:
        wavu_id = str(row.get("id") or "").strip()
        if not wavu_id or wavu_id == "None":
            continue

        # Reconstruct parent -> child chain for complete multi-hit target and 1st-hit startup
        chain: list[dict[str, Any]] = []
        visited: set[str] = set()
        curr: dict[str, Any] | None = row
        while curr is not None:
            cid = str(curr.get("id") or "").strip()
            if cid in visited:
                break
            if cid:
                visited.add(cid)
            chain.append(curr)
            pid = str(curr.get("parent") or "").strip()
            curr = by_id.get(pid) if pid and pid != "None" else None
        chain.reverse()

        root_startup_raw = ""
        target_parts: list[str] = []
        for node in chain:
            su = str(node.get("startup") or "").strip()
            if su and su != "None" and not root_startup_raw:
                root_startup_raw = su
            tgt = str(node.get("target") or "").strip().strip(",")
            if tgt and tgt != "None":
                target_parts.append(tgt)

        full_target = ",".join(target_parts)
        target_tokens = _tokenize_target(full_target)

        if wavu_id.lower().startswith(wavu_prefix.lower() + "-"):
            raw_cmd = wavu_id[len(wavu_prefix) + 1 :]
        elif "-" in wavu_id:
            raw_cmd = wavu_id.split("-", 1)[1]
        else:
            raw_cmd = str(row.get("input") or wavu_id).strip()

        display_cmd = format_display_command(raw_cmd)
        norm_cmd = normalize_prep_command(raw_cmd)

        parent_id = str(row.get("parent") or "").strip()
        parent_cmd: str | None = None
        if parent_id and parent_id != "None":
            parent_cmd = (
                format_display_command(parent_id.split("-", 1)[1])
                if "-" in parent_id
                else format_display_command(parent_id)
            )

        raw_name = html.unescape(str(row.get("name") or "")).strip()
        name = "" if raw_name.lower() == "none" else raw_name

        startup_clean = clean_frame_raw(root_startup_raw)
        startup = parse_first_int(startup_clean)
        block_raw = clean_frame_raw(row.get("block"))
        on_block = parse_first_int(block_raw)
        hit_raw = clean_frame_raw(row.get("hit"))
        ch_raw = clean_frame_raw(row.get("ch"))
        crush = clean_notes(row.get("crush"))
        notes = clean_notes(row.get("notes"))

        oki_match = (
            oki.get("by_exact_wavu_id", {}).get(wavu_id)
            or oki.get("by_exact_command", {}).get(raw_cmd)
            or oki.get("by_exact_command", {}).get(display_cmd)
            or oki["by_wavu_id"].get(wavu_id.lower())
            or oki["by_norm_command"].get(norm_cmd)
            or oki["by_norm_wavu_cmd"].get(norm_cmd)
        )
        fallback_wavu_url = build_wavu_anchor_url(wavu_page, wavu_id)
        fallback_oki_url = str(oki["character_url"])

        if oki_match is not None:
            matched_count += 1
            video_url = str(oki_match["video_url"])
            video_source = "okizeme"
            okizeme_command = str(oki_match["command"])
            okizeme_tags = list(oki_match.get("tags") or [])
        else:
            video_url = fallback_wavu_url
            video_source = "fallback"
            okizeme_command = None
            okizeme_tags = []

        notes_l = notes.lower()
        note_items = [p.strip().lower() for p in notes.split(";") if p.strip()]
        crush_l = crush.lower()

        is_heat_engager = ("heat engager" in notes_l) or ("he" in okizeme_tags)
        is_heat_burst = ("heat burst" in notes_l) or ("hb" in okizeme_tags)
        is_heat_smash = ("heat smash" in notes_l) or ("hs" in okizeme_tags)
        is_power_crush = (
            bool(re.search(r"\bpc\d", crush_l))
            or any(t.startswith("pc") for t in okizeme_tags)
            or any(item.startswith("power crush") for item in note_items)
        )
        is_rage_art = ("rage art" in notes_l) or display_cmd.lower().startswith("r.")
        is_homing = ("hom" in okizeme_tags) or any(
            item.startswith("homing") for item in note_items
        )
        is_tornado = ("tornado" in notes_l) or ("trn" in okizeme_tags)
        is_guard_break = ("guard break" in notes_l) or ("gb" in okizeme_tags)
        has_stance_transition = any(
            item.startswith(("enter ", "transition")) or "stance" in item
            for item in note_items
        )

        forces_defender_crouch = _parse_forces_defender_crouch(block_raw)
        opp_recovers_crouching = _parse_opp_recovers_crouching(
            crush, notes, okizeme_tags
        )

        first_hit_level = _classify_single_hit_level(
            target_tokens[0] if target_tokens else None
        )
        hit_level = _classify_single_hit_level(
            target_tokens[-1] if target_tokens else None
        )

        tracks_cw_num, tracks_ccw_num = parse_wavu_tracking(
            row.get("tracksLeft"), row.get("tracksRight")
        )

        move_entry: dict[str, Any] = {
            "wavu_id": wavu_id,
            "command": display_cmd,
            "norm_command": norm_cmd,
            "name": name,
            "parent_command": parent_cmd,
            "target_raw": full_target,
            "hit_level": hit_level,
            "first_hit_level": first_hit_level,
            "hit_count": len(target_tokens),
            "hit_levels_ko": format_hit_levels_ko(full_target),
            "startup": startup,
            "startup_raw": startup_clean,
            "on_block": on_block,
            "block_raw": block_raw,
            "hit_raw": hit_raw,
            "ch_raw": ch_raw,
            "crush": crush,
            "notes": notes,
            "tracks_cw": tracks_cw_num,
            "tracks_ccw": tracks_ccw_num,
            "forces_defender_crouch": forces_defender_crouch,
            "opp_recovers_crouching": opp_recovers_crouching,
            "is_heat_engager": is_heat_engager,
            "is_heat_burst": is_heat_burst,
            "is_heat_smash": is_heat_smash,
            "is_power_crush": is_power_crush,
            "is_rage_art": is_rage_art,
            "is_homing": is_homing,
            "is_tornado": is_tornado,
            "is_guard_break": is_guard_break,
            "has_stance_transition": has_stance_transition,
            "video_url": video_url,
            "video_source": video_source,
            "okizeme_command": okizeme_command,
            "okizeme_tags": okizeme_tags,
            "fallback_wavu_url": fallback_wavu_url,
            "fallback_okizeme_char_url": fallback_oki_url,
        }
        ss_info = infer_sidestep_info(move_entry, character_names["okizeme_slug"])
        move_entry.update(ss_info)
        move_entry["block_hint"] = explain_frame_notation(
            block_raw or (f"{on_block:+d}" if on_block is not None else ""),
            is_block=True,
        )
        move_entry["hit_hint"] = explain_frame_notation(hit_raw, is_block=False)
        move_entry["visual_cues"] = extract_visual_cues(move_entry)
        parsed_moves.append(move_entry)

    total = len(parsed_moves)
    match_rate = round((matched_count / total) * 100.0, 1) if total else 0.0
    meta = {
        "opponent": character_names["display"],
        "wavu_prefix": wavu_prefix,
        "wavu_movelist_url": f"https://wavu.wiki/t/{wavu_page}_movelist",
        "okizeme_character_url": str(oki["character_url"]),
        "okizeme_available": bool(oki.get("available")),
        "okizeme_error": oki.get("error"),
        "default_sidestep": get_default_sidestep_label(character_names["okizeme_slug"]),
        "total_moves": total,
        "matched_count": matched_count,
        "match_rate": match_rate,
    }
    return parsed_moves, meta


def fetch_opponent_moves(
    character: str, timeout: int = 15
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch opponent move table from Wavu Wiki Cargo API and attach Okizeme.gg video links."""
    names = resolve_character_names(character)
    query = urllib.parse.urlencode(
        {
            "action": "cargoquery",
            "tables": "Move",
            "fields": "id,input,parent,name,target,startup,block,hit,ch,crush,tracksLeft,tracksRight,notes",
            "where": f"id LIKE '{names['wavu_prefix']}-%'",
            "limit": "500",
            "format": "json",
        }
    )
    cargo_url = f"{WAVU_API_URL}?{query}"
    cargo_payload = json.loads(_fetch_text(cargo_url, timeout=timeout))
    if not cargo_payload.get("cargoquery"):
        raise RuntimeError(
            f"Wavu Wiki Cargo returned 0 moves for opponent {names['display']!r} ({cargo_url})"
        )

    oki_index = fetch_okizeme_videos(names["display"], timeout=timeout)
    return parse_wavu_opponent_cargo(cargo_payload, names, okizeme_index=oki_index)


def _recommend_leo_punishes(
    minus_frames: int,
    leo_moves: list[dict[str, Any]],
    *,
    guard_stance: str = "standing",
    opp_recovers_crouching: bool = False,
) -> list[dict[str, Any]]:
    """Pick top Leo canonical punish options fitting window, stance, and crouch recovery."""
    window = abs(int(minus_frames))
    if window < 10:
        return []

    target_stance = "ws" if guard_stance == "crouching" else "standing"
    allowed_stances = ("ws", "crouching") if target_stance == "ws" else ("standing",)
    candidates = [
        m
        for m in leo_moves
        if m.get("can_punish") is True
        and str(m.get("stance", "standing")).lower() in allowed_stances
        and int(m.get("startup", 999)) <= window
        and (
            not (target_stance == "standing" and opp_recovers_crouching)
            or str(m.get("first_hit_level") or m.get("hit_level") or "mid").lower()
            != "high"
        )
    ]
    # Prefer highest-startup (highest reward) canonical punishes first, keeping 2-3 clear picks
    candidates.sort(
        key=lambda m: (
            -int(m.get("startup", 0)),
            -int(m.get("on_hit", 0)),
            int(m.get("move_id", 999)),
        )
    )

    # Deduplicate same startup slot except distinct key roles (max 3 total)
    picked: list[dict[str, Any]] = []
    for m in candidates:
        picked.append(m)
        if len(picked) >= 3:
            break
    return picked


def _format_punish_labels(punishes: list[dict[str, Any]]) -> str:
    if not punishes:
        return "-"
    return ", ".join(f"`{m['command']}`({m['startup']}F)" for m in punishes)


def _variant_penalty(command: str) -> int:
    """Push Rage/Heat/OTG duplicate variants behind base neutral moves when tie-breaking."""
    cmd_u = command.upper()
    if cmd_u.startswith("OTG."):
        return 3
    if ".WAR." in cmd_u or ",WAR." in cmd_u or cmd_u.startswith("WAR."):
        return 2
    if cmd_u.startswith("R."):
        return 2
    if cmd_u.startswith("H."):
        return 1
    return 0


def load_local_character_moves(
    character: str,
    *,
    data_dir: str | Path | None = None,
) -> list[dict[str, Any]] | None:
    """Load pre-synced local character DB (e.g. data/jin_moves.json) if available."""
    slug = re.sub(r"[^a-z0-9]+", "_", character.strip().lower()).strip("_")
    if not slug or slug == "leo":
        return None
    base_dir = Path(data_dir) if data_dir is not None else (PROJECT_ROOT / "data")
    candidate = base_dir / f"{slug}_moves.json"
    if not candidate.is_file():
        return None
    with candidate.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, list) else None


def _convert_local_move_to_prep_row(
    local_move: dict[str, Any],
    char_names: dict[str, str],
) -> dict[str, Any]:
    """Convert a data/<char>_moves.json record into a matchup_prep-compatible move dict."""
    wavu_id = str(local_move.get("wavu_id") or "")
    wavu_url = (
        f"https://wavu.wiki/t/{char_names['wavu_page']}_movelist#{urllib.parse.quote(wavu_id)}"
        if wavu_id
        else f"https://wavu.wiki/t/{char_names['wavu_page']}_movelist"
    )
    oki_char_url = f"{OKIZEME_BASE_URL}/database/{char_names['okizeme_slug']}"
    target_str = str(local_move.get("target") or local_move.get("hit_level") or "mid")
    target_tokens = _tokenize_target(target_str)
    hit_levels_ko = format_hit_levels_ko(target_tokens) if target_tokens else str(local_move.get("hit_level") or "-")

    row: dict[str, Any] = {
        "wavu_id": wavu_id,
        "command": str(local_move.get("command") or ""),
        "aliases": list(local_move.get("aliases") or []),
        "name": str(local_move.get("name") or ""),
        "parent_command": local_move.get("parent_command"),
        "target_raw": target_str,
        "hit_levels_ko": hit_levels_ko,
        "hit_level": str(local_move.get("hit_level") or "mid"),
        "first_hit_level": str(local_move.get("first_hit_level") or local_move.get("hit_level") or "mid"),
        "hit_count": max(1, len(target_tokens)),
        "startup": local_move.get("startup"),
        "startup_raw": str(local_move.get("startup_raw") or f"i{local_move.get('startup', '')}"),
        "on_block": local_move.get("on_block"),
        "block_raw": str(local_move.get("block_raw") or ""),
        "on_hit": local_move.get("on_hit"),
        "hit_raw": str(local_move.get("on_hit_raw") or ""),
        "on_ch": local_move.get("on_ch"),
        "ch_raw": str(local_move.get("on_ch_raw") or ""),
        "is_punishable": bool(local_move.get("is_punishable", False)),
        "punish_window": local_move.get("punish_window"),
        "punish_window_min": local_move.get("punish_window_min"),
        "punish_window_max": local_move.get("punish_window_max"),
        "punish_bucket": local_move.get("punish_bucket"),
        "punish_note": str(local_move.get("punish_note") or ""),
        "punish_stance": str(local_move.get("punish_stance") or "standing"),
        "forces_defender_crouch": bool(local_move.get("forces_defender_crouch", False)),
        "opp_recovers_crouching": bool(local_move.get("opp_recovers_crouching", False)),
        "leo_punish": list(local_move.get("leo_punish") or []),
        "is_homing": bool(local_move.get("is_homing", False)),
        "is_power_crush": bool(local_move.get("is_power_crush", False)),
        "is_heat_engager": "heat engager" in str(local_move.get("notes") or "").lower(),
        "is_heat_burst": False,
        "is_rage_art": "rage art" in str(local_move.get("notes") or "").lower()
        or str(local_move.get("command") or "").upper().startswith("R."),
        "tracks_cw": bool(local_move.get("tracks_cw", False)),
        "tracks_ccw": bool(local_move.get("tracks_ccw", False)),
        "notes": str(local_move.get("notes") or ""),
        "video_source": "fallback",
        "video_url": wavu_url,
        "fallback_wavu_url": wavu_url,
        "fallback_okizeme_char_url": oki_char_url,
    }
    row["visual_cues"] = extract_visual_cues(row)
    return row


def _merge_local_character_db(
    opponent: str,
    opponent_moves: list[dict[str, Any]],
    *,
    local_moves: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Enrich opponent_moves with pre-synced local DB punish metadata and ensure 100% punishable coverage."""
    local_db = (
        local_moves if local_moves is not None else load_local_character_moves(opponent)
    )
    if not local_db:
        return list(opponent_moves)

    char_names = resolve_character_names(opponent)
    merged: list[dict[str, Any]] = [dict(m) for m in opponent_moves]

    by_wavu_id: dict[str, dict[str, Any]] = {}
    by_norm_cmd: dict[str, dict[str, Any]] = {}
    for row in merged:
        wid = str(row.get("wavu_id") or "").strip().lower()
        if wid:
            by_wavu_id[wid] = row
        nc = normalize_prep_command(str(row.get("command") or ""))
        if nc:
            by_norm_cmd[nc] = row

    for local_mv in local_db:
        wid_key = str(local_mv.get("wavu_id") or "").strip().lower()
        cmd_keys = [normalize_prep_command(str(local_mv.get("command") or ""))]
        for alias in local_mv.get("aliases") or []:
            cmd_keys.append(normalize_prep_command(str(alias)))

        existing = by_wavu_id.get(wid_key) if wid_key else None
        if existing is None:
            for ck in cmd_keys:
                if ck and ck in by_norm_cmd:
                    existing = by_norm_cmd[ck]
                    break

        if existing is not None:
            for field in (
                "is_punishable",
                "punish_window",
                "punish_window_min",
                "punish_window_max",
                "punish_bucket",
                "punish_note",
                "punish_stance",
                "forces_defender_crouch",
                "opp_recovers_crouching",
                "leo_punish",
            ):
                if field in local_mv:
                    existing[field] = local_mv[field]
            if local_mv.get("on_block") is not None:
                existing["on_block"] = local_mv["on_block"]
            if local_mv.get("block_raw"):
                existing["block_raw"] = local_mv["block_raw"]
        elif local_mv.get("is_punishable"):
            # Guarantee 100% of punishable moves from local DB (e.g. data/jin_moves.json) are included
            converted = _convert_local_move_to_prep_row(local_mv, char_names)
            merged.append(converted)
            if wid_key:
                by_wavu_id[wid_key] = converted
            nc = normalize_prep_command(converted["command"])
            if nc:
                by_norm_cmd[nc] = converted

    return merged


def group_punishable_moves_by_window(
    moves: list[dict[str, Any]],
    leo_moves: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Group all punishable moves (-10F or worse) into 10F / 11~12F / 13F / 14F / 15F+ buckets."""
    buckets: dict[str, list[dict[str, Any]]] = {k: [] for k in PUNISH_BUCKET_ORDER}
    seen_keys: set[str] = set()

    for move in moves:
        if str(move.get("hit_level") or "").lower() == "throw":
            continue
        blk_raw = str(move.get("block_raw") or "").strip()
        if not blk_raw and move.get("on_block") is not None:
            blk_raw = f"{int(move['on_block']):+d}"
        blk_info = parse_block_punish_info(blk_raw)

        is_pun = bool(move.get("is_punishable")) or bool(blk_info["is_punishable"])
        if not is_pun:
            continue

        window = move.get("punish_window")
        if window is None:
            window = blk_info["punish_window"]
        if window is None or int(window) < 10:
            continue
        window_int = int(window)

        bucket = move.get("punish_bucket") or classify_punish_bucket(window_int)
        if bucket not in buckets:
            continue

        dedup_key = (
            str(move.get("wavu_id") or "").strip().lower()
            or normalize_prep_command(str(move.get("command") or ""))
        )
        if dedup_key and dedup_key in seen_keys:
            continue
        if dedup_key:
            seen_keys.add(dedup_key)

        punish_stance = str(
            move.get("punish_stance")
            or (
                "crouching"
                if (
                    str(move.get("hit_level") or "").lower() == "low"
                    or move.get("forces_defender_crouch")
                    or blk_info["forces_defender_crouch"]
                )
                else "standing"
            )
        )
        opp_crouch = bool(move.get("opp_recovers_crouching", False))
        leo_punish = list(move.get("leo_punish") or [])
        if not leo_punish:
            leo_punish = compute_leo_punish_for_move(
                window_int,
                punish_stance,
                leo_moves,
                opp_recovers_crouching=opp_crouch,
            )

        punish_note = str(move.get("punish_note") or blk_info["punish_note"] or "")
        entry = dict(move)
        entry["is_punishable"] = True
        entry["punish_window"] = window_int
        entry["punish_bucket"] = bucket
        entry["punish_stance"] = punish_stance
        entry["punish_note"] = punish_note
        entry["leo_punish"] = leo_punish
        entry.setdefault("block_raw", blk_raw)
        entry.setdefault("hit_levels_ko", str(move.get("hit_level") or "-"))
        buckets[bucket].append(entry)

    for bucket_name in PUNISH_BUCKET_ORDER:
        buckets[bucket_name].sort(
            key=lambda x: (
                int(x.get("punish_window") or 99),
                0 if x.get("punish_stance") == "standing" else 1,
                str(x.get("command") or ""),
            )
        )

    return buckets


def build_matchup_prep(
    opponent: str,
    opponent_moves: list[dict[str, Any]],
    leo_moves: list[dict[str, Any]],
    *,
    limit: int = 8,
    meta: dict[str, Any] | None = None,
    use_local_db: bool = True,
) -> dict[str, Any]:
    """Classify opponent moves into 5 visual-cue categories plus complete frame-bucket punish table."""
    limit_val = int(limit)
    cap: int | None = None if limit_val <= 0 else limit_val
    opp_names = resolve_character_names(opponent)
    display_name = (
        str(meta["opponent"])
        if meta and meta.get("opponent")
        else opp_names["display"]
    )
    char_slug = opp_names["okizeme_slug"]

    working_moves = (
        _merge_local_character_db(display_name, opponent_moves)
        if use_local_db
        else list(opponent_moves)
    )

    def _finalize_row(move: dict[str, Any], counter_action: str) -> dict[str, Any]:
        row = dict(move)
        if not row.get("sidestep_hint") or not row.get("sidestep_source"):
            ss_info = infer_sidestep_info(row, char_slug)
            row.setdefault("sidestep_hint", ss_info["sidestep_hint"])
            row.setdefault("sidestep_source", ss_info["sidestep_source"])
            row.setdefault("evasion_tags", ss_info["evasion_tags"])
            row.setdefault("evasion_note", ss_info.get("evasion_note", ""))
        else:
            row.setdefault("evasion_tags", [])
            row.setdefault("evasion_note", "")

        if "block_hint" not in row:
            blk_val = row.get("on_block")
            blk_raw_val = str(row.get("block_raw") or "").strip()
            if not blk_raw_val and blk_val is not None:
                blk_raw_val = f"{int(blk_val):+d}"
            row["block_hint"] = explain_frame_notation(blk_raw_val, is_block=True)
        if "hit_hint" not in row:
            row["hit_hint"] = explain_frame_notation(row.get("hit_raw"), is_block=False)

        row["counter_action"] = counter_action
        return row

    # 1) Power Crush (Armor — 하얀 갑옷 이펙트), excluding universal Heat Burst (2+3 / hb)
    pc_candidates = [
        m
        for m in working_moves
        if m.get("is_power_crush") and not m.get("is_heat_burst")
    ]
    pc_rows: list[dict[str, Any]] = []
    for m in sorted(
        pc_candidates,
        key=lambda x: (
            1 if x.get("is_rage_art") else 0,
            0 if x.get("hit_level") == "high" else 1,
            int(x.get("on_block") if x.get("on_block") is not None else 99),
            _variant_penalty(x["command"]),
            x["command"],
        ),
    )[:cap]:
        blk = m.get("on_block")
        hl = m.get("hit_level")
        ss_info = (
            {
                "sidestep_hint": m["sidestep_hint"],
                "sidestep_source": m["sidestep_source"],
            }
            if m.get("sidestep_hint")
            else infer_sidestep_info(m, char_slug)
        )
        ss_hint = str(ss_info["sidestep_hint"])
        if m.get("is_rage_art"):
            punishes = _recommend_leo_punishes(
                blk if blk is not None else -15, leo_moves, guard_stance="standing"
            )
            advice = f"가드 후 공중 콤보 확정 ({_format_punish_labels(punishes)})"
        elif hl == "high" or (m.get("first_hit_level") == "high" and m.get("hit_count", 1) == 1):
            ws_launch = [m_l for m_l in leo_moves if m_l["command"] == "ws+2"]
            advice = (
                f"앉아 피하고 `{ws_launch[0]['command']}`(15F) 띄우기"
                if ws_launch
                else "앉아 피하고 기상 어퍼 띄우기"
            )
        elif blk is not None and blk <= -10:
            punishes = _recommend_leo_punishes(
                blk,
                leo_moves,
                guard_stance="standing",
                opp_recovers_crouching=bool(m.get("opp_recovers_crouching")),
            )
            advice = f"가드 후 선자세 딜캐: {_format_punish_labels(punishes)}"
        elif "불가" in ss_hint or "양쪽 추적" in ss_hint:
            advice = f"가드 안전 — 하단(`db+4`/`qcf+1`) 또는 잡기 파훼 ({ss_hint})"
        else:
            advice = f"가드 안전 — {ss_hint} 또는 하단(`db+4`/`qcf+1`)·잡기"
        pc_rows.append(_finalize_row(m, advice))

    # 2) Heat Engager (히트 발동기 — 히트 돌진 이펙트)
    he_candidates = [m for m in working_moves if m.get("is_heat_engager")]
    he_rows: list[dict[str, Any]] = []
    for m in sorted(
        he_candidates,
        key=lambda x: (
            0
            if (x.get("on_block") is not None and int(x["on_block"]) <= -10)
            else 1,
            int(x.get("on_block") if x.get("on_block") is not None else 99),
            _variant_penalty(x["command"]),
            x["command"],
        ),
    )[:cap]:
        blk = m.get("on_block")
        if blk is not None and blk <= -10:
            punishes = _recommend_leo_punishes(
                blk,
                leo_moves,
                guard_stance="crouching" if m.get("forces_defender_crouch") else "standing",
                opp_recovers_crouching=bool(m.get("opp_recovers_crouching")),
            )
            advice = f"확정 딜캐: {_format_punish_labels(punishes)}"
        elif blk is not None:
            advice = f"안전 ({m.get('block_raw') or f'{blk:+d}'}, 딜캐 금지 — 가드 후 심리)"
        else:
            advice = "프레임 미정 — 판정 확인"
        he_rows.append(_finalize_row(m, advice))

    # 3) Lows (하단 — 앉아 막고 기상 딜캐, -11F 이하)
    low_candidates = [
        m
        for m in working_moves
        if m.get("hit_level") == "low"
        and m.get("on_block") is not None
        and int(m["on_block"]) <= -11
    ]
    low_rows: list[dict[str, Any]] = []
    for m in sorted(
        low_candidates,
        key=lambda x: (
            _variant_penalty(x["command"]),
            int(x["on_block"]),
            int(x.get("startup") if x.get("startup") is not None else 99),
            x["command"],
        ),
    )[:cap]:
        blk = int(m["on_block"])
        punishes = _recommend_leo_punishes(blk, leo_moves, guard_stance="crouching")
        advice = f"앉아 막고 기상 딜캐: {_format_punish_labels(punishes)}"
        low_rows.append(_finalize_row(m, advice))

    # 4) Standing Punishable (-10F or worse non-low, non-throw, non-PC, non-RA moves)
    stand_candidates = [
        m
        for m in working_moves
        if m.get("on_block") is not None
        and int(m["on_block"]) <= -10
        and m.get("hit_level") not in ("low", "throw", "special_low")
        and not m.get("is_power_crush")
        and not m.get("is_rage_art")
    ]
    stand_rows: list[dict[str, Any]] = []
    for m in sorted(
        stand_candidates,
        key=lambda x: (
            _variant_penalty(x["command"]),
            int(x["on_block"]),
            0 if x.get("is_heat_engager") else 1,
            int(x.get("startup") if x.get("startup") is not None else 99),
            x["command"],
        ),
    )[:cap]:
        blk = int(m["on_block"])
        if m.get("forces_defender_crouch"):
            punishes = _recommend_leo_punishes(
                blk, leo_moves, guard_stance="crouching"
            )
            advice = f"가드 시 강제 앉음 → 기상 딜캐: {_format_punish_labels(punishes)}"
        else:
            opp_crouch = bool(m.get("opp_recovers_crouching"))
            punishes = _recommend_leo_punishes(
                blk,
                leo_moves,
                guard_stance="standing",
                opp_recovers_crouching=opp_crouch,
            )
            crouch_note = " (상대 앉아 회복·상단 제외)" if opp_crouch else ""
            advice = f"선자세 확정 딜캐{crouch_note}: {_format_punish_labels(punishes)}"
        stand_rows.append(_finalize_row(m, advice))

    # 5) Plus on Block (+1 or higher non-throw, excluding universal Heat Burst 2+3)
    plus_candidates = [
        m
        for m in working_moves
        if m.get("on_block") is not None
        and int(m["on_block"]) >= 1
        and m.get("hit_level") != "throw"
        and not m.get("is_heat_burst")
    ]
    plus_rows: list[dict[str, Any]] = []
    for m in sorted(
        plus_candidates,
        key=lambda x: (
            -int(x["on_block"]),
            1 if _variant_penalty(x["command"]) > 0 else 0,
            x["command"],
        ),
    )[:cap]:
        blk = int(m["on_block"])
        block_raw = str(m.get("block_raw") or f"+{blk}")
        ss_info = (
            {
                "sidestep_hint": m["sidestep_hint"],
                "sidestep_source": m["sidestep_source"],
            }
            if m.get("sidestep_hint")
            else infer_sidestep_info(m, char_slug)
        )
        ss_hint = str(ss_info["sidestep_hint"])
        if block_raw.lower().endswith("g"):
            if "불가" in ss_hint or "양쪽 추적" in ss_hint:
                advice = f"가드 가능(+g) — 가드 유지 우선 ({ss_hint})"
            else:
                advice = f"가드 가능(+g) — 반격보다 가드 유지 · {ss_hint}"
        elif m.get("hit_level") == "high" and m.get("hit_count", 1) == 1:
            advice = f"단발 상단({block_raw}) — 발동/궤적 읽고 앉아 `ws+2` 역습 또는 가드"
        elif blk >= 6:
            advice = f"강이득({block_raw}) — 절대 개기기 금지, 가드 고정 ({ss_hint})"
        elif blk >= 4:
            advice = f"중간 이득({block_raw}) — 기본 가드 유지 ({ss_hint})"
        else:
            advice = f"소이득({block_raw}) — 가드 우선 · {ss_hint}"
        plus_rows.append(_finalize_row(m, advice))

    # Complete untruncated punish breakdown by frame bracket (10F / 11~12F / 13F / 14F / 15F+)
    punish_by_window = group_punishable_moves_by_window(working_moves, leo_moves)

    default_ss = get_default_sidestep_label(char_slug)
    stats = dict(meta) if meta else {
        "opponent": display_name,
        "wavu_movelist_url": "",
        "okizeme_character_url": f"{OKIZEME_BASE_URL}/database/{char_slug}",
        "okizeme_available": any(m.get("video_source") == "okizeme" for m in working_moves),
        "okizeme_error": None,
        "default_sidestep": default_ss,
        "total_moves": len(working_moves),
        "matched_count": sum(1 for m in working_moves if m.get("video_source") == "okizeme"),
        "match_rate": round(
            (sum(1 for m in working_moves if m.get("video_source") == "okizeme") / len(working_moves)) * 100.0,
            1,
        )
        if working_moves
        else 0.0,
    }
    stats.setdefault("default_sidestep", default_ss)

    return {
        "opponent": display_name,
        "limit": limit_val,
        "video_match_stats": stats,
        "categories": {
            "power_crush": pc_rows,
            "heat_engager": he_rows,
            "lows": low_rows,
            "standing_punishable": stand_rows,
            "plus_on_block": plus_rows,
        },
        "punish_by_window": punish_by_window,
    }


def _video_cell(move: dict[str, Any]) -> str:
    if move.get("video_source") == "okizeme":
        return f"[영상 보기]({move['video_url']})"
    wavu_url = move.get("fallback_wavu_url") or move.get("video_url") or ""
    oki_char = move.get("fallback_okizeme_char_url") or ""
    if wavu_url and oki_char:
        return f"[Wavu]({wavu_url}) / [Okizeme]({oki_char})"
    if wavu_url:
        return f"[Wavu]({wavu_url})"
    return f"[Okizeme]({oki_char})" if oki_char else "-"


def render_matchup_prep_markdown(prep: dict[str, Any]) -> str:
    """Render visual-cue matchup prep dictionary into clean Markdown tables with video links."""
    stats = prep["video_match_stats"]
    opp = prep["opponent"]
    cats = prep["categories"]

    oki_status = (
        f"Okizeme.gg 영상 매칭 {stats['matched_count']}/{stats['total_moves']}개 ({stats['match_rate']:.1f}%)"
        if stats.get("okizeme_available")
        else f"Okizeme.gg 폴백 모드 ({stats.get('okizeme_error') or '오프라인'})"
    )

    links: list[str] = []
    if stats.get("okizeme_character_url"):
        links.append(f"[Okizeme DB]({stats['okizeme_character_url']})")
    if stats.get("wavu_movelist_url"):
        links.append(f"[Wavu Movelist]({stats['wavu_movelist_url']})")
    links_str = " | ".join(links) if links else "-"

    default_ss = str(stats.get("default_sidestep") or get_default_sidestep_label(opp))
    limit_label = "전체" if int(prep["limit"]) <= 0 else f"{prep['limit']}개"
    lines: list[str] = [
        f"# 레오(Leo) vs {opp} 실전 파훼표 (시각 단서 · Okizeme 영상 연동)",
        "",
        f"- **출처 및 매칭:** {oki_status} | {links_str} | **카테고리당 최대:** {limit_label}",
        f"- **기본 약점 횡신:** {default_ss} *(기술별 횡신 정보가 비어 있을 때만 기본값 폴백)*",
        "",
    ]

    sections = [
        ("power_crush", "## 1. 아머기 (파워 크러시 — 하얀 갑옷 이펙트)"),
        ("heat_engager", "## 2. 히트 발동기 (Heat Engager — 붉은 히트 돌진)"),
        ("lows", "## 3. 하단 기술 (앉아 막고 기상 딜캐)"),
        ("standing_punishable", "## 4. 선자세 확정 딜캐 핵심 기술 (-10F 이하 중단·다단·띄우기)"),
        ("plus_on_block", "## 5. 상대 가드 이득 (+) 주의 기술"),
    ]

    for key, heading in sections:
        rows = cats.get(key, [])
        lines.append(heading)
        lines.append("")
        if not rows:
            lines.append("- 해당 조건에 해당하는 기술이 없습니다.")
            lines.append("")
            continue

        lines.extend(
            [
                "| 커맨드 | 기술명 | 판정/타수 | 발동 | 가드 | 히트 | 시각 단서 | 횡신/횡보 | 레오 대응 | 영상 |",
                "|---|---|---|---:|---:|---:|---|---|---|---|",
            ]
        )
        for m in rows:
            su_str = f"{m['startup']}F" if m.get("startup") is not None else (m.get("startup_raw") or "-")
            blk_str = m.get("block_raw") or (
                f"{m['on_block']:+d}" if m.get("on_block") is not None else "-"
            )
            hit_str = m.get("hit_raw") or "-"
            cues_str = ", ".join(m.get("visual_cues") or []) or "-"
            ss_str = str(m.get("sidestep_hint") or "-")
            name_str = m.get("name") or "-"
            lines.append(
                f"| `{m['command']}` | {name_str} | {m['hit_levels_ko']} | "
                f"{su_str} | {blk_str} | {hit_str} | {cues_str} | {ss_str} | {m['counter_action']} | {_video_cell(m)} |"
            )
        lines.append("")

    punish_by_window = prep.get("punish_by_window") or {}
    total_pun = sum(len(punish_by_window.get(b, [])) for b in PUNISH_BUCKET_ORDER)
    if total_pun > 0:
        lines.append(
            f"## 6. 프레임 구간별 전체 확정 딜캐 표 (총 {total_pun}종 — 10F / 11~12F / 13F / 14F / 15F+)"
        )
        lines.append("")
        for bucket in PUNISH_BUCKET_ORDER:
            b_rows = punish_by_window.get(bucket, [])
            if not b_rows:
                continue
            lines.append(f"### {bucket} 구간 ({len(b_rows)}종)")
            lines.append("")
            lines.extend(
                [
                    "| 커맨드 | 기술명 | 가드 | 딜캐 자세 | 레오 확정 반격 | 비고 |",
                    "|---|---|---:|---|---|---|",
                ]
            )
            for m in b_rows:
                blk_str = m.get("block_raw") or (
                    f"{m['on_block']:+d}" if m.get("on_block") is not None else "-"
                )
                stance_ko = "앉아 가드(기상)" if m.get("punish_stance") == "crouching" else "선자세"
                leo_str = ", ".join(f"`{p}`" for p in (m.get("leo_punish") or [])) or "-"
                note_str = str(m.get("punish_note") or "-")
                lines.append(
                    f"| `{m['command']}` | {m.get('name') or '-'} | {blk_str} | {stance_ko} | {leo_str} | {note_str} |"
                )
            lines.append("")

    return "\n".join(lines).rstrip()
