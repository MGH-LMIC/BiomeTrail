import type { EvidenceEdge, EvidencePayload, PublicReceipt, RawLink } from "./api";

export const WALKTHROUGH_TITLE = "Roseburia, butyrate, and colorectal cancer";
export const WALKTHROUGH_HASH = "#walkthrough=roseburia";
export const ROSEBURIA = "roseburia intestinalis";

export type WalkthroughStep = 1 | 2 | 3;

export interface WalkthroughSource {
  label: string;
  link: RawLink;
  from: string;
  to: string;
  pmid: string;
}

export const PRODUCTION: WalkthroughSource = {
  label: "Open production evidence",
  link: { source: ROSEBURIA, target: "butyrate", edge_type: "PRODUCES" },
  from: "NCBITaxon:166486", to: "CHEBI:17968", pmid: "15466518",
};

export const MACROPHAGES: WalkthroughSource = {
  label: "Open macrophage evidence",
  link: { source: "butyrate", target: "histone deacetylase", edge_type: "INHIBITS" },
  from: "CHEBI:17968", to: "EC:3.5.1.98", pmid: "24390544",
};

export const TLR5_BINDING: WalkthroughSource = {
  label: "Open TLR5 binding evidence",
  link: { source: "butyrate", target: "tlr5", edge_type: "BINDS" },
  from: "CHEBI:17968", to: "UniProtKB:O60602", pmid: "37491158",
};

export const T_CELL_ACTIVATION: WalkthroughSource = {
  label: "Open T-cell activation evidence",
  link: { source: "tlr5", target: "t cell activation", edge_type: "TRIGGERS" },
  from: "UniProtKB:O60602", to: "GO:0042110", pmid: "37491158",
};

/** Resolve this study on this directed relation, preserving the API's aligned receipt indices. */
export function walkthroughReceipts(data: EvidencePayload | null, source: WalkthroughSource) {
  const matches = new Map<EvidenceEdge, Set<number>>();
  if (!data || data.src !== source.link.source || data.dst !== source.link.target
      || data.src_grounding !== source.from || data.dst_grounding !== source.to) return matches;
  for (const row of data.edges) {
    if (row.edge_type !== source.link.edge_type) continue;
    const pmids = row.ev_pmids?.length ? row.ev_pmids : row.pmids;
    const indices = new Set<number>();
    row.public_receipts?.forEach((receipt, index) => {
      if (receipt.pmid === source.pmid && pmids?.[index] === source.pmid) indices.add(index);
    });
    if (indices.size) matches.set(row, indices);
  }
  return matches;
}

export function walkthroughReceiptLabel(receipt: PublicReceipt) {
  if (receipt.permission_status === "citation_only") return "Citation only";
  if (receipt.permission_reason.startsWith("The quoted text is the article's title")) return "Indexed article title";
  if (receipt.license?.startsWith("PubMed abstract excerpt")) return "Permitted abstract excerpt";
  return "Permitted article excerpt";
}
