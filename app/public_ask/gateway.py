"""One public free-question request: validate, answer with the visitor's key, return no secret.

The key arrives as the `X-Gemini-Key` header (never a query parameter: URLs get logged), is used
for this request's two model calls (route, narrate) and is then dropped. It is never logged, stored
or returned, and no exception text reaches the response, because a provider error can quote the
request it rejected.

The pipeline is `ask_nl`'s, restricted to `PUBLIC_TOOLS`: the model ROUTES (picks one query and its
entity names) and NARRATES the rows returned; the graph resolves every name (an unresolvable one is
reported, never guessed); citation-by-reference, `unsupported_mentions` and `miscited_claims` run
here, server-side, where the visitor cannot skip them.

A diet or drug question also gets reference anchors (`tools.reference_anchors`): dataset records
from the release's `reference/` mount, cited as their own class (`[FooDB: …]`, `[DrugCentral: …]`)
in their own sections after the graph answer. A missing or unreadable mount degrades to
`unavailable` and the graph answer is unchanged; anchor failures never become a 500.
"""
from __future__ import annotations

import re

from app.backend import ask_nl
from app.public_ask.llm import ASK_MODEL, GeminiClient, ProviderError
from app.public_ask.tools import MAX_PANEL_MICROBES, PUBLIC_TOOLS, PublicGraphTools, executors, reference_anchors
from app.public_ask.translational import human_focused, human_proximity

# Product questions list many strains (the 15-strain benchmark is 636 characters).
MAX_QUESTION = 1000
# Classic `AIza…` keys and the newer dotted `AQ.…` format.
KEY_SHAPE = re.compile(r"[A-Za-z0-9_.\-]{20,200}")


def _names(value):
    if isinstance(value, str):
        return [part.strip() for part in re.split(r"[,;\n]", value) if part.strip()]
    if isinstance(value, list):
        return [item.strip() for item in value if isinstance(item, str) and item.strip()]
    return []


def answer(question, header_key, store, *, client_factory=None, model=ASK_MODEL, reference_dir=None):
    key = (header_key or "").strip()
    if not KEY_SHAPE.fullmatch(key):
        return 400, {"ok": False, "reason": "BYOK_REQUIRED: paste a Google AI Studio key to ask in plain language."}
    if not isinstance(question, str) or not 3 <= len(question.strip()) <= MAX_QUESTION:
        return 400, {"ok": False, "reason": f"Ask a question of 3 to {MAX_QUESTION} characters."}
    question = question.strip()
    tools = PublicGraphTools(store)
    client = (client_factory or GeminiClient)(key)
    del key
    try:
        routed = ask_nl.route(question, client=client, model=model, tools=PUBLIC_TOOLS)
        if not routed.get("tool"):
            return 200, {"ok": False, "stage": "route", "reason": routed.get("reason"), "answer": None, "rows": []}
        tool, proposed, resolved, unresolved, renamed = routed["tool"], routed.get("args") or {}, {}, [], {}
        for arg, label in PUBLIC_TOOLS[tool]["args"].items():
            if label.endswith("[]"):
                names = _names(proposed.get(arg))[:MAX_PANEL_MICROBES]   # bound lookups before any query
                found = [(name, tools.resolve_entity(name, label[:-2])) for name in names]
                resolved[arg] = list(dict.fromkeys(real for _, real in found if real))
                unresolved += [name for name, real in found if not real]
                renamed.update({name: real for name, real in found if real and real != name.strip().casefold()})
                if not resolved[arg]:
                    return 200, {"ok": False, "stage": "resolve", "tool": tool, "unresolved": unresolved,
                                 "reason": f"none of the named {label[:-2].lower()}s is in this graph", "rows": []}
            else:
                name = proposed.get(arg)
                if not isinstance(name, str) or not name.strip():
                    return 200, {"ok": False, "stage": "resolve", "tool": tool,
                                 "reason": f"the question does not name a {label.lower()}", "rows": []}
                real = tools.resolve_entity(name, label)
                if not real:
                    return 200, {"ok": False, "stage": "resolve", "tool": tool, "unresolved": [name],
                                 "reason": f"'{name}' is not a {label} in this graph", "rows": []}
                resolved[arg] = real
                if real != name.strip().casefold():
                    renamed[name] = real
        rows = executors(tools)[tool](**resolved)
        # One row per relationship: a second hop shared by several strains (lactic acid -> bacterial
        # vaginosis) would otherwise be narrated, and cited, once per strain.
        unique = {}
        for row in rows:
            unique.setdefault((row["source"], row["target"], row["edge_type"]), row)
        rows = list(unique.values())
        # A question about people puts the most human-proximal evidence first, by each row's own
        # quoted sentences (never by the edge-wide `model_systems` union). Order only: no row is
        # dropped, and the selection above is unchanged.
        ordered = human_focused(question)
        if ordered:
            rows.sort(key=human_proximity)
        anchors = _anchors(question, resolved, rows, tools, reference_dir)
        prose, report = ask_nl.narrate(question, tool, rows, client=client, model=model, anchors=anchors)
    except ProviderError as error:
        reason = ("The model provider rejected the key." if error.status in (400, 401, 403)
                  else "The key's quota at the model provider is exhausted." if error.status == 429
                  else "The model provider did not answer. Retry shortly.")
        return 502, {"ok": False, "stage": "provider", "reason": reason}
    except Exception:  # noqa: BLE001 - nothing from an unexpected failure may reach the response
        return 500, {"ok": False, "stage": "internal", "reason": "The question could not be answered."}
    return 200, {"ok": True, "tool": tool, "args": resolved, "unresolved": unresolved, "resolved_as": renamed, "rows": rows,
                 "rows_ordered_by_human_proximity": ordered, "answer": prose, "model": model,
                 "reference_anchors": anchors,
                 "unsupported_mentions": ask_nl.unsupported_mentions(prose, rows, anchors),
                 "miscited_claims": ask_nl.miscited_claims(prose, rows, anchors),
                 "citation_check": ask_nl.check_citations(prose, rows, anchors),
                 "citation_integrity": report}


def _anchors(question, resolved, rows, tools, reference_dir):
    """Reference anchors, or an `unavailable` report if the lookup itself fails: a defect in the
    optional records must not cost the visitor the graph answer their key already paid for."""
    try:
        return reference_anchors(question, resolved, rows, tools.node_class, reference_dir=reference_dir)
    except Exception:  # noqa: BLE001 - degraded, reported, never raised
        return {"status": {"food": "unavailable", "drug": "unavailable"}, "food": [], "drug": [],
                "further_drugs": {}, "provenance": {}}
