"""Wavu Wank (wank.wavu.wiki) PS5/Polaris player history client and parser."""

from __future__ import annotations

from datetime import datetime, timezone
import gzip
from html.parser import HTMLParser
import json
import re
from typing import Any
import urllib.error
import urllib.request

WANK_BASE_URL = "https://wank.wavu.wiki"

# Common Tekken 8 numeric character IDs used by /api/replays when char name is omitted
CHARA_ID_MAP = {
    0: "Paul",
    1: "Law",
    2: "King",
    3: "Yoshimitsu",
    4: "Hwoarang",
    5: "Xiaoyu",
    6: "Jin",
    7: "Bryan",
    8: "Kazuya",
    9: "Steve",
    10: "Jack-8",
    11: "Asuka",
    12: "Devil Jin",
    13: "Feng",
    14: "Lili",
    15: "Dragunov",
    16: "Leo",
    17: "Lars",
    18: "Alisa",
    19: "Claudio",
    20: "Shaheen",
    21: "Nina",
    22: "Lee",
    23: "Kuma",
    24: "Panda",
    28: "Zafina",
    29: "Leroy",
    32: "Jun",
    33: "Reina",
    34: "Azucena",
    35: "Victor",
    36: "Raven",
    38: "Eddy",
    39: "Lidia",
    40: "Heihachi",
    41: "Clive",
    42: "Anna",
    43: "Fahkumram",
    44: "Armor King",
    45: "Miary Zo",
    46: "Roger",
    47: "Bob",
    48: "Kunimitsu",
}


def normalize_fight_id(fight_id: str) -> str:
    """Strip hyphens/spaces from a Tekken 8 Fight ID while preserving Base62 case."""
    cleaned = re.sub(r"[-\s]+", "", fight_id.strip())
    if not cleaned or not re.fullmatch(r"[A-Za-z0-9]+", cleaned):
        raise ValueError(
            f"Invalid Tekken Fight ID {fight_id!r}; expected alphanumeric ID such as 'XXXX-XXXX-XXXX'."
        )
    return cleaned


def _unix_to_iso(ts: int | float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(timespec="seconds")


def _parse_float(text: str | None) -> float | None:
    if text is None:
        return None
    cleaned = re.sub(r"\s+", "", str(text))
    match = re.search(r"[+-]?\d+(?:\.\d+)?", cleaned)
    return float(match.group(0)) if match else None


def _parse_int(text: str | None) -> int | None:
    if text is None:
        return None
    cleaned = re.sub(r"\s+", "", str(text))
    match = re.search(r"[+-]?\d+", cleaned)
    return int(match.group(0)) if match else None


def _extract_player_id_from_href(href: str | None) -> str:
    if not href:
        return ""
    match = re.search(r"/player/([A-Za-z0-9]+)", href)
    return match.group(1) if match else ""


class _WankPlayerHTMLParser(HTMLParser):
    """Stdlib HTMLParser for Wavu Wank /player/<id> pages."""

    def __init__(self) -> None:
        super().__init__()
        self.player_name: str = ""
        self.platform: str = "unknown"
        self.ratings: list[dict[str, Any]] = []
        self.matches: list[dict[str, Any]] = []

        self._in_player_meta = False
        self._meta_depth = 0
        self._in_meta_name = False

        self._in_platform_title = False
        self._in_svg_platform = False

        self._in_rating_card = False
        self._rating_depth = 0
        self._rating_field: str | None = None
        self._curr_rating: dict[str, list[str]] = {}
        self._in_rating_script = False

        self._in_tr = False
        self._curr_td_class: str = ""
        self._curr_side: str = ""
        self._curr_span_class: str = ""
        self._in_rating_delta_span = False
        self._in_battle_script = False
        self._in_battle_noscript = False
        self._curr_match: dict[str, Any] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        classes = (attr_map.get("class") or "").split()

        if tag == "div" and "player-meta" in classes:
            self._in_player_meta = True
            self._meta_depth = 1
            return
        if self._in_player_meta:
            if tag == "div":
                self._meta_depth += 1
            if tag == "div" and "name" in classes and not self.player_name:
                self._in_meta_name = True
            if tag == "svg" and "platform-icon" in classes:
                self._in_svg_platform = True
            if self._in_svg_platform and tag == "title":
                self._in_platform_title = True

        if tag == "div" and "rating" in classes and not self._in_tr:
            self._in_rating_card = True
            self._rating_depth = 1
            self._rating_field = None
            self._curr_rating = {
                "char": [],
                "mu": [],
                "sigma": [],
                "games": [],
                "script": [],
                "noscript": [],
            }
            return
        if self._in_rating_card:
            if tag == "div":
                self._rating_depth += 1
                for fld in ("char", "mu", "sigma", "games"):
                    if fld in classes:
                        self._rating_field = fld
                        break
            elif tag == "script":
                self._in_rating_script = True
            elif tag == "noscript":
                self._rating_field = "noscript"

        if tag == "tr":
            self._in_tr = True
            self._curr_td_class = ""
            self._curr_side = ""
            self._curr_span_class = ""
            self._in_rating_delta_span = False
            self._in_battle_script = False
            self._in_battle_noscript = False
            self._curr_match = {
                "battle_script": [],
                "battle_noscript": [],
                "result": [],
                "left_id": "",
                "left_name": [],
                "left_char": [],
                "left_rating_before": [],
                "left_rating_delta": [],
                "right_id": "",
                "right_name": [],
                "right_char": [],
                "right_rating_before": [],
                "right_rating_delta": [],
            }
            return

        if not self._in_tr:
            return

        if tag == "td":
            self._curr_td_class = " ".join(classes)
            if "left" in classes:
                self._curr_side = "left"
            elif "right" in classes:
                self._curr_side = "right"
            else:
                self._curr_side = ""
            self._curr_span_class = ""
            self._in_rating_delta_span = False
            return

        if "battle-at" in self._curr_td_class:
            if tag == "script":
                self._in_battle_script = True
            elif tag == "noscript":
                self._in_battle_noscript = True

        if self._curr_side in ("left", "right"):
            if tag == "span":
                if any(c in classes for c in ("win", "lose", "draw")) and (
                    self._curr_span_class == "rating"
                ):
                    self._in_rating_delta_span = True
                elif "player" in classes:
                    self._curr_span_class = "player"
                elif "char" in classes:
                    self._curr_span_class = "char"
                elif "rating" in classes:
                    self._curr_span_class = "rating"
            elif tag == "a" and self._curr_span_class == "player":
                pid = _extract_player_id_from_href(attr_map.get("href"))
                if pid:
                    self._curr_match[f"{self._curr_side}_id"] = pid

    def handle_endtag(self, tag: str) -> None:
        if self._in_player_meta:
            if tag == "title" and self._in_platform_title:
                self._in_platform_title = False
            elif tag == "svg" and self._in_svg_platform:
                self._in_svg_platform = False
            elif tag == "div":
                if self._in_meta_name:
                    self._in_meta_name = False
                self._meta_depth -= 1
                if self._meta_depth <= 0:
                    self._in_player_meta = False

        if self._in_rating_card:
            if tag == "script":
                self._in_rating_script = False
            elif tag == "noscript":
                self._rating_field = None
            elif tag == "div":
                self._rating_field = None
                self._rating_depth -= 1
                if self._rating_depth <= 0:
                    char_name = "".join(self._curr_rating["char"]).strip()
                    mu_val = _parse_float("".join(self._curr_rating["mu"]))
                    sigma_val = _parse_float("".join(self._curr_rating["sigma"]))
                    games_val = _parse_int("".join(self._curr_rating["games"]))
                    script_txt = "".join(self._curr_rating["script"])
                    ts_match = re.search(r"printDate\((\d+)\)", script_txt)
                    last_seen = (
                        _unix_to_iso(int(ts_match.group(1)))
                        if ts_match
                        else "".join(self._curr_rating["noscript"]).strip()
                    )
                    if char_name and mu_val is not None:
                        self.ratings.append(
                            {
                                "char": char_name,
                                "mu": mu_val,
                                "sigma_sq": sigma_val,
                                "games": games_val or 0,
                                "last_seen": last_seen,
                            }
                        )
                    self._in_rating_card = False
                    self._curr_rating = {}

        if self._in_tr:
            if tag == "script":
                self._in_battle_script = False
            elif tag == "noscript":
                self._in_battle_noscript = False
            elif tag == "span":
                if self._in_rating_delta_span:
                    self._in_rating_delta_span = False
                else:
                    self._curr_span_class = ""
            elif tag == "td":
                self._curr_td_class = ""
                self._curr_side = ""
                self._curr_span_class = ""
                self._in_rating_delta_span = False
            elif tag == "tr":
                if self._curr_match.get("left_id") and self._curr_match.get("right_id"):
                    self.matches.append(self._curr_match)
                self._in_tr = False
                self._curr_match = {}

    def handle_data(self, data: str) -> None:
        if self._in_meta_name:
            text = data.strip()
            if text:
                self.player_name = f"{self.player_name} {text}".strip()

        if self._in_platform_title:
            text = data.strip()
            if text:
                self.platform = text.lower()

        if self._in_rating_card:
            if self._in_rating_script:
                self._curr_rating["script"].append(data)
            elif self._rating_field in ("char", "mu", "sigma", "games", "noscript"):
                self._curr_rating[self._rating_field].append(data)

        if not self._in_tr:
            return

        if "battle-at" in self._curr_td_class:
            if self._in_battle_script:
                self._curr_match["battle_script"].append(data)
            elif self._in_battle_noscript:
                self._curr_match["battle_noscript"].append(data)
        elif "result" in self._curr_td_class:
            self._curr_match["result"].append(data)
        elif self._curr_side in ("left", "right"):
            side = self._curr_side
            if self._curr_span_class == "player":
                self._curr_match[f"{side}_name"].append(data)
            elif self._curr_span_class == "char":
                self._curr_match[f"{side}_char"].append(data)
            elif self._curr_span_class == "rating":
                if self._in_rating_delta_span:
                    self._curr_match[f"{side}_rating_delta"].append(data)
                else:
                    self._curr_match[f"{side}_rating_before"].append(data)


def _parse_wank_html(html_text: str, norm_fight_id: str) -> dict[str, Any]:
    parser = _WankPlayerHTMLParser()
    parser.feed(html_text)
    parser.close()

    parsed_matches: list[dict[str, Any]] = []
    for raw in parser.matches:
        script_txt = "".join(raw["battle_script"])
        ts_match = re.search(r"printDateTime\((\d+)\)", script_txt)
        if ts_match:
            battle_ts = int(ts_match.group(1))
            played_at = _unix_to_iso(battle_ts)
            ts_key = str(battle_ts)
        else:
            noscript_txt = "".join(raw["battle_noscript"]).strip()
            played_at = noscript_txt
            try:
                dt = datetime.strptime(noscript_txt, "%d %b %y %H:%M").replace(
                    tzinfo=timezone.utc
                )
                played_at = dt.isoformat(timespec="seconds")
                ts_key = str(int(dt.timestamp()))
            except ValueError:
                ts_key = re.sub(r"\s+", "_", noscript_txt) or "unknown"

        res_txt = "".join(raw["result"]).strip()
        res_match = re.search(r"(\d+)\s*-\s*(\d+)", res_txt)
        if not res_match:
            continue
        left_rounds = int(res_match.group(1))
        right_rounds = int(res_match.group(2))

        left_id = raw["left_id"]
        right_id = raw["right_id"]
        left_name = re.sub(r"\s+", " ", "".join(raw["left_name"])).strip()
        right_name = re.sub(r"\s+", " ", "".join(raw["right_name"])).strip()
        left_char = re.sub(r"\s+", " ", "".join(raw["left_char"])).strip()
        right_char = re.sub(r"\s+", " ", "".join(raw["right_char"])).strip()
        left_rating = _parse_float("".join(raw["left_rating_before"]))
        left_delta = _parse_float("".join(raw["left_rating_delta"]))
        right_rating = _parse_float("".join(raw["right_rating_before"]))
        right_delta = _parse_float("".join(raw["right_rating_delta"]))

        if right_id.lower() == norm_fight_id.lower() and left_id.lower() != norm_fight_id.lower():
            p1_id, p2_id = right_id, left_id
            p2_name = left_name
            p1_char, p2_char = right_char, left_char
            p1_rounds, p2_rounds = right_rounds, left_rounds
            p1_rating_before = right_rating
            p1_rating_delta = right_delta
            p2_rating_before = left_rating
        else:
            p1_id, p2_id = left_id, right_id
            p2_name = right_name
            p1_char, p2_char = left_char, right_char
            p1_rounds, p2_rounds = left_rounds, right_rounds
            p1_rating_before = left_rating
            p1_rating_delta = left_delta
            p2_rating_before = right_rating

        if p1_rounds > p2_rounds:
            outcome = "win"
        elif p1_rounds < p2_rounds:
            outcome = "loss"
        else:
            outcome = "draw"

        id_pair = sorted([p1_id, p2_id])
        battle_id = f"{ts_key}:{id_pair[0]}:{id_pair[1]}"

        parsed_matches.append(
            {
                "battle_id": battle_id,
                "fight_id": norm_fight_id,
                "played_at": played_at,
                "p1_char": p1_char,
                "p2_char": p2_char,
                "p2_fight_id": p2_id,
                "p2_name": p2_name,
                "p1_rounds": p1_rounds,
                "p2_rounds": p2_rounds,
                "result": outcome,
                "p1_rating_before": p1_rating_before,
                "p1_rating_delta": p1_rating_delta,
                "p2_rating_before": p2_rating_before,
                "source": "wavu_wank",
            }
        )

    return {
        "fight_id": norm_fight_id,
        "player_name": parser.player_name or norm_fight_id,
        "platform": parser.platform,
        "ratings": parser.ratings,
        "matches": parsed_matches,
    }


def _resolve_char_name(raw_char: Any, chara_id: Any) -> str:
    if raw_char:
        return str(raw_char).strip()
    if chara_id is not None:
        return CHARA_ID_MAP.get(int(chara_id), f"char_{int(chara_id)}")
    return "Unknown"


def _parse_wank_json(payload: dict[str, Any] | list[Any], norm_fight_id: str) -> dict[str, Any]:
    if isinstance(payload, list):
        raw_matches = payload
        player_name = norm_fight_id
        platform = "unknown"
        ratings: list[dict[str, Any]] = []
    else:
        raw_matches = (
            payload.get("matches")
            or payload.get("games")
            or payload.get("replays")
            or []
        )
        player_name = str(payload.get("player_name") or payload.get("name") or norm_fight_id)
        platform = str(payload.get("platform") or "unknown").lower()
        ratings = list(payload.get("ratings") or [])

    parsed_matches: list[dict[str, Any]] = []
    for item in raw_matches:
        p1_pid = str(item.get("p1_polaris_id") or item.get("p1_fight_id") or item.get("fight_id") or "")
        p2_pid = str(item.get("p2_polaris_id") or item.get("p2_fight_id") or "")

        if isinstance(payload, list) and p1_pid and p2_pid:
            if (
                p1_pid.lower() != norm_fight_id.lower()
                and p2_pid.lower() != norm_fight_id.lower()
            ):
                continue

        is_p2_target = (
            bool(p2_pid)
            and p2_pid.lower() == norm_fight_id.lower()
            and p1_pid.lower() != norm_fight_id.lower()
        )

        battle_at = item.get("battle_at") or item.get("played_at")
        if isinstance(battle_at, (int, float)):
            played_at = _unix_to_iso(battle_at)
            ts_key = str(int(battle_at))
        else:
            played_at = str(battle_at or "")
            ts_key = played_at or "unknown"

        p1_char_raw = _resolve_char_name(item.get("p1_char"), item.get("p1_chara_id"))
        p2_char_raw = _resolve_char_name(item.get("p2_char"), item.get("p2_chara_id"))
        p1_rounds_raw = int(item.get("p1_rounds") or 0)
        p2_rounds_raw = int(item.get("p2_rounds") or 0)

        if is_p2_target:
            p1_char, p2_char = p2_char_raw, p1_char_raw
            p1_rounds, p2_rounds = p2_rounds_raw, p1_rounds_raw
            opp_id = p1_pid
            opp_name = str(item.get("p1_name") or item.get("opp_name") or "")
            p1_rating_before = item.get("p2_rating_before")
            p1_rating_delta = item.get("p2_rating_change", item.get("p2_rating_delta"))
            p2_rating_before = item.get("p1_rating_before")
            if player_name == norm_fight_id and item.get("p2_name"):
                player_name = str(item["p2_name"])
        else:
            p1_char, p2_char = p1_char_raw, p2_char_raw
            p1_rounds, p2_rounds = p1_rounds_raw, p2_rounds_raw
            opp_id = p2_pid
            opp_name = str(item.get("p2_name") or item.get("opp_name") or "")
            p1_rating_before = item.get("p1_rating_before")
            p1_rating_delta = item.get("p1_rating_change", item.get("p1_rating_delta"))
            p2_rating_before = item.get("p2_rating_before")
            if player_name == norm_fight_id and item.get("p1_name"):
                player_name = str(item["p1_name"])

        if p1_rounds > p2_rounds:
            result = "win"
        elif p1_rounds < p2_rounds:
            result = "loss"
        else:
            result = "draw"

        battle_id = str(item.get("battle_id") or "")
        if not battle_id:
            id_pair = sorted([norm_fight_id, opp_id or opp_name])
            battle_id = f"{ts_key}:{id_pair[0]}:{id_pair[1]}"

        parsed_matches.append(
            {
                "battle_id": battle_id,
                "fight_id": norm_fight_id,
                "played_at": played_at,
                "p1_char": p1_char,
                "p2_char": p2_char,
                "p2_fight_id": opp_id or None,
                "p2_name": opp_name or None,
                "p1_rounds": p1_rounds,
                "p2_rounds": p2_rounds,
                "result": result,
                "p1_rating_before": (
                    float(p1_rating_before) if p1_rating_before is not None else None
                ),
                "p1_rating_delta": (
                    float(p1_rating_delta) if p1_rating_delta is not None else None
                ),
                "p2_rating_before": (
                    float(p2_rating_before) if p2_rating_before is not None else None
                ),
                "source": "wavu_wank",
            }
        )

    return {
        "fight_id": norm_fight_id,
        "player_name": player_name,
        "platform": platform,
        "ratings": ratings,
        "matches": parsed_matches,
    }


def parse_wank_payload(
    raw_payload: dict[str, Any] | list[Any] | str,
    fight_id: str,
) -> dict[str, Any]:
    """Parse raw Wavu Wank HTML or JSON payload into standardized player history dict."""
    norm_id = normalize_fight_id(fight_id)

    if isinstance(raw_payload, (dict, list)):
        return _parse_wank_json(raw_payload, norm_id)

    text = str(raw_payload)
    stripped = text.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            decoded = json.loads(text)
            return _parse_wank_json(decoded, norm_id)
        except json.JSONDecodeError:
            pass

    return _parse_wank_html(text, norm_id)


def fetch_player_history(fight_id: str, timeout: int = 15) -> dict[str, Any]:
    """Fetch player rating and recent ranked history from wank.wavu.wiki."""
    norm_id = normalize_fight_id(fight_id)
    url = f"{WANK_BASE_URL}/player/{norm_id}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "tekken8-analyzer/0.1 (+https://github.com/Rainyzoo/tekken8_analyzer)",
            "Accept-Encoding": "gzip",
            "Accept": "application/json, text/html;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                raw = gzip.decompress(raw)
            body = raw.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"Wavu Wank request failed for {norm_id}: HTTP {exc.code} {exc.reason}"
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"Wavu Wank request failed for {norm_id}: {type(exc).__name__}: {exc}"
        ) from exc

    parsed = parse_wank_payload(body, norm_id)
    parsed["source_url"] = url
    return parsed
