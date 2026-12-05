ARMS = {
    "biometrail": "BiomeTrail v1 (Directed-Path + Sentence-Context)",
    "full_rag": "Full-Text + Abstract RAG",
    "abstract_rag": "Abstract-Only RAG",
    "closed_book": "Closed-Book LLM",
}


DIMENSIONS = (
    "host_target_mechanistic_path_recovery", "exact_span_citation_attribution",
    "context_provenance_conflict_fidelity", "exact_taxon_abstention",
)


ATTRIBUTIONS = (
    "supported", "partial", "contradicted", "unsupported", "missing_citation", "unresolved_citation",
)


RATINGS = ("pass", "partial", "fail", "not_applicable")


SHORT_ARM = {"biometrail": "BiomeTrail", "full_rag": "Full-text RAG", "abstract_rag": "Abstract RAG",
             "closed_book": "Closed book"}
