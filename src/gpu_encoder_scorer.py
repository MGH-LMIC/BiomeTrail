"""Model-backed context-conditioned similarity scorer for ``LocalGPUEncoderBackend``.

Given ``(surface, sentence, concept_label)`` it returns a score in ~[0,1]: how strongly the span, as
used in its sentence, denotes the grounded concept. The backend KEEPs a grounding when the score
clears a gold-calibrated threshold (recall-protective: only confident-low scores drop).

Strategies (the hardware-model brief said 'benchmark first', so all three are pluggable and the
benchmark picks the winner on blind_121):
  - ``biencoder``          : cosine(embed(surface), embed(label))            — context-free synonym match
  - ``context_biencoder``  : cosine(embed(surface + sentence), embed(label)) — the doc-preferred context use
  - ``cross_encoder``      : a CrossEncoder relevance score over (mention-in-context, label)

The default encoder is SapBERT (biomedical synonym space, ~110M, BERT-scale — fits the titan x cc 5.2
constraint: no bf16 / no FlashAttention-2). Heavy imports (torch/transformers) are deferred to the
build call so importing this module — or injecting a fake ``embed`` in tests — costs nothing.
"""
from __future__ import annotations

from typing import Callable, Optional

import numpy as np

from src.hyperparams_config import HP

DEFAULT_BIENCODER = "cambridgeltl/SapBERT-from-PubMedBERT-fulltext"
DEFAULT_CROSS = "cross-encoder/ms-marco-MiniLM-L-6-v2"

_MODEL_CACHE: dict = {}


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def _context_text(surface: str, sentence: str) -> str:
    """Mention-in-context string: the surface, then its sentence, so the encoder sees the disambiguating
    context a bare synonym match would miss (the homograph case)."""
    surface = (surface or "").strip()
    sentence = (sentence or "").strip()
    return f"{surface}. {sentence}".strip(". ").strip() if sentence else surface


def _load_hf_embed(model_id: str, device: str) -> Callable[[list], np.ndarray]:
    """Build a batched embed(texts)->[n,d] using a HF encoder (CLS pooling, L2-normalized). Cached."""
    key = (model_id, device)
    if key not in _MODEL_CACHE:
        import torch  # deferred
        from transformers import AutoModel, AutoTokenizer

        tok = AutoTokenizer.from_pretrained(model_id)
        model = AutoModel.from_pretrained(model_id).to(device).eval()
        _MODEL_CACHE[key] = (tok, model, torch)
    tok, model, torch = _MODEL_CACHE[key]

    def embed(texts: list) -> np.ndarray:
        with torch.no_grad():
            enc = tok(list(texts), padding=True, truncation=True, max_length=HP.Grounding.ENCODER_MAX_LENGTH,
                      return_tensors="pt").to(device)
            out = model(**enc).last_hidden_state[:, 0, :]  # CLS
        return out.detach().cpu().numpy()

    return embed


def build_scorer(strategy: str = "context_biencoder", model_id: Optional[str] = None,
                 device: str = "cpu", embed: Optional[Callable[[list], np.ndarray]] = None,
                 predict: Optional[Callable[[list], list]] = None) -> Callable[[str, str, str], float]:
    """Return a ``score(surface, sentence, label) -> float``. Inject ``embed`` (bi-encoders) or
    ``predict`` (cross-encoder) to test the logic without loading a model."""
    if strategy == "cross_encoder":
        if predict is None:
            from sentence_transformers import CrossEncoder  # deferred
            ce = CrossEncoder(model_id or DEFAULT_CROSS, device=device)
            predict = ce.predict

        def score_cross(surface: str, sentence: str, label: str) -> float:
            return float(predict([(_context_text(surface, sentence), label)])[0])

        return score_cross

    if embed is None:
        embed = _load_hf_embed(model_id or DEFAULT_BIENCODER, device)

    if strategy == "biencoder":
        def score_bi(surface: str, sentence: str, label: str) -> float:
            v = embed([surface, label])
            return _cosine(v[0], v[1])
        return score_bi

    # default: context_biencoder
    def score_ctx(surface: str, sentence: str, label: str) -> float:
        v = embed([_context_text(surface, sentence), label])
        return _cosine(v[0], v[1])
    return score_ctx
