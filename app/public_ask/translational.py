"""Per-sentence translational context for the public ask worker: what system a quoted sentence
describes, where in the body, and which substrate it depends on.

Why per sentence, not per edge. An edge's `model_systems` is the UNION of MeSH-derived tags over
every paper behind it (`src/evidence_level.edge_model_systems`), so it says nothing about the one
sentence the narrator quotes. Measured on the live release: `lactic acid ->
acidosis` carries `["Animal", "Human"]` while every quoted sentence is about rumen acidosis in
yaks, cows or goats, and `lactobacillus gasseri -> zno` carries `["Human"]` while its sentences
describe laboratory biosynthesis of ZnO nanoparticles. A tier read from `model_systems` would
have put both at the top of a human-focused answer. The vocabulary also cannot name livestock:
cattle, swine, sheep and fish all collapse into "Animal".

So the system is read from the sentence's own words (its verbatim `condition` is a span of it),
falling back to the paper's title, and the matched cue and its basis travel with the label so a
reader can check it. These are text cues, not a classifier of study design; a sentence with no
cue is reported as `unspecified`, never guessed from the edge.

Positive system: every cue below is an explicit enumeration. A term absent here is not detected.
"""
from __future__ import annotations

import re

# Precedence when one text names several systems: the most remote from a person wins, because
# the failure this guards is a non-human finding narrated as a human effect. All matches are
# still reported in `systems`.
TIERS = ("veterinary", "in_vitro", "animal_model", "human")
# Order of rows for a human-focused question. `unspecified` sits after preclinical in vivo
# evidence and before the two kinds that cannot transfer to a person directly.
HUMAN_PROXIMITY = {"human": 0, "animal_model": 1, "unspecified": 2, "veterinary": 3, "in_vitro": 4}


def _cues(*terms):
    return re.compile(r"\b(?:" + "|".join(terms) + r")\b", re.I)


SYSTEM_CUES = {
    # Livestock, companion and aquaculture animals: their physiology (a rumen above all) has no
    # human counterpart, unlike the rodent models below. Cow's milk, bovine colostrum or serum, dog
    # ownership and allergens are human exposures or reagents, and a guinea pig is a laboratory
    # model, so none of them marks a sentence as veterinary. ("steers" is omitted: it is a verb.)
    "veterinary": _cues(r"rumen", r"ruminal", r"ruminants?", r"cattle", r"cows?(?!['’]?s?['’]? (?:milk|colostrum))",
                        r"bovine(?! milk| colostrum| serum)",
                        r"calf", r"calves", r"heifers?", r"sheep", r"ovine", r"lambs?", r"ewes?",
                        r"goats?", r"caprine", r"yaks?", r"(?<!guinea )pigs?", r"piglets?", r"swine", r"porcine", r"sows",
                        r"poultry", r"broilers?", r"chickens", r"hens?", r"pufferfish", r"teleosts?", r"aquaculture",
                        r"shrimps?", r"horses?", r"equine", r"pon(?:y|ies)", r"dogs?(?! ownership| owners?| allergens?| dander)", r"canine", r"feline",
                        r"livestock", r"feedlot", r"silage", r"ensil\w*", r"forages?"),
    "in_vitro": _cues(r"in vitro", r"ex vivo", r"cell lines?", r"cultured cells", r"cell cultures?",
                      r"co-?cultures?", r"culture media",
                      r"(?:MRS|culture|growth|fermentation|\w+-containing) medium", r"bioreactors?", r"fermenters?", r"batch fermentations?",
                      r"Caco-2", r"HT-?29", r"MCF-?7", r"Hep ?G2", r"HEK ?293", r"RAW ?264\.7", r"organoids?",
                      r"fetal bovine serum", r"green synthesis"),
    "animal_model": _cues(r"mice", r"mouse", r"murine", r"rats?", r"rodents?", r"hamsters?", r"rabbits?", r"guinea pigs?",
                          r"zebrafish", r"drosophila", r"C\. elegans", r"germ-free", r"gnotobiotic",
                          r"animal models?"),
    # `human` before `milk` names a substrate (human milk oligosaccharides), not the study system.
    "human": _cues(r"humans?(?! milk)", r"patients?", r"volunteers?", r"participants?", r"subjects",
                   r"individuals", r"people", r"persons?", r"adults?", r"children", r"child",
                   r"infants?", r"neonates?", r"newborns?", r"women", r"men", r"elderly", r"athletes", r"pregnant",
                   r"cohort", r"clinical trials?", r"randomi[sz]ed", r"placebo"),
}

# Laboratory production of a material by a microbe: a manufacturing method, not host physiology.
# Both halves are required. "Biosynthesis" alone is ordinary metabolism (SCFA, bile acid), and a
# nanoparticle alone may be administered to people; only the two together describe making one.
NANOMATERIAL = _cues(r"nanoparticles?", r"NPs", r"nano-\w+")
SYNTHESIS = _cues(r"green synthesis", r"biosynthe\w*", r"synthesi[sz]\w*")

SITE_CUES = {
    "vaginal": _cues(r"vagina\w*", r"cervicovaginal", r"vaginosis"),
    "rumen": _cues(r"rumen", r"ruminal"),
    "oral": _cues(r"oral cavity", r"mouth", r"dental", r"periodontal", r"saliva", r"salivary", r"gingiva\w*"),
    "skin": _cues(r"skin", r"dermal", r"cutaneous"),
    "gut": _cues(r"gut", r"intestin\w*", r"colon", r"colonic", r"colorectal", r"faecal", r"fecal", r"ileum", r"ileal", r"c[ae]cum",
                 r"bowel", r"gastrointestinal"),
    "respiratory": _cues(r"lungs?", r"airways?", r"respiratory", r"pulmonary"),
    "urinary": _cues(r"urinary", r"bladder"),
    "brain": _cues(r"brain", r"hippocamp\w*", r"cerebral", r"central nervous system"),
}

# Fermentable substrates and precursors whose presence a metabolite's production depends on.
SUBSTRATE_CUES = _cues(r"prebiotics?", r"inulin", r"HMOs?", r"human milk oligosaccharides?",
                       r"oligosaccharides?", r"oligofructose", r"fructo-?oligosaccharides?", r"FOS",
                       r"galacto-?oligosaccharides?", r"GOS", r"XOS", r"xylo-?oligosaccharides?",
                       r"resistant starch", r"hi-maize", r"(?:dietary|fermentable|soluble) fib(?:er|re)s?",
                       r"pectin", r"β-glucans?", r"beta-glucans?", r"arabinoxylans?", r"cellulose",
                       r"cellobiose", r"lactulose", r"tryptophan")

# Words that make a question about people rather than about the graph or a model organism.
HUMAN_FOCUS = _cues(r"humans?", r"clinical", r"patients?", r"persons?", r"people", r"body", r"adults?",
                    r"children", r"child", r"infants?", r"me", r"my")
NOT_HUMAN_FOCUS = _cues(r"body (?:weight|mass|composition|fat)")


def _systems(text: str) -> dict[str, str]:
    """{tier: first matched cue} for every tier whose cues occur in `text`."""
    found = {}
    for tier in TIERS:
        match = SYSTEM_CUES[tier].search(text or "")
        if match:
            found[tier] = match.group(0)
    return found


def study_context(sentence: str, condition: str | None = None, title: str | None = None,
                  substrate: str | None = None) -> dict:
    """The translational label for ONE quoted sentence, with the cue that produced it."""
    text = " ".join(part for part in (sentence, condition) if part)
    synthesis = SYNTHESIS.search(text) if NANOMATERIAL.search(text) else None
    found, basis = _systems(text), "sentence"
    if synthesis and "in_vitro" not in found:
        found["in_vitro"] = synthesis.group(0)
    if not found and title:
        found, basis = _systems(title), "paper title"
    tier = next((name for name in TIERS if name in found), "unspecified")
    substrates = {}
    for name in ([substrate] if substrate else []) + [m.group(0) for m in SUBSTRATE_CUES.finditer(text)]:
        substrates.setdefault(name.casefold(), name)
    substrates = list(substrates.values())
    context = {"tier": tier, "basis": basis if found else "no cue in sentence or title",
               "cue": found.get(tier), "systems": [name for name in TIERS if name in found],
               "sites": [site for site, cue in SITE_CUES.items() if cue.search(text)],
               "lab_synthesis": synthesis is not None}
    if substrates:
        context["substrates_named"] = substrates
    return context


def human_focused(question: str) -> bool:
    return bool(HUMAN_FOCUS.search(NOT_HUMAN_FOCUS.sub(" ", question or "")))


def human_proximity(row: dict) -> int:
    """Sort key for a row: its most human-proximal quoted sentence."""
    ranks = [HUMAN_PROXIMITY[item["study_context"]["tier"]] for item in row.get("sentence_context") or []]
    return min(ranks, default=HUMAN_PROXIMITY["unspecified"])
