"""Role skill playbooks for the specialist analysts.

The playbooks are **methodology only** -- general practice for doing a kind of
analysis well.  They never contain market data, ticker specifics or numbers,
so injecting them into a prompt cannot violate the information-isolation
invariant (each analyst still sees exactly one data slice).

Why these exist: an evidence-gated citation rule tells the model *what it must
cite*, not *how to reason*.  A short, role-specific checklist measurably
changes what the analyst looks for and what it refuses to conclude from thin
data.  Keep entries short: every line costs tokens on every call.

``flow`` is deliberately absent -- ``src/agents/flow_analyst.py`` is a
deterministic rubric, not an LLM role.
"""

from __future__ import annotations

from typing import Dict, Tuple

__all__ = ["ROLE_PLAYBOOKS", "playbook_for"]

ROLE_PLAYBOOKS: Dict[str, Tuple[str, ...]] = {
    "fundamental": (
        "Start with quality: margins, returns and cash conversion before valuation.",
        "A low multiple on high leverage or shrinking earnings is a value trap, not cheapness.",
        "Compare valuation only against the sector context supplied; do not import outside benchmarks.",
        "Separate reported figures from adjusted or one-off items.",
        "Treat missing fields as uncertainty: lower confidence instead of inferring them.",
    ),
    "technical": (
        "Name the regime first: trend, range or breakdown, using the supplied series only.",
        "A z-score is a location, not a signal; confirm it with momentum slope and volatility.",
        "Derive support and resistance from the supplied highs and lows; never recall levels.",
        "Distinguish an oversold bounce from a falling knife: negative momentum and rising volatility favour caution.",
        "Separate statistical edge from tradeable edge; note timing and cost when they matter.",
        "A short or noisy sample lowers confidence.",
    ),
    "sentiment": (
        "Weight by recency and source quality; a single headline is weak evidence.",
        "Separate company-specific catalysts from sector or macro noise.",
        "Distinguish reported facts from opinion and headline framing.",
        "Look for corroboration across independent items; clusters beat one-offs.",
        "Absence of bad news is not good news: state what is missing.",
    ),
    "macro": (
        "Classify the regime first (risk_on, risk_off or panic) and cite the components that drove it.",
        "Trace transmission: which sectors and factors this backdrop helps or hurts.",
        "Distinguish levels from changes; an elevated but stable reading differs from a deteriorating one.",
        "Do not forecast the macro path; assess the current backdrop and its uncertainty.",
        "Flag stale or thin data explicitly.",
    ),
    "insider": (
        "Cluster and direction beat size: several insiders acting together is the signal.",
        "Separate open-market buys and sells from option exercises, tax withholding and 10b5-1 plans.",
        "Scale transactions against the insider's role and holdings when supplied.",
        "Form 144 is intent, not execution; do not treat it as a completed sale.",
        "Context matters: selling into strength differs from selling into a drawdown.",
    ),
    "institutional": (
        "13F data is a lagged, long-only snapshot: a slow signal, not a trade trigger.",
        "Position changes matter more than absolute holdings.",
        "New and closed positions are stronger evidence than incremental adds or trims.",
        "Whale alerts need size context; a large holder trimming one percent is noise.",
        "No data means no signal: never read neutrality into an absent feed.",
    ),
    "options_flow": (
        "Unusual volume can be hedging, not direction: check contract type, strike and expiry.",
        "Short-dated out-of-the-money puts are often portfolio insurance.",
        "Premium and vol/OI ratio carry more information than raw contract count.",
        "Skew and implied volatility matter; extreme IV may be event-driven rather than directional.",
        "A ladder across strikes is stronger evidence than a single print.",
    ),
}


def playbook_for(name: str) -> Tuple[str, ...]:
    """Return the role playbook for ``name`` (empty tuple when none)."""
    return ROLE_PLAYBOOKS.get(str(name or "").strip().lower(), ())
