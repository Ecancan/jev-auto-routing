"""Acceptance classifier: was a session's first delivered answer accepted?

Pure function(s) over plain text in, label + reason + rubric_version out. No
I/O, no session storage access, no provider calls -- callers (a future
importer, a future live-tagging path) hand it already-extracted plain
strings. Tests use only invented TR/EN fixtures; this module never reads a
real transcript.

Labels (``docs/session-evolution-plan.md`` step 2):
  accepted            explicit, unambiguous endorsement of the first answer,
                       no correction anywhere in the sequence.
  positive_reasoning   NOT a label on its own here, but a separate boolean on
                       every result: the user praised the reasoning/approach
                       specifically. It can co-occur with any label and is
                       never counted as an extra acceptance vote.
  rejected_rework      an explicit correction, or a request to redo/fix the
                       first answer. Once a message triggers this, no later
                       message can earn the ORIGINAL answer credit back --
                       "devam" or approval after that point is about the
                       revision, not the first-pass answer.
  unknown              no unambiguous signal: silence, an unrelated topic
                       change, "devam"/"continue" alone, or nothing left
                       after excluding quotes/tool output/duplicates.
  abstain              the reference itself is ambiguous (unclear which prior
                       answer a message is about).

Turkish note: "mantikli ama yanlis" ("makes sense but wrong") praises the
reasoning and rejects the result in the same breath, so it is
rejected_rework with positive_reasoning=True, never accepted.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable

RUBRIC_VERSION = "v1"


@dataclass(frozen=True)
class ClassificationResult:
    label: str
    positive_reasoning: bool
    reason_code: str
    rubric_version: str = RUBRIC_VERSION

    def as_dict(self) -> dict:
        return {"label": self.label, "positive_reasoning": self.positive_reasoning,
                "reason_code": self.reason_code, "rubric_version": self.rubric_version}


# -- exclusion: quoted/compacted history, tool output, model self-praise, duplicates --

_QUOTE_PREFIXES = ("> ", ">", "quote:", "alinti:", "alıntı:")
_EXCLUDED_MARKERS = ("[tool_result", "<tool_result", "[history]", "[compacted", "[self_praise",
                     "[assistant_self_note")


def _is_excluded(msg: str) -> bool:
    lowered = msg.strip().lower()
    if not lowered:
        return True
    if lowered.startswith(_QUOTE_PREFIXES):
        return True
    return any(lowered.startswith(marker) for marker in _EXCLUDED_MARKERS)


# -- message-level signal detection (TR + EN, case-insensitive keyword heuristics) --

_ACCEPT_PATTERNS = (
    r"\bthanks?\b", r"\bthank you\b", r"\bthat works\b", r"\bthat'?s correct\b",
    r"\blooks good\b", r"\block?s great\b", r"\blgtm\b", r"\bperfect\b",
    r"\bexactly what i needed\b", r"\bthis is correct\b", r"\bworks great\b", r"\bnailed it\b",
    r"te+şekkür", r"\bsa[ğg]ol\b", r"harika oldu", r"bu doğru", r"tam istediğim",
    r"\bçalıştı\b", r"\bmükemmel\b", r"tam olmuş", r"\beline sağlık\b",
)
_REASONING_PRAISE_PATTERNS = (
    r"good reasoning", r"nice approach", r"makes sense", r"sound logic", r"smart approach",
    r"good thinking", r"well reasoned",
    r"mantıklı", r"mantikli", r"güzel yaklaşım", r"mantığın doğru", r"düşünce tarzın iyi",
)
_REJECT_PATTERNS = (
    r"\bwrong\b", r"\bthat'?s broken\b", r"\bdoesn'?t work\b", r"\bfix this\b", r"\bredo\b",
    r"\bincorrect\b", r"\bnot right\b", r"\bthat'?s not it\b", r"\bthis is broken\b",
    r"\bplease redo\b", r"\bthat'?s not what i asked\b",
    r"yanlış", r"yanlis", r"hata var", r"çalışmıyor", r"calismiyor", r"\bdüzelt\b", r"\bduzelt\b",
    r"bu olmadı", r"yeniden yap", r"\bbozuk\b",
)
_CONTINUE_PATTERNS = (
    r"\bcontinue\b", r"\bgo ahead\b", r"\bkeep going\b", r"\bproceed\b",
    r"\bdevam\b",
)
_AMBIGUOUS_PATTERNS = (
    r"which (one|answer)\b", r"\bthat one\b.*\?", r"hangisi", r"hangi cevap", r"hangi yanıt",
)


def _matches_any(patterns: Iterable[str], text: str) -> bool:
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def _classify_message(msg: str) -> str:
    """One of: ambiguous, reasoning_praise_and_reject, reject, reasoning_praise,
    accept, continue, neutral."""
    if _matches_any(_AMBIGUOUS_PATTERNS, msg):
        return "ambiguous"
    has_reject = _matches_any(_REJECT_PATTERNS, msg)
    has_praise = _matches_any(_REASONING_PRAISE_PATTERNS, msg)
    if has_reject and has_praise:
        return "reasoning_praise_and_reject"
    if has_reject:
        return "reject"
    if has_praise:
        return "reasoning_praise"
    if _matches_any(_ACCEPT_PATTERNS, msg):
        return "accept"
    if _matches_any(_CONTINUE_PATTERNS, msg):
        return "continue"
    return "neutral"


def classify_first_answer(messages: Iterable[str]) -> ClassificationResult:
    """Classify the ORIGINAL delivered answer from a session's subsequent user messages.

    *messages* is an ordered sequence of plain user-turn strings that followed
    the first delivered answer (invented fixtures in tests; never real
    transcript content). Order matters: an explicit correction permanently
    invalidates the original answer's first-pass credit, even if a later
    message approves a revision -- that approval is the revision's credit,
    not this classification's.
    """
    messages = [m for m in messages if isinstance(m, str)]
    non_empty = [m for m in messages if m.strip()]
    if not non_empty:
        return ClassificationResult("unknown", False, "silence_no_followup")

    label = "unknown"
    reason_code = "no_unambiguous_signal"
    positive_reasoning = False
    rejected_locked = False
    seen: set[str] = set()
    considered_any = False

    for raw in non_empty:
        msg = raw.strip()
        if _is_excluded(msg):
            continue
        if msg in seen:
            continue  # duplicate re-delivery of the same message
        seen.add(msg)
        considered_any = True

        kind = _classify_message(msg)
        if kind == "ambiguous":
            return ClassificationResult("abstain", positive_reasoning, "ambiguous_reference")
        if kind == "reasoning_praise_and_reject":
            positive_reasoning = True
            label, reason_code, rejected_locked = "rejected_rework", "reasoning_praised_but_result_rejected", True
            continue
        if kind == "reject":
            label, reason_code, rejected_locked = "rejected_rework", "explicit_correction_requested", True
            continue
        if kind == "reasoning_praise":
            positive_reasoning = True
            continue
        if kind == "accept":
            if not rejected_locked:
                label, reason_code = "accepted", "explicit_unambiguous_endorsement"
            # else: this endorsement follows a correction, so it approves the
            # revision, not the first-pass answer -- first-pass credit stays lost.
            continue
        if kind == "continue":
            continue  # authorizes further work; proves nothing about the first answer
        # "neutral": a genuinely new/unrelated request, or anything else with no
        # signal either way -- proves nothing about the original answer either.

    if not considered_any:
        # Everything was excluded (quotes, tool output, duplicates) or blank.
        return ClassificationResult("unknown", positive_reasoning, "no_admissible_signal")
    return ClassificationResult(label, positive_reasoning, reason_code)


# -- live, single-message reaction (docs/evolution/live-evaluation-plan.md) ------

LIVE_RUBRIC_VERSION = "live-v1"

# label -> credit toward the previous turn's acceptance score. ``None`` means
# "no verdict": the turn is recorded but excluded from acceptance rates.
REACTION_CREDIT = {
    "accepted": 1.0,      # explicit endorsement
    "weak_accept": 0.5,   # user moved on to a new request without complaint
    "rejected": 0.0,      # explicit correction / failure signal / /routewise bad
    "continued": None,    # "devam"/"continue": same task, nothing proven yet
    "abstain": None,      # ambiguous reference
}


@dataclass(frozen=True)
class Reaction:
    label: str
    positive_reasoning: bool
    reason_code: str
    new_task: bool          # True when this message starts a new task (topic change)
    rubric_version: str = LIVE_RUBRIC_VERSION

    @property
    def credit(self):
        return REACTION_CREDIT.get(self.label)


def classify_reaction(message: str) -> Reaction | None:
    """Label the PREVIOUS delivered turn from the user's next message alone.

    Returns None when the message carries nothing admissible (blank, quoted
    history, tool output) -- the caller then leaves the previous turn pending.
    Topic change (a request with no accept/reject signal) is a weak accept and
    opens a new task; accept also closes the task so the next message starts one.
    """
    if not isinstance(message, str):
        return None
    msg = message.strip()
    if _is_excluded(msg):
        return None
    kind = _classify_message(msg)
    if kind == "ambiguous":
        return Reaction("abstain", False, "ambiguous_reference", new_task=False)
    if kind == "reasoning_praise_and_reject":
        return Reaction("rejected", True, "reasoning_praised_but_result_rejected", new_task=False)
    if kind == "reject":
        return Reaction("rejected", False, "explicit_correction_requested", new_task=False)
    if kind in ("accept", "reasoning_praise"):
        return Reaction("accepted", kind == "reasoning_praise", "explicit_endorsement", new_task=True)
    if kind == "continue":
        return Reaction("continued", False, "continue_same_task", new_task=False)
    return Reaction("weak_accept", False, "moved_on_without_complaint", new_task=True)
