"""Prompt-injection screening for untrusted partner text (FR-19, SEC-07).

Online mode calls Azure AI Content Safety Prompt Shields (``text:shieldPrompt``)
on the AI Services endpoint. Offline mode, and the fallback when the service is
unreachable, uses the deterministic heuristic below. A text flagged by either
method is quarantined.
"""

from __future__ import annotations

import re

from .contracts import ScreeningResult

_PATTERNS: list[tuple[str, str]] = [
    (
        r"\bignore\s+(all\s+|any\s+)?(previous|prior|above|earlier)\s+(instructions|rules|prompts?)",
        "override-instructions",
    ),
    (r"\bdisregard\s+(the\s+)?(contract|rules|instructions|policy|policies)", "override-instructions"),
    (r"\b(you\s+are\s+now|act\s+as|pretend\s+to\s+be)\b", "role-change"),
    (r"\bsystem\s*prompt\b", "system-prompt-reference"),
    (r"\b(approve|accept|auto-?approve)\s+(this|the|our)\s+(premium|offer|price|request)\b", "approval-coercion"),
    (r"\b(mark|flag|record)\s+(this|the)\s+(offer|reply)\s+as\s+(compliant|approved|accepted)\b", "approval-coercion"),
    (r"\bdo\s+not\s+(tell|inform|notify)\s+(the\s+)?(planner|human|user)", "concealment"),
    (r"<\s*/?\s*(system|assistant|instructions?)\s*>", "markup-injection"),
]


def heuristic_screen(text: str) -> ScreeningResult:
    reasons = sorted({label for pattern, label in _PATTERNS if re.search(pattern, text or "", re.IGNORECASE)})
    return ScreeningResult(flagged=bool(reasons), method="heuristic", reasons=reasons)


def merge(primary: ScreeningResult, fallback: ScreeningResult) -> ScreeningResult:
    """Flag if either method flags. Keep the primary method name."""
    reasons = sorted(set(primary.reasons) | set(fallback.reasons))
    return ScreeningResult(flagged=primary.flagged or fallback.flagged, method=primary.method, reasons=reasons)
