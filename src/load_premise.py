"""Set-dependent gate premise check — refuse a load whose input cannot satisfy its own gates.

WHY. Measured 2026-08-04, twice in one day, from one cause.

Most load gates are ROW-LOCAL: they decide from the edge in front of them (grounding, class,
specificity). A few are SET-DEPENDENT: they reason over the WHOLE edge set, so their answer changes
with what else is in the file. Hand one of those a single lane and it does not fail — it answers
confidently about a population it was never given.

  * The **I2 source fence** keeps `Metabolite-[INHIBITS|ACTIVATES|MODULATES]->Enzyme` only when the
    metabolite is produced by a microbe *in the same edge set*. Loaded enzyme-only, it dropped
    **4,496 of 4,496** and logged `dropped 4496 host-derived Metabolite->Enzyme edge(s)`. With the
    Microbe->Metabolite edges present it drops **4**. The log was true about its action and false
    about the world, and it stopped the investigation for a turn.
  * The **strength degeneracy tripwire** is population-statistical. On the enzyme-only set it fired;
    on the full set it passes. It was disabled on the strength of that false alarm, and the
    justification written for the bypass rested on a second badly-framed measurement.

THE GENERALISATION, which is the reusable part: **a gate that reasons over a population cannot
distinguish "this population is degenerate" from "you gave me part of the population."**

And the asymmetry, which is why the harder failure was the one that produced prose: **a refusal
invites checking; an explanation ends it.** The fence's failure was self-limiting — it dropped rows
and said so, so the arithmetic did not add up. The tripwire's was self-reinforcing — it prompted a
search for supporting evidence, and a wrong denominator supplied it.

What this refuses, and what it deliberately does NOT. The check is PREMISE-SPECIFIC, not a blanket
"never load one lane". A blanket refusal cannot tell the enzyme-only load (unsound) from the
cytokine-only load (sound — the fence has no Metabolite->Enzyme edge to act on, so its premise is
vacuously satisfied), and an instrument that cannot separate those encodes less than the rule does.
A gate is only violated when it WOULD ACT on something in this file and the evidence it needs to act
correctly is absent from it.
"""
from __future__ import annotations

from typing import Callable, Iterable

_FENCE_ARMS = {"INHIBITS", "ACTIVATES", "MODULATES"}
_SOURCE_ARMS = {"PRODUCES", "CONVERTS"}


def _is_met_enz(e: dict) -> bool:
    return (e.get("src_class") == "Metabolite" and e.get("dst_class") == "Enzyme"
            and e.get("edge_type") in _FENCE_ARMS)


def _is_mic_met(e: dict) -> bool:
    return (e.get("src_class") == "Microbe" and e.get("dst_class") == "Metabolite"
            and e.get("edge_type") in _SOURCE_ARMS)


# ENUMERATED, so a fourth set-dependent gate added later trips the registry test rather than
# silently widening the class. `enforced=False` means we KNOW it is set-dependent and have chosen
# not to hard-refuse on it — with the reason stated, not omitted.
SET_DEPENDENT_GATES: list[dict] = [
    {
        "name": "I2_source_fence",
        "enforced": True,
        "acts_on": _is_met_enz,
        "requires": _is_mic_met,
        "why": ("keeps Metabolite->Enzyme only when the metabolite is microbe-produced IN THE SAME "
                "SET; without Microbe->Metabolite edges present it drops the entire lane and "
                "reports it as host-derived biology"),
    },
    {
        "name": "strength_degeneracy_tripwire",
        "enforced": False,
        "acts_on": None,
        "requires": None,
        "why": ("population-statistical: a lane-partial file can look degenerate and abort the "
                "load. NOT hard-refused here because it FAILS LOUD — the danger is a human "
                "bypassing a false alarm, which no input check can prevent. Verified 2026-08-04: "
                "fires on enzyme-only, passes on the full set."),
    },
    {
        "name": "conflict_surfacing",
        "enforced": False,
        "acts_on": None,
        "requires": None,
        "why": ("contradiction detection needs BOTH signs of a pair present; a lane-partial file "
                "under-reports. Inert by default (EVIDENCE_GRAPH_CONFLICT_SURFACING off), so it is "
                "enumerated rather than enforced."),
    },
]


def check_load_premise(edges: Iterable[dict], *, gates: list[dict] | None = None) -> list[str]:
    """Return a list of violation messages (empty = the input can satisfy every enforced gate)."""
    rows = list(edges)
    out: list[str] = []
    for g in (gates if gates is not None else SET_DEPENDENT_GATES):
        if not g.get("enforced"):
            continue
        acts: Callable = g["acts_on"]
        reqs: Callable = g["requires"]
        n_acts = sum(1 for e in rows if acts(e))
        if not n_acts:
            continue                      # gate cannot act on this file — premise vacuously met
        n_reqs = sum(1 for e in rows if reqs(e))
        if n_reqs == 0:
            out.append(
                f"{g['name']}: this file has {n_acts:,} edge(s) the gate WILL act on and ZERO of "
                f"the edges it needs to act correctly. It {g['why']}. Loading now would delete or "
                f"mis-explain those {n_acts:,} edges. Add the required edges to the input, or load "
                f"the full set."
            )
    return out
