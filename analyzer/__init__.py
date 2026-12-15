"""Core replay, deathmatch adaptation, and report generation package."""

from analyzer.core_engine import (
    SUCCESS_OUTCOMES,
    audit_reasoning,
    calculate_advantage_ev,
    detect_missed_punishes,
)
from analyzer.deathmatch_analyzer import (
    analyze_adaptation,
    recommend_counter_adjustment,
)
from analyzer.report_generator import (
    generate_match_report,
    generate_static_leo_cheatsheet,
)

__all__ = [
    "SUCCESS_OUTCOMES",
    "analyze_adaptation",
    "audit_reasoning",
    "calculate_advantage_ev",
    "detect_missed_punishes",
    "generate_match_report",
    "generate_static_leo_cheatsheet",
    "recommend_counter_adjustment",
]
