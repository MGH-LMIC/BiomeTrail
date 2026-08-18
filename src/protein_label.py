"""Human-readable labels for UniProtKB accessions, for ANNOTATOR-FACING surfaces.

Expert kits render the CURIE's label so the annotator can judge "do the underlined words mean this
database entry?". For UniProtKB the label came from `uniprot_human_receptors.tsv`, whose columns are
`Entry` and `Gene Names` — so `UniProtKB:Q15116` was displayed as **"PDCD1"**.

Q15116 is the PROTEIN (PDCD1_HUMAN, "Programmed cell death protein 1"). PDCD1 is the GENE that
encodes it. Shown a protein accession labelled with a gene symbol, a pathologist reading
"anti-PD-1 therapy" — unambiguously the protein — correctly objected that the entry named a gene,
and rejected a binding that was **right**. Opus adjudication: *"she rejected the label, not the
entity"*. The grounding was correct and our display manufactured the disagreement.

Why this is not a one-line column swap, measured before writing it.
Against the 854 UniProtKB accessions in the served graph:

    uniprot_human_receptors_v2.tsv  "Protein names"  ->  619 = 72.5%
    uniprot_human_receptors.tsv     "Gene Names"     ->  723 = 84.7%
    in NEITHER                                       ->  131

**v2 alone LOSES a label for 12.2% of accessions v1 can name — including Q15116 itself, which is in
v1 and absent from v2.** Swapping the column would have fixed the headline case in principle and
broken it in practice. Hence a cascade, and hence the disclosure below.

The second half of the fix is disclosure, not coverage. Where only a gene symbol exists we still
show it — a bare CURIE is worse — but we say what it is: `"PDCD1 (gene symbol — this identifier is
the PROTEIN)"`. That sentence is what would have stopped E046 even with zero protein-name coverage,
because the annotator's objection was precisely that the label named a gene. Coverage helps; naming
the ambiguity is what removes the failure.

This module is deliberately SEPARATE from `grounding_validator.build_curie_labeler`. That labeler
feeds the paid validation path, where changing what the model is shown would invalidate measured
rates. Annotator display and validator input are different consumers and must be free to differ.
"""
from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_DUMPS = _ROOT / "artifacts" / "grounding" / "dumps"
_V2 = _DUMPS / "uniprot_human_receptors_v2.tsv"      # Entry, Gene Names (primary), Protein names, …
_V1 = _DUMPS / "uniprot_human_receptors.tsv"         # Entry, Gene Names

# UniProt packs synonyms into the name field as trailing parentheticals:
#   "Toll-like receptor 4 (hToll) (CD antigen CD284)"
# The RECOMMENDED name is the leading segment. Keeping the tail would push the real name off the
# end of a fixed-width kit cell — which is its own display defect.
_PARENTHETICAL_TAIL = re.compile(r"\s*\((?:[^()]|\([^()]*\))*\)\s*$")


def _read(path: Path, col: str) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    with path.open(encoding="utf-8", errors="ignore") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            entry = (row.get("Entry") or "").strip()
            val = (row.get(col) or "").strip()
            if entry and val:
                out[entry] = val
    return out


@lru_cache(maxsize=1)
def _protein_names() -> dict[str, str]:
    return _read(_V2, "Protein names")


@lru_cache(maxsize=1)
def _gene_names() -> dict[str, str]:
    return _read(_V1, "Gene Names")


def recommended_name(protein_names_field: str) -> str:
    """The recommended name: the leading segment before UniProt's synonym parentheticals."""
    name = (protein_names_field or "").strip()
    prev = None
    while name != prev:                       # strip repeatedly: "X (a) (b)" -> "X"
        prev = name
        name = _PARENTHETICAL_TAIL.sub("", name).strip()
    return name or (protein_names_field or "").strip()


def uniprot_label(accession: str) -> tuple[str, str]:
    """(label, source) for a bare accession. `source` is one of protein_name | gene_symbol | none.

    The caller MUST render `source` — a gene symbol shown as if it were the protein's name is the
    exact defect this module exists to remove, and silently substituting one for the other would
    reproduce it with better data.
"""
    acc = (accession or "").strip()
    if not acc:
        return "", "none"
    p = _protein_names().get(acc)
    if p:
        return recommended_name(p), "protein_name"
    g = _gene_names().get(acc)
    if g:
        # Gene Names is space-separated with the primary symbol first.
        return g.split()[0], "gene_symbol"
    return "", "none"


def display_label(curie: str) -> str:
    """Annotator-facing string for a UniProtKB CURIE. Non-UniProt CURIEs return ''.

    Returns the protein's recommended name where known; otherwise the gene symbol EXPLICITLY marked
    as such, so the reader is never invited to judge a protein accession against a gene symbol
    presented as its name.
"""
    if not curie or not curie.startswith("UniProtKB:"):
        return ""
    label, source = uniprot_label(curie.split(":", 1)[1])
    if source == "protein_name":
        return label
    if source == "gene_symbol":
        return f"{label} (gene symbol — this identifier is the PROTEIN)"
    return ""
