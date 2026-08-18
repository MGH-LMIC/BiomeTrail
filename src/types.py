from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional, Type, TypeVar


@dataclass
class PaperRecord:
    pmid: str
    title: str
    abstract: str
    query: str
    retrieval_date: str
    source: str = "pubmed"
    pmcid: Optional[str] = None
    doi: Optional[str] = None
    journal: Optional[str] = None
    issn: Optional[str] = None
    year: Optional[int] = None
    language: Optional[str] = None
    impact_factor: Optional[float] = None
    quartile: Optional[str] = None
    full_text_path: Optional[str] = None


@dataclass
class RadiomicMention:
    mention_id: str
    pmid: str
    sentence: str
    span_start: int
    span_end: int
    raw_feature: str
    canonical_feature: str
    ibsi_id: str
    confidence: float
    mapping_method: str
    evidence: str
    feature_family: str
    node_type: str
    ontology_namespace: str
    modality: Optional[str] = None
    body_location: Optional[str] = None
    disease: Optional[str] = None
    claim_hint: Optional[str] = None
    subject_node_type: Optional[str] = None
    subject_node: Optional[str] = None


@dataclass
class EntitySentenceRecord:
    record_id: str
    pmid: str
    sentence: str
    sentence_index: int
    diseases: list[dict[str, Any]]
    microbes: list[dict[str, Any]]
    source_text: str
    extraction_meta: dict[str, Any]
    paper_title: Optional[str] = None


@dataclass
class RelationInputRecord:
    row_id: str
    pmid: str
    sentence: str
    microbe: str
    disease: str
    subject_node_type: str
    subject_node: str
    impact_factor: Optional[float] = None
    quartile: Optional[str] = None
    entity_sentence_id: Optional[str] = None
    disease_cui: Optional[str] = None
    microbe_cui: Optional[str] = None
    radiomic_features: Optional[list[str]] = None
    has_radiomics_context: Optional[bool] = None
    source: Optional[str] = None


@dataclass
class EdgeCandidate:
    edge_id: str
    pmid: str
    radiomic_feature: str
    subject_node_type: str
    subject_node: str
    object_node_type: str
    object_node: str
    graph_rel_type: str
    relation_type: str
    evidence_type: str
    confidence: float
    evidence: str
    verification_passed: bool
    microbe: Optional[str] = None
    disease: Optional[str] = None
    r_value: Optional[float] = None
    figure_id: Optional[str] = None
    journal: Optional[str] = None
    title: Optional[str] = None
    pmcid: Optional[str] = None
    publication_year: Optional[int] = None
    impact_factor: Optional[float] = None
    quartile: Optional[str] = None
    issn: Optional[str] = None
    feature_family: Optional[str] = None
    claim_hint: Optional[str] = None
    assertion_level: str = "direct_evidence"


@dataclass
class BridgeHypothesis:
    hypothesis_id: str
    pmid: str
    microbe_or_signature: str
    microbe_or_signature_type: str
    phenotype: str
    phenotype_node_type: str
    disease: str
    evidence_fragments: list[str]
    bridge_reason: str
    confidence: float
    not_for_graph_ingestion: bool = True


T = TypeVar("T")


def to_dict(record: Any) -> Dict[str, Any]:
    if hasattr(record, "__dataclass_fields__"):
        return asdict(record)
    if isinstance(record, dict):
        return record
    raise TypeError(f"Unsupported record type: {type(record)!r}")


def from_dict(record_cls: Type[T], payload: Dict[str, Any]) -> T:
    if not hasattr(record_cls, "__dataclass_fields__"):
        raise TypeError(f"Expected dataclass type, got: {record_cls!r}")
    fields = record_cls.__dataclass_fields__  # type: ignore[attr-defined]
    filtered = {k: v for k, v in payload.items() if k in fields}
    return record_cls(**filtered)  # type: ignore[misc]


__all__ = [
    "PaperRecord",
    "RadiomicMention",
    "EntitySentenceRecord",
    "RelationInputRecord",
    "EdgeCandidate",
    "BridgeHypothesis",
    "to_dict",
    "from_dict",
]
