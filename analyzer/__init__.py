"""Core replay, deathmatch adaptation, matchup, and report generation package."""

from analyzer.core_engine import (
    SUCCESS_OUTCOMES,
    audit_reasoning,
    calculate_advantage_ev,
    detect_missed_punishes,
    evaluate_punish_opportunities,
)
from analyzer.deathmatch_analyzer import (
    analyze_adaptation,
    recommend_counter_adjustment,
)
from analyzer.matchup_analyzer import (
    analyze_matchups,
    generate_matchup_report,
)
from analyzer.matchup_prep import (
    CHAR_DEFAULT_SIDESTEP,
    build_matchup_prep,
    explain_frame_notation,
    fetch_okizeme_videos,
    fetch_opponent_moves,
    format_user_evasion_hint,
    get_default_sidestep_label,
    infer_sidestep_info,
    parse_sidestep_notes,
    render_matchup_prep_markdown,
)
from analyzer.report_generator import (
    generate_match_report,
    generate_static_leo_cheatsheet,
)
from analyzer.usage_profiler import analyze_move_usage

__all__ = [
    "CHAR_DEFAULT_SIDESTEP",
    "SUCCESS_OUTCOMES",
    "analyze_adaptation",
    "analyze_matchups",
    "analyze_move_usage",
    "audit_reasoning",
    "build_matchup_prep",
    "calculate_advantage_ev",
    "detect_missed_punishes",
    "evaluate_punish_opportunities",
    "explain_frame_notation",
    "fetch_okizeme_videos",
    "fetch_opponent_moves",
    "format_user_evasion_hint",
    "generate_match_report",
    "generate_matchup_report",
    "generate_static_leo_cheatsheet",
    "get_default_sidestep_label",
    "infer_sidestep_info",
    "parse_sidestep_notes",
    "recommend_counter_adjustment",
    "render_matchup_prep_markdown",
]
