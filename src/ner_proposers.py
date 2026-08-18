"""
A proposer only *proposes* candidate spans for recall; precision is the grounding
gate's job (`src.hybrid_ner`). ``ScispacyProposer`` wraps scispaCy en_ner_bc5cdr_md —
CHEMICAL→METABOLITE, DISEASE→OUTCOME — emitted as ``ProposedSpan`` with the model's
verbatim char offsets. bc5cdr is deliberately noisy (it mis-tags microbes as CHEMICAL);
those drop downstream because they do not ground to ChEBI. Model load is lazy + guarded
(``.available``) so the proposer is importable and the suite green even when the model
is absent.
"""
from __future__ import annotations

from typing import Optional

from src.hybrid_ner import ProposedSpan
from src.spine_ontology import NodeClass

BC5CDR_LABEL_MAP = {
    "CHEMICAL": NodeClass.METABOLITE,
    "DISEASE": NodeClass.OUTCOME,
}


def spacy_ents_to_proposed(ents, label_map: dict) -> list[ProposedSpan]:
    """Map spaCy entities (anything with .text/.label_/.start_char/.end_char) to
    ProposedSpans via label_map; entities whose label is unmapped are skipped."""
    out: list[ProposedSpan] = []
    for ent in ents:
        node_class = label_map.get(ent.label_)
        if node_class is None:
            continue
        out.append(ProposedSpan(
            text=ent.text, start=ent.start_char, end=ent.end_char, hinted_class=node_class,
        ))
    return out


class ScispacyProposer:
    """CandidateProposer backed by a scispaCy NER pipeline (default: en_ner_bc5cdr_md)."""

    def __init__(self, model: str = "en_ner_bc5cdr_md", label_map: Optional[dict] = None):
        self.model = model
        self._label_map = label_map if label_map is not None else BC5CDR_LABEL_MAP
        self._nlp = None
        self._available: Optional[bool] = None

    @property
    def available(self) -> bool:
        if self._available is None:
            self._load()
        return bool(self._available)

    def _load(self) -> None:
        try:
            import spacy
            self._nlp = spacy.load(self.model)
            self._available = True
        except Exception:
            self._nlp = None
            self._available = False

    def propose(self, sentence: str) -> list[ProposedSpan]:
        if not self.available:
            return []
        return spacy_ents_to_proposed(self._nlp(sentence).ents, self._label_map)


# --- GLiNER: zero-shot open-vocab NER across all four spine classes -----------

GLINER_LABEL_MAP = {
    "metabolite": NodeClass.METABOLITE,
    "receptor": NodeClass.RECEPTOR,
    "microorganism": NodeClass.MICROBE,
    "disease": NodeClass.OUTCOME,
    "drug": NodeClass.DRUG,
    "medication": NodeClass.DRUG,
}


def gliner_ents_to_proposed(entities, label_map: dict) -> list[ProposedSpan]:
    """Map GLiNER entity dicts ({text,label,start,end}) to ProposedSpans via
    label_map; entities whose label is unmapped are skipped."""
    out: list[ProposedSpan] = []
    for ent in entities:
        node_class = label_map.get(ent["label"])
        if node_class is None:
            continue
        out.append(ProposedSpan(
            text=ent["text"], start=ent["start"], end=ent["end"], hinted_class=node_class,
        ))
    return out


class GlinerProposer:
    """CandidateProposer backed by GLiNER (zero-shot). One model proposes all four
    spine classes via the label set; covers the receptor + microbe lanes bc5cdr cannot.
    ``available`` is a cheap package check; the (heavy) model loads lazily on first
    propose() and is cached on the instance."""

    def __init__(self, model_id: str = "urchade/gliner_medium-v2.1",
                 label_map: Optional[dict] = None, threshold: float = 0.5,
                 device: Optional[str] = None):
        self.model_id = model_id
        self._label_map = label_map if label_map is not None else GLINER_LABEL_MAP
        self.threshold = threshold
        self.device = device          # None = auto (mps if available, else cpu)
        self._model = None

    def _resolve_device(self) -> str:
        if self.device:
            return self.device
        try:
            import torch
            if torch.backends.mps.is_available():
                return "mps"
        except Exception:
            pass
        return "cpu"

    @property
    def available(self) -> bool:
        import importlib.util
        return importlib.util.find_spec("gliner") is not None

    def _ensure_model(self) -> None:
        if self._model is None:
            import os
            os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")  # any unsupported op -> CPU, no crash
            from gliner import GLiNER
            model = GLiNER.from_pretrained(self.model_id)
            device = self._resolve_device()
            if device != "cpu":
                try:
                    model = model.to(device)
                except Exception:
                    device = "cpu"
            self._model = model
            self.device = device

    def propose(self, sentence: str) -> list[ProposedSpan]:
        if not self.available:
            return []
        try:
            self._ensure_model()
        except Exception:
            return []
        ents = self._model.predict_entities(
            sentence, list(self._label_map.keys()), threshold=self.threshold)
        return gliner_ents_to_proposed(ents, self._label_map)
