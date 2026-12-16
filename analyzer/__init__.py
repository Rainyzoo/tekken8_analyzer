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
    build_matchup_prep,
    fetch_okizeme_videos,
    fetch_opponent_moves,
    render_matchup_prep_markdown,
)
from analyzer.report_generator import (
    generate_match_report,
    generate_static_leo_cheatsheet,
)

__all__ = [
    "SUCCESS_OUTCOMES",
    "analyze_adaptation",
    "analyze_matchups",
    "audit_reasoning",
    "build_matchup_prep",
    "calculate_advantage_ev",
    "detect_missed_punishes",
    "evaluate_punish_opportunities",
    "fetch_okizeme_videos",
    "fetch_opponent_moves",
    "generate_match_report",
    "generate_matchup_report",
    "generate_static_leo_cheatsheet",
    "recommend_counter_adjustment",
    "render_matchup_prep_markdown",
]
