"""Offline field-level permissions for the actual BiomeTrail graph projection.

Relationships are the project's literature-derived research output. This helper
controls vocabulary mappings and quoted text, without replacing that graph.
It has no database, credential, network or production-mutation capability.
"""
from __future__ import annotations

import csv
import hashlib
import html
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit


PUBLIC_RECEIPT_KEYS = (
    "pmid", "permission_status", "permission_reason", "license", "license_url",
    "source_url", "title", "authors", "year", "copyright", "change_note",
)
_CC_CODES = {"by", "by-nc", "by-nd", "by-sa", "by-nc-nd", "by-nc-sa"}
_CC_VERSIONS = {"1.0", "2.0", "2.5", "3.0", "4.0"}
_EXCLUDED_PROSE = {"sub-article", "fig", "table-wrap", "supplementary-material", "ref-list", "boxed-text"}
MAX_QUOTE_CHARS = 4000
# as a single short quotation when it is verified verbatim in the article's PubMed abstract. This is
# a quotation/fair-use basis, not a licence; copyright stays with the publisher and is shown.
MAX_ABSTRACT_EXCERPT_CHARS = 1000
# Short quotation per paper, not only per receipt: excerpts of one abstract together stay under half of it.
MAX_ABSTRACT_SHARE = 0.5
NLM_TERMS_URL = "https://www.nlm.nih.gov/databases/download/terms_and_conditions.html"
# A stored "sentence" that is the article's own title is shown as part of its bibliographic citation.
CAPPED_REASON = ("This sentence is in the PubMed abstract, but excerpts already shown from this abstract reach "
                 "the short-quotation limit (half of the abstract). The citation and its link are kept.")
NO_MATCH_REASON = "This stored quotation could not be matched to the licensed article's main prose."
TITLE_REASON = "The quoted text is the article's title, shown as part of its bibliographic citation."
ABSTRACT_EXCERPT = {
    "license": "PubMed abstract excerpt (short quotation; not openly licensed)",
    "license_url": NLM_TERMS_URL,
    "permission_reason": ("Short excerpt verified verbatim in the PubMed abstract and quoted with attribution "
                          "for noncommercial research. The abstract is not covered by an open licence."),
    "change_note": "Short quotation reproduced without paraphrase; whitespace may be normalized. Copyright remains with the publisher.",
}


def public_notice():
    """Source terms for the public metadata; individual excerpts keep their licenses."""
    return (
        "BiomeTrail implementation by Junseong Lee. Literature-derived research assertions are "
        "displayed for academic, noncommercial exploration; source material retains its original terms. "
        "Courtesy of the U.S. National Library of Medicine. These literature records do not "
        "reflect the most current or accurate data available from NLM "
        "(https://www.nlm.nih.gov/databases/download/terms_and_conditions.html). "
        "Vocabulary source terms: NCBI Taxonomy—public domain; ChEBI, UniProt, Gene Ontology, MONDO "
        "and ExplorEnz—CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/); HGNC, Disease "
        "Ontology, Reactome and WikiPathways—CC0 (https://creativecommons.org/publicdomain/zero/1.0/). "
        "HGNC attribution: https://hgnc.genenames.org/about/license/. HMDB—CC BY-NC 4.0 "
        "(https://hmdb.ca/about; https://creativecommons.org/licenses/by-nc/4.0/): noncommercial "
        "use with attribution; commercial reuse requires separate permission. This service uses "
        "the Human Phenotype Ontology, version 2026-06-06, with HPO Consortium acknowledgement "
        "(https://human-phenotype-ontology.github.io/license.html); no HPO structure is redistributed. "
        "Each displayed excerpt carries its source, creators and license. Where quote permission "
        "or source matching is unavailable, the citation remains available through its PMID link. "
        "These source terms do not license the data under the repository code's MIT license."
    )


def _text(node):
    return re.sub(r"\s+", " ", "".join(node.itertext())).strip() if node is not None else ""


def _norm_name(value):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", value))).strip().lower()


def _quote_key(value):
    # XML serialization may put spaces on either side of inline markup. Keep
    # every non-whitespace character, including punctuation and citation marks.
    return re.sub(r"\s+", "", value)


def _title_key(value):
    """Titles compared without whitespace, case or a closing period (PubMed adds one, JATS does not)."""
    return _quote_key(value).rstrip(".").casefold()


def _prose(node):
    if node is None or node.tag.rsplit("}", 1)[-1] in _EXCLUDED_PROSE:
        return
    if node.tag.rsplit("}", 1)[-1] == "p":
        # Do not inherit text from a caption or a nested publication inside p.
        def parts(element):
            if element.tag.rsplit("}", 1)[-1] in _EXCLUDED_PROSE:
                return
            if element.text:
                yield element.text
            for child in element:
                yield from parts(child)
                if child.tail:
                    yield child.tail
        yield _quote_key("".join(parts(node)))
        return
    for child in node:
        yield from _prose(child)


# Typographic variants the corpus text and the JATS source spell differently: dash and minus forms
# (U+2010 hyphen, en dash, minus), curly quotes, invisible characters and NFKC compatibility forms
# (thin/figure spaces). Measured 2026-10-12: 2,360 of 9,557 unmatched receipts differ only here.
_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−﹣－"), "-")
_INVISIBLE = dict.fromkeys(map(ord, "­​‌‍⁠﻿"), None)
_QUOTES = {**{ord(c): "'" for c in "‘’‚‛′´"},
           **{ord(c): '"' for c in "“”„‟″"}}
_SENTENCE_END = ".!?"
_CLOSERS = ")]}\"'"
# A caption or box that carries its own rights statement may reproduce third-party material.
_THIRD_PARTY = re.compile(r"reproduc|reprint|adapted (?:with permission )?from|modified from|with permission|courtesy of|"
                          r"copyright|©|\bsource:", re.I)
# A period that does not end a sentence: genus initial ("E. coli"), common abbreviations, decimals.
# Keys are whitespace-free, so a single capital after a lowercase letter ("withE.") marks an initial.
_NON_TERMINAL = re.compile(r"(?:[a-z,;(][A-Z]|etal|Fig|Figs|Ref|Refs|Eq|No|sp|spp|subsp|var|cf|vs|ca|approx|e\.g|i\.e)\.$")
RECOVERY_NOTES = {
    "typographic": ("Explicit source license and main-prose quotation match verified for this noncommercial research "
                    "display after typographic normalization.",
                    "Source excerpt reproduced without paraphrase; dashes, quotation marks, spacing and Unicode "
                    "compatibility forms (such as superscript digits) may differ typographically from the source. The source license continues to govern this excerpt."),
    "caption": ("Explicit source license and quotation match verified in the article's figure or table caption or "
                "boxed text for this noncommercial research display.",
                "Caption or boxed-text excerpt reproduced without paraphrase; typography and whitespace may be "
                "normalized. The source license continues to govern this excerpt."),
    "heading": ("Explicit source license verified; the quoted text is a complete heading of the article.",
                "Heading reproduced as published; a closing period may have been added during text extraction. "
                "The source license continues to govern this excerpt."),
}


def _typographic_key(value):
    import unicodedata
    return _quote_key(unicodedata.normalize("NFKC", value).translate(_INVISIBLE).translate(_DASHES).translate(_QUOTES))


def _bounded(quote, unit):
    """True when ``quote`` occurs in ``unit`` as whole sentences (whitespace-free keys).

    A substring match alone admits truncated sentences: the blind audit of 2026-10-12 judged 21 of
    122 such recoveries unsafe (clauses or list items cut off). The match must start at the unit
    start or after a sentence end (citation numbers and closing brackets may intervene) and end on
    a sentence terminator or at the unit end.
"""
    if not quote:
        return False
    start = unit.find(quote)
    while start >= 0:
        end = start + len(quote)
        tail = quote.rstrip(_CLOSERS)
        before = unit[:start].rstrip(_CLOSERS + "0123456789,-")
        # The source must not continue the sentence (lowercase or digit after the period), and the
        # period on either side must not be an initial, abbreviation or decimal point.
        follows = unit[end:end + 1]
        ends = end == len(unit) or (tail and tail[-1] in _SENTENCE_END and not (follows.islower() or follows.isdigit())
                                    and not _NON_TERMINAL.search(tail))
        starts = start == 0 or (before and before[-1] in _SENTENCE_END and not _NON_TERMINAL.search(before)
                                and not (quote[0].isdigit() and unit[:start].rstrip()[-2:-1].isdigit()))
        if ends and starts:
            return True
        start = unit.find(quote, start + 1)
    return False


def _local(node):
    return node.tag.rsplit("}", 1)[-1] if isinstance(node.tag, str) else ""


_CONTAINERS = {"fig", "fig-group", "table-wrap", "boxed-text", "chem-struct-wrap", "graphic", "media"}


def _walk(node):
    """Elements of this publication. A nested sub-article carries its own rights, reference lists
    and supplements are not the article's text, and a caption container is yielded but not entered
    so its titles are judged with the container's rights."""
    for child in node:
        if _local(child) in {"sub-article", "response", "ref-list", "supplementary-material"}:
            continue
        yield child
        if _local(child) not in _CONTAINERS:
            yield from _walk(child)


def _recovery_units(article, metadata):
    """Single-element texts outside main prose: (captions/boxed text, complete headings)."""
    regions, headings = [], []
    for node in _walk(article):
        kind = _local(node)
        if kind in _CONTAINERS:
            if any(_local(child) == "permissions" for child in node.iter()):
                continue
            # The whole container is screened, including <attrib> credit lines outside the caption.
            if _THIRD_PARTY.search("".join(node.itertext())):
                continue
            parts = [child for child in node.iter() if _local(child) in {"caption", "table-wrap-foot"}] if kind != "boxed-text" else [node]
            for part in parts:
                for element in part.iter():
                    if _local(element) == "p":
                        regions.append(_typographic_key("".join(element.itertext())))
                    elif _local(element) == "title":
                        headings.append(_typographic_key("".join(element.itertext())))
        elif kind == "title":
            headings.append(_typographic_key("".join(node.itertext())))
    title = metadata.find("./title-group/article-title")
    if title is not None:
        headings.append(_typographic_key("".join(title.itertext())))
    return regions, [heading.rstrip(".") for heading in headings if heading.rstrip(".")]


def _recover(sentence, prose, regions, headings):
    """Name the single-element match that verifies an otherwise unmatched quote, or None."""
    key = _typographic_key(sentence) if isinstance(sentence, str) else ""
    # A stored doubled period would be displayed as written; the blind audit judged it an added symbol.
    if not key.strip(".") or key.endswith(".."):
        return None
    if any(_bounded(key, unit) for unit in prose):
        return "typographic"
    if any(_bounded(key, unit) for unit in regions):
        return "caption"
    stripped = key.rstrip(".")
    if stripped and len(key) - len(stripped) <= 1 and stripped in headings:
        return "heading"
    return None


def _license(permissions, noncommercial):
    if permissions is None:
        return None, None, "No explicit article-level redistribution license is available."
    candidates = []
    for license_node in permissions.findall("license"):
        primary = []
        for key, value in license_node.attrib.items():
            if key.rsplit("}", 1)[-1] == "href":
                primary.append(value)
        for node in license_node.iter():
            if node.tag.rsplit("}", 1)[-1] == "license_ref" and node.text:
                primary.append(node.text.strip())
        if not primary:
            # Old JATS identifies the prose license only in a license-p URL.
            # A trailing data-only CC0 notice must not license the article text.
            for value in re.findall(r'https?://[^\s<>"()]+', ET.tostring(license_node, encoding="unicode")):
                if "/licenses/" in value:
                    primary.append(value)
        candidates.extend(primary)
    licenses = set()
    for value in candidates:
        parsed = urlsplit(value.strip())
        if parsed.hostname not in {"creativecommons.org", "www.creativecommons.org"}:
            continue
        pieces = parsed.path.strip("/.").split("/")
        if len(pieces) == 3 and pieces[0] == "licenses" and pieces[1] in _CC_CODES and pieces[2] in _CC_VERSIONS:
            code, version = pieces[1:]
            licenses.add(("CC " + code.upper() + " " + version,
                          f"https://creativecommons.org/licenses/{code}/{version}/", code))
        elif pieces == ["publicdomain", "zero", "1.0"]:
            licenses.add(("CC0 1.0", "https://creativecommons.org/publicdomain/zero/1.0/", "cc0"))
    if len(licenses) != 1:
        return None, None, "Article license is absent, unsupported or ambiguous; inspect the source."
    label, url, code = licenses.pop()
    if "nc" in code.split("-") and not noncommercial:
        return label, url, "The source permits noncommercial reuse only."
    return label, url, None


def article_metadata(article, pmid, pmcid):
    """Check source identity and retain every supplied creator credit, without reading prose."""
    metadata = article.find("./front/article-meta") if article is not None else None
    identifiers = metadata.findall("article-id") if metadata is not None else []
    pubmed_ids = [_text(node) for node in identifiers if node.get("pub-id-type") == "pmid"]
    if not pubmed_ids or any(value != pmid for value in pubmed_ids):
        return {}, "The cached source identity does not match this PMID."
    archive_ids = []
    for node in identifiers:
        if node.get("pub-id-type") in {"pmc", "pmcid"}:
            match = re.fullmatch(r"(?:PMC)?([1-9][0-9]*)", _text(node).upper())
            archive_ids.append("PMC" + match[1] if match else None)
    if not archive_ids or any(value != pmcid for value in archive_ids):
        return {}, "The cached source identity does not match its selected PMCID."
    authors, credited = [], True
    for contributor in metadata.findall("./contrib-group/contrib[@contrib-type='author']"):
        name = contributor.find("name")
        core = " ".join(filter(None, (_text(name.find("given-names")), _text(name.find("surname"))))) if name is not None else ""
        author = " ".join(filter(None, (core, _text(name.find("suffix"))))) if core else _text(contributor.find("collab"))
        if author:
            authors.append(author)
        else:
            credited = False
    year = metadata.findtext("./pub-date[@pub-type='epub']/year") or metadata.findtext("./pub-date/year")
    result = {"title": _text(metadata.find("./title-group/article-title")) or None,
              "authors": authors, "year": int(year) if year and year.isdigit() else None,
              "copyright": _text(metadata.find("./permissions/copyright-statement")) or None,
              "source_url": f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"}
    reason = None if result["title"] and authors and credited else "Complete article title and creator attribution could not be verified."
    return result, reason


class PermissionIndex:
    def __init__(self, jats_dir: Path, crosswalk_path: Path, dumps_dir: Path, *, noncommercial: bool = True,
                 witness_dirs=(), abstract_witness: Path | None = None):
        self.jats_dir = Path(jats_dir)
        # Articles fetched only to verify permission; kept apart from the research corpus directory.
        self.witness_dirs = [Path(path) for path in witness_dirs]
        self._abstracts = {}
        if abstract_witness is not None:
            with Path(abstract_witness).open() as stream:
                for line in stream:
                    record = json.loads(line)
                    if record.get("abstract"):
                        self._abstracts[str(record["pmid"])] = record
        self._excerpts = {}
        self._titles = {}
        self._excerpt_chars = {}
        self._capped = {}
        self._recovered = {}
        self.dumps_dir = Path(dumps_dir)
        self.noncommercial = noncommercial
        raw = json.loads(Path(crosswalk_path).read_text())
        self.pmid_to_pmcid = dict(raw.get("map", raw))
        extra = Path(crosswalk_path).parent / "manifests/pmid_pmcid_idconv_cache.json"
        if extra.is_file():
            for pmid, pmcid in json.loads(extra.read_text()).items():
                if isinstance(pmcid, str) and pmcid.startswith("PMC"):
                    self.pmid_to_pmcid.setdefault(pmid, pmcid)
        self._metadata = {}
        self._decisions = {}
        self._source_records = {}
        self._label_changes = {}
        self._hgnc_pairs = set()
        self._hgnc_by_acc = {}
        self._gto_pairs = set()
        self._load_vocabulary_sources()

    def _load_vocabulary_sources(self):
        hgnc_path = self.dumps_dir / "hgnc_complete_set.txt"
        with hgnc_path.open(newline="") as handle:
            for row in csv.DictReader(handle, delimiter="\t"):
                for acc in row.get("uniprot_ids", "").split("|"):
                    if not acc:
                        continue
                    if row.get("status") == "Approved":
                        self._hgnc_by_acc.setdefault(acc, []).append(row)
                    for key in ("symbol", "name", "alias_symbol", "alias_name", "prev_symbol", "prev_name"):
                        for name in row.get(key, "").split("|"):
                            if name.strip():
                                self._hgnc_pairs.add((_norm_name(name), acc))
        gto_path = self.dumps_dir / "gtopdb_targets_and_families.csv"
        lines = gto_path.read_text().splitlines()
        start = next(i for i, line in enumerate(lines) if line.lstrip('"').startswith("Type"))
        for row in csv.DictReader(lines[start:]):
            acc = row.get("Human SwissProt", "").strip()
            if not acc:
                continue
            for key in ("Target name", "Target systematic name", "Target abbreviated name", "HGNC symbol", "HGNC name", "synonyms"):
                for name in row.get(key, "").split("|"):
                    if len(_norm_name(name)) >= 3:
                        self._gto_pairs.add((_norm_name(name), acc))
        self._vocabulary_hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (hgnc_path, gto_path)}

    def node_label(self, name: str, grounding: str):
        """Return public label and source notice; never publish this audit map."""
        if not grounding.startswith(("UniProt:", "UniProtKB:")):
            return name, {"source": grounding.split(":", 1)[0] if grounding else "literature",
                          "status": "retained_research_label"}
        acc = grounding.split(":", 1)[1]
        pair = (_norm_name(name), acc)
        if pair not in self._gto_pairs or pair in self._hgnc_pairs:
            return name, {"source": "HGNC" if pair in self._hgnc_pairs else "UniProt",
                          "status": "retained_research_label"}
        choices = self._hgnc_by_acc.get(acc, [])
        symbols = {r["symbol"] for r in choices}
        if len(symbols) != 1:
            return None, {"source": "unresolved", "status": "restricted_mapping_withheld"}
        row = choices[0]
        replacement = row["symbol"].lower()
        notice = {"source": "HGNC", "license": "CC0", "source_url": "https://hgnc.genenames.org/about/license/",
                  "hgnc_id": row["hgnc_id"], "status": "independently_resourced_label"}
        self._label_changes[(name, grounding)] = {"original_name": name, "grounding": grounding,
                                               "public_name": replacement, **notice}
        return replacement, notice

    def prepare_receipts(self, receipts_by_pmid: dict[str, set[str]]):
        """Check each cited source once; store no article bodies in the projection."""
        for pmid, sentences in receipts_by_pmid.items():
            self._audit_paper(str(pmid), {s for s in sentences if isinstance(s, str)})

    def _audit_paper(self, pmid, sentences):
        base = {"pmid": pmid, "permission_status": "citation_only",
                "permission_reason": "Quoted text is withheld because source reuse permission is unverified.",
                "license": None, "license_url": None, "source_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                "title": None, "authors": [], "year": None, "copyright": None, "change_note": None}
        pmcid = self.pmid_to_pmcid.get(pmid)
        path = None
        if isinstance(pmcid, str) and re.fullmatch(r"PMC[0-9]+", pmcid):
            path = next((d / f"{pmcid}.xml" for d in [self.jats_dir, *self.witness_dirs] if (d / f"{pmcid}.xml").is_file()),
                        self.jats_dir / f"{pmcid}.xml")
        paragraphs, units = [], None
        source_hash = None
        reason = base["permission_reason"]
        if path is not None and path.is_file():
            content = path.read_bytes()
            source_hash = hashlib.sha256(content).hexdigest()
            try:
                root = ET.fromstring(content)
                article = root if root.tag == "article" else root.find("article")
                metadata = article.find("./front/article-meta") if article is not None else None
                attributes, reason = article_metadata(article, pmid, pmcid)
                base.update(attributes)
                if reason is None:
                    label, url, reason = _license(metadata.find("permissions"), self.noncommercial)
                    base.update({"license": label, "license_url": url})
                    if reason is None:
                        paragraphs = list(_prose(article.find("body")))
                        for abstract in metadata.findall("abstract"):
                            paragraphs.extend(_prose(abstract))
                        regions, headings = _recovery_units(article, metadata)
                        units = ([_typographic_key(p) for p in paragraphs], regions, headings)
            except (ET.ParseError, ValueError, AttributeError):
                reason = "The cached article metadata could not be verified."
        self._metadata[pmid] = base
        decisions = self._decisions.setdefault(pmid, {})
        for sentence in sentences:
            key = hashlib.sha256(sentence.encode()).hexdigest()
            quote = _quote_key(sentence)
            if reason is None and quote and len(sentence) <= MAX_QUOTE_CHARS and any(quote in p for p in paragraphs):
                decisions[key] = None
            elif reason is not None:
                decisions[key] = reason
            elif len(sentence) > MAX_QUOTE_CHARS:
                decisions[key] = "The stored excerpt exceeds the public quotation size bound."
            else:
                decisions[key] = NO_MATCH_REASON
        titles = {_title_key(t) for t in (base.get("title"), (self._abstracts.get(pmid) or {}).get("title")) if t}
        if titles:
            for sentence in sentences:
                key = hashlib.sha256(sentence.encode()).hexdigest()
                if decisions.get(key) is not None and _title_key(sentence) in titles and len(sentence) <= MAX_ABSTRACT_EXCERPT_CHARS:
                    self._titles.setdefault(pmid, set()).add(key)
        if units is not None:
            # Only the no-match bucket is re-examined; titles keep their bibliographic basis.
            recovered = self._recovered.setdefault(pmid, {})
            for sentence in sentences:
                key = hashlib.sha256(sentence.encode()).hexdigest()
                if decisions.get(key) == NO_MATCH_REASON and key not in self._titles.get(pmid, ()):
                    how = _recover(sentence, *units)
                    if how is not None:
                        decisions[key] = None
                        recovered[key] = how
        abstract = self._abstracts.get(pmid)
        # A CC-licensed article keeps its licence path; the abstract basis is only for unlicensed sources.
        if abstract is not None and base["license"] is None:
            text = _quote_key(" ".join(abstract["abstract"]))
            excerpts = self._excerpts.setdefault(pmid, set())
            # Sorted: the cap admits excerpts in order, and set order varies between processes.
            for sentence in sorted(sentences):
                key = hashlib.sha256(sentence.encode()).hexdigest()
                size = len(_quote_key(sentence))
                if (key not in excerpts and decisions.get(key) is not None and 0 < len(sentence) <= MAX_ABSTRACT_EXCERPT_CHARS
                        and _quote_key(sentence) in text):
                    if self._excerpt_chars.get(pmid, 0) + size <= MAX_ABSTRACT_SHARE * len(text):
                        excerpts.add(key)
                        self._excerpt_chars[pmid] = self._excerpt_chars.get(pmid, 0) + size
                    else:
                        self._capped.setdefault(pmid, set()).add(key)
        self._source_records[pmid] = {"pmid": pmid, "pmcid": pmcid, "source_sha256": source_hash,
                                     "license": base["license"], "license_url": base["license_url"],
                                     "source_reason": reason}

    def abstract_withheld_reason(self, pmid: str, sentence: str):
        """Why an abstract-witnessed source still withholds this sentence, or None without a witness."""
        if str(pmid) not in self._abstracts:
            return None
        key = hashlib.sha256(sentence.encode()).hexdigest()
        if key in self._capped.get(str(pmid), ()):
            return CAPPED_REASON
        return ("This sentence is not in the PubMed abstract and no openly licensed full text covers it, "
                "so it is not reproduced. The citation and its link are kept.")

    def receipt(self, pmid: str, sentence: str, condition=None):
        pmid = str(pmid)
        sentence = sentence if isinstance(sentence, str) else ""
        key = hashlib.sha256(sentence.encode()).hexdigest()
        if key not in self._decisions.get(pmid, {}):
            self._audit_paper(pmid, {sentence})
        result = dict(self._metadata[pmid])
        reason = self._decisions[pmid][key]
        result.update({"sentence": None, "condition": None})
        if reason is not None and key in self._titles.get(pmid, ()):
            record = self._abstracts.get(pmid) or {}
            licensed = result.get("license") is not None
            result.update({"permission_status": "permitted_quote", "sentence": sentence,
                           "condition": condition if isinstance(condition, str) and condition in sentence else None,
                           "permission_reason": TITLE_REASON,
                           "title": result.get("title") or record.get("title") or None,
                           "authors": result.get("authors") or record.get("authors") or [],
                           "year": result.get("year") or record.get("year"),
                           "change_note": "Article title as published; whitespace may be normalized."})
            if not licensed:
                result.update({"license": "Article title (bibliographic citation)", "license_url": None,
                               "copyright": None})
        elif reason is not None and key in self._excerpts.get(pmid, ()):
            record = self._abstracts[pmid]
            result.update({**ABSTRACT_EXCERPT, "permission_status": "permitted_quote", "sentence": sentence,
                           "condition": condition if isinstance(condition, str) and condition in sentence else None,
                           "title": result.get("title") or record.get("title") or None,
                           "authors": result.get("authors") or record.get("authors") or [],
                           "year": result.get("year") or record.get("year"),
                           "copyright": record.get("copyright") or (
                               f"© the publisher of {record['journal']}" if record.get("journal") else "© the original publisher")})
        elif reason is None:
            how = self._recovered.get(pmid, {}).get(key)
            why, note = RECOVERY_NOTES[how] if how else (
                "Explicit source license and main-prose quotation match verified for this noncommercial research display.",
                "Source excerpt reproduced without paraphrase; XML markup removed and whitespace may be normalized. The source license continues to govern this excerpt.")
            result.update({"permission_status": "permitted_quote", "sentence": sentence,
                           "condition": condition if isinstance(condition, str) and condition in sentence else None,
                           "permission_reason": why, "change_note": note})
        else:
            result["permission_reason"] = reason
        return result

    def manifest(self):
        sources = []
        for pmid, record in sorted(self._source_records.items()):
            sources.append({**record, "receipts": [
                {"sentence_sha256": sha,
                 "permission_status": "permitted_quote" if reason is None else
                 "article_title" if sha in self._titles.get(pmid, ()) else
                 "abstract_excerpt" if sha in self._excerpts.get(pmid, ()) else "citation_only",
                 "reason": reason, "match": self._recovered.get(pmid, {}).get(sha)}
                for sha, reason in sorted(self._decisions[pmid].items())]})
        policy = "actual-graph-noncommercial-field-permissions-" + ("v5-recovered-matches" if self._abstracts else "v1")
        return {"policy": policy, "noncommercial": self.noncommercial,
                "vocabulary_source_sha256": self._vocabulary_hashes,
                "label_changes": list(self._label_changes.values()), "sources": sources,
                "max_quote_chars": MAX_QUOTE_CHARS,
                "note": "Private audit manifest. Original research relationships are retained; unknown quote rights withhold text, not topology."}
