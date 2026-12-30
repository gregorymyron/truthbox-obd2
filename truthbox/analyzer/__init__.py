"""Truth Box pre-purchase health check scanner and verdict engine."""

from truthbox.analyzer.scanner import run_truthbox_scan
from truthbox.analyzer.verdict import (
    VERDICT_FAIL,
    VERDICT_PASS,
    VERDICT_SUSPECT,
    Finding,
    ScanReport,
    evaluate_verdict,
)

__all__ = [
    "Finding",
    "ScanReport",
    "VERDICT_FAIL",
    "VERDICT_PASS",
    "VERDICT_SUSPECT",
    "evaluate_verdict",
    "run_truthbox_scan",
]
