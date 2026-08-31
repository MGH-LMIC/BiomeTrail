from __future__ import annotations

import argparse
import contextlib
import http.client
import os
import re
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

if __package__ is None or __package__ == "":
    sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.artifact_utils import ensure_parent, read_jsonl, write_jsonl, write_manifest
from src.hyperparams_config import HP
from src.schema_utils import SchemaValidationError, load_schema, validate_record
from src.types import PaperRecord, from_dict, to_dict

PMC_ARTICLE_URL = "https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid}/"  # reCAPTCHA-gated — NOT used
# E-utilities efetch is the sanctioned bulk full-text path (CAPTCHA-free, API-key rate-limited).
# Returns JATS XML; only OA-subset articles carry a <body> (non-OA -> metadata only -> skipped).
PMC_EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"


# JATS elements whose text is NON-prose. itertext() flattens these INTO the body stream, which was
# the dominant full-text noise source for the entity-dense lanes: ~39% of new-lane edges
# came from table/figure-legend/glossary sentences — "Con = control; Model = ...", "il12b b2m dkk2
# ...", "HK hexokinase HO-1 ..."). We strip them at the STRUCTURED source — deterministic, because
# JATS tags them explicitly — rather than guessing post-flatten. These are BLOCK non-prose: tables,
# figure/legend blocks, def-list glossaries, formulas, reference lists, acknowledgements, appendices,
# supplementary blocks. Each is removed with its TAIL (continuing prose) reattached.
#
# P1 (audit 2026-06-24): inline <xref> is DELIBERATELY NOT in this set. It used to be — deleted with
# tail-preservation — but that destroyed the citation NUMBER and left empty-bracket "[,]" / "[]"
# residue (~43% of files), which (a) dirtied every cited evidence sentence and (b) killed the
# citation-attribution gate's marker signal (a sentence carrying [12] re-states another paper's
# finding ⇒ SECONDARY/not-evidence-traceable). <xref> is now UNWRAPPED (text kept in place) by
# _strip_jats_nonprose's dedicated branch, and the rid→PMID bibliography is recovered separately via
# extract_jats_citation_map (the prerequisite for EVIDENCE-traceability, not just text-traceability).
_JATS_NONPROSE_TAGS = frozenset({
    # block
    "table-wrap", "table", "table-wrap-foot", "fig", "fig-group", "def-list",
    "array", "disp-formula", "inline-formula", "tex-math", "math",
    "supplementary-material", "graphic", "media", "chem-struct-wrap",
    "ref-list", "ack", "app-group",
})


def _strip_jats_nonprose(elem, separate_adjacent_xrefs: bool = False) -> None:
    """Recursively normalise a JATS element in place (local-name match, so namespaced tags like
    {mathml}math are caught). Two behaviours:

    - BLOCK non-prose (``_JATS_NONPROSE_TAGS``): the subtree is removed and its TAIL (continuing
      prose) reattached, so the surrounding sentence is not truncated.
    - INLINE ``<xref>`` (P1): UNWRAPPED, not deleted — its visible label (the citation number that
      renders as ``[12]``, or a ``Table 1`` cross-ref) is spliced back in place along with its tail.
      Deleting it destroyed the citation number and left ``[,]`` / ``[]`` residue; keeping the label
      preserves both the clean verbatim sentence and the marker the attribution gate reads.

    ``separate_adjacent_xrefs`` (T4, prose-faithful path): when two numeric citation labels abut with
    no bracket/separator between them (``<xref>13</xref><xref>14</xref>``), unwrapping fuses them into
    one number (``1314``). Guarded by this flag, a ``", "`` seam is inserted whenever a numeric label
    would land directly after a digit — a GENERAL rule (any two abutting citation numbers), not a
    per-number deny-list. Default-off preserves the legacy unwrap byte-for-byte.
"""
    for child in list(elem):
        tag = child.tag
        local = tag.rsplit("}", 1)[-1] if isinstance(tag, str) else None
        if local == "xref":
            # Unwrap: keep the marker's visible text (incl. nested e.g. <sup>) + its tail.
            merged = "".join(child.itertext()) + (child.tail or "")
            idx = list(elem).index(child)
            elem.remove(child)
            if merged:
                if idx > 0:
                    sib = list(elem)[idx - 1]
                    prev = sib.tail or ""
                    if separate_adjacent_xrefs and _would_fuse_citation_digits(prev, merged):
                        merged = ", " + merged
                    sib.tail = prev + merged
                else:
                    prev = elem.text or ""
                    if separate_adjacent_xrefs and _would_fuse_citation_digits(prev, merged):
                        merged = ", " + merged
                    elem.text = prev + merged
        elif local in _JATS_NONPROSE_TAGS:
            tail = child.tail
            idx = list(elem).index(child)
            elem.remove(child)
            if tail:  # reattach continuing prose so the cited sentence stays intact
                if idx > 0:
                    sib = list(elem)[idx - 1]
                    sib.tail = (sib.tail or "") + tail
                else:
                    elem.text = (elem.text or "") + tail
        else:
            _strip_jats_nonprose(child, separate_adjacent_xrefs)


def _would_fuse_citation_digits(prev: str, nxt: str) -> bool:
    """True iff appending ``nxt`` directly after ``prev`` would merge two numbers (prev ends in a
    digit AND nxt starts with a digit). Used only to keep two abutting numeric citation labels from
    fusing (``13`` + ``14`` -> ``1314``)."""
    return bool(prev) and bool(nxt) and prev[-1].isdigit() and nxt[0].isdigit()


# JATS BLOCK-level elements: a boundary between two of these is a real whitespace/sentence break.
# Everything NOT in this set (italic/bold/sub/sup/sc/monospace/named-content/styled-content/xref-
# remnant/ext-link/...) is INLINE — its text is part of the surrounding token and must be joined
# with NO separator, or a formula like CO<sub>2</sub> shatters into "CO 2". Non-prose blocks are
# already removed by _strip_jats_nonprose; including their tags here is harmless.
_JATS_BLOCK_TAGS = frozenset({
    "body", "sec", "p", "title", "label", "caption",
    "list", "list-item", "def-list", "def-item", "term", "def",
    "disp-quote", "boxed-text", "statement", "speech", "verse-group", "verse-line",
    "abstract", "trans-abstract", "sec-meta",
})


def _render_block_aware(elem, out: list[str] | None = None) -> list[str]:
    """Serialize a (non-prose-stripped) JATS element to text, INLINE-faithfully: inline siblings are
    concatenated with no injected space (so ``CO<sub>2</sub>`` -> ``CO2``), while a BLOCK boundary
    (``_JATS_BLOCK_TAGS``) inserts a surrounding space. A section ``<title>`` is terminated with
    ``. `` so it does not grammatically glue onto the first sentence of its section. Whitespace is
    collapsed by the caller; the point here is only WHERE breaks are (and are not) inserted."""
    if out is None:
        out = []
    local = _local(elem.tag)
    is_block = local in _JATS_BLOCK_TAGS
    is_title = local == "title"
    start = len(out)
    if is_block:
        out.append(" ")  # leading block separator
    if elem.text:
        out.append(elem.text)
    for child in list(elem):
        _render_block_aware(child, out)
        if child.tail:
            out.append(child.tail)  # tail is INLINE prose belonging to `elem`
    if is_title:
        content = "".join(out[start:]).strip()
        out.append(". " if content else " ")  # terminate the heading as a sentence
    elif is_block:
        out.append(" ")  # trailing block separator
    return out


def _strip_replacement_char(text: str) -> str:
    """Drop U+FFFD (the lossy-decode replacement char). Unifies the decode policy at the extraction
    funnel: whether the upstream read used errors="ignore" (drops) or "replace" (inserts U+FFFD),
    the emitted prose is free of the replacement marker."""
    return text.replace("�", "")


def _resolve_prose_faithful(flag: bool | None) -> bool:
    """None -> read env EVIDENCE_GRAPH_JATS_PROSE_FAITHFUL (default OFF = legacy flatten, reproducible)."""
    if flag is not None:
        return bool(flag)
    return os.getenv("EVIDENCE_GRAPH_JATS_PROSE_FAITHFUL", "").strip().lower() in {
        "1", "true", "on", "yes", "prose", "prose_faithful",
    }


def extract_jats_body_text(xml_text: str, prose_faithful: bool | None = None) -> str:
    """Extract the prose of a PMC efetch JATS document: the <body> text (the real full text), with
    tables / figure legends / abbreviation glossaries / formulas removed at the structured source.
    Returns '' on a non-OA doc (no body) or malformed XML — the caller treats '' as 'no full text'
    and keeps the paper abstract-only.

    ``prose_faithful`` (T4, default OFF): the legacy path flattens with ``" ".join(itertext())``,
    which injects a space at every inline-markup boundary and never terminates a section title. When
    enabled (arg True, or env ``EVIDENCE_GRAPH_JATS_PROSE_FAITHFUL``), a boundary-aware serializer joins
    inline siblings with no space, terminates ``<title>`` with ``. ``, keeps abutting citation
    numbers from fusing, and strips U+FFFD. Default reproduces the legacy output byte-for-byte."""
    faithful = _resolve_prose_faithful(prose_faithful)
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return ""
    # BODY ONLY — no abstract fallback. A doc with no <body> is non-OA; we return '' so the caller
    # keeps the paper abstract-only (its abstract is already in the harvest record) rather than
    # double-counting the abstract as "full text".
    # #13 SUB-ARTICLE EXCLUSION. `root.iter("body")` yields EVERY <body> in the
    # document, including the ones nested inside <sub-article> and <response> — peer-review
    # reports, author replies, editor decisions. Those are ABOUT the paper, not the paper's own
    # findings, and merging them into the main text attributes a reviewer's sentence to the
    # article's PMID. Exclude any <body> that is a descendant of a sub-article/response.
    # ElementTree has no parent pointers, so the excluded set is collected by descending from
    # each sub-article/response node.
    excluded = set()
    for sub in root.iter():
        if _local(sub.tag) in ("sub-article", "response"):
            for b in sub.iter("body"):
                excluded.add(id(b))
    chunks = []
    for body in list(root.iter("body")):
        if id(body) in excluded:
            continue
        _strip_jats_nonprose(body, separate_adjacent_xrefs=faithful)  # non-prose out BEFORE flatten
        if faithful:
            chunks.append("".join(_render_block_aware(body)))
        else:
            chunks.append(" ".join(body.itertext()))
    joined = _collapse_whitespace(" ".join(chunks)).strip()
    return _strip_replacement_char(joined) if faithful else joined


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def extract_jats_citation_map(xml_text: str) -> dict[str, dict[str, str]]:
    """Parse the JATS bibliography (``<ref-list>/<ref id=...>``) into ``{ref-id -> {pmid, doi}}``.

    P1 (audit 2026-06-24): an inline ``<xref rid="B12">`` retained in the body (see
    ``_strip_jats_nonprose``) can be resolved through this map to the ORIGINATING paper's PMID — the
    prerequisite for EVIDENCE-traceability, distinct from the mere TEXT-traceability of stamping a
    cited sentence with the CITING paper's PMID. The bibliography is still stripped from the body
    prose; this is a separate structured read of it. Returns ``{}`` when no ``<ref>`` carries a
    resolvable ``<pub-id>``. (Wiring the rid→PMID resolution into edge provenance is P2.)
"""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}
    out: dict[str, dict[str, str]] = {}
    for ref in root.iter():
        if _local(ref.tag) != "ref":
            continue
        rid = ref.get("id")
        if not rid:
            continue
        ids: dict[str, str] = {}
        for node in ref.iter():
            if _local(node.tag) != "pub-id":
                continue
            kind = (node.get("pub-id-type") or "").lower()
            val = (node.text or "").strip()
            if kind in {"pmid", "doi"} and val:
                ids.setdefault(kind, val)
        if ids:
            out[rid] = ids
    return out


def parse_jats_references(xml_text: str) -> dict[str, dict]:
    """Parse the JATS ``<ref-list>`` keyed on the VISIBLE citation label (``[30]`` -> ``"30"``), not
    the internal ``rid`` — the label is all a downstream sentence keeps once the body xref is unwrapped
    to bare ``30`` (``_strip_jats_nonprose`` discards the ``rid`` attribute). This is the resolver the
    ``[30]``-is-meaningless problem needs: ``label -> {pmid, doi, citation, rid}``.

    ``label`` = the ``<label>`` text when present, else the trailing digits of ``rid`` (JATS often
    omits ``<label>`` and writes ``id="B30"`` for reference 30). ``citation`` = the rendered text of
    the ``<element-citation>``/``<mixed-citation>`` (a human-readable fallback when no PMID resolves).
    Pure additive read of the stored XML; changes no body output. Returns ``{}`` on parse error / no
    resolvable ref. Full wiring (build a ``--refmap-cache`` from ``artifacts/full_text/html/*.html``)
    is the deferred follow-up; this parser + the loader seam are the structural preparation.
"""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}
    out: dict[str, dict] = {}
    for ref in root.iter():
        if _local(ref.tag) != "ref":
            continue
        rid = ref.get("id") or ""
        label = ""
        ids: dict[str, str] = {}
        citation_parts: list[str] = []
        for node in ref.iter():
            local = _local(node.tag)
            if local == "label" and (node.text or "").strip():
                label = (node.text or "").strip()
            elif local == "pub-id":
                kind = (node.get("pub-id-type") or "").lower()
                val = (node.text or "").strip()
                if kind in {"pmid", "doi"} and val:
                    ids.setdefault(kind, val)
            elif local in {"element-citation", "mixed-citation"}:
                text = " ".join(t.strip() for t in node.itertext() if t and t.strip())
                if text:
                    citation_parts.append(text)
        if not label and rid:
            m = re.search(r"(\d+)\s*$", rid)  # "B30" -> "30"
            if m:
                label = m.group(1)
        if not label:
            continue
        rec: dict = {"rid": rid}
        rec.update(ids)
        if citation_parts:
            rec["citation"] = citation_parts[0]
        # first-seen wins if two refs share a label (rare / malformed); keep the resolvable one
        if label not in out or ("pmid" in rec and "pmid" not in out[label]):
            out[label] = rec
    return out


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag in {"p", "div", "section", "article", "li", "h1", "h2", "h3", "h4", "h5", "h6", "br"}:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        self._chunks.append(data)

    def text(self) -> str:
        return "".join(self._chunks)


def _collapse_whitespace(text: str) -> str:
    return " ".join(text.split())


def extract_article_text_from_html(html: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(html)
    raw_text = unescape(parser.text())
    compact_text = _collapse_whitespace(raw_text)
    lowered = compact_text.lower()
    start = lowered.find("abstract")
    end = lowered.rfind("references")
    if start == -1:
        start = 0
    if end == -1 or end <= start:
        end = len(compact_text)
    return compact_text[start:end].strip()


_USER_AGENT = "evidence_graph-spine/1.0 (academic microbiome knowledge-graph; E-utilities-compliant)"


@contextlib.contextmanager
def _hard_read_deadline(seconds: float):
    """Wall-clock watchdog for a blocking socket read. ``urllib.request.urlopen(timeout=)`` guards a
    live-but-slow peer, but does NOT bound a socket that died while the process was SUSPENDED by system
    sleep: on macOS the monotonic clock the socket-timeout deadline is measured against pauses during
    sleep, and the half-open socket delivers no data / no FIN, so ``response.read()`` blocks
    indefinitely on wake (the 2026-07-17 overnight full-text-fetch hang — the socket-level 45s timeout
    never fired). SIGALRM interrupts the blocking read at the OS level and RAISES ``TimeoutError``,
    which ``_download_text``'s retry loop already catches, so a dead socket is BOUNDED instead of
    hanging forever. No-op when ``seconds<=0``, off the main thread, or SIGALRM is unavailable (non-Unix)
    — nothing regresses in those cases."""
    if seconds <= 0 or not hasattr(signal, "SIGALRM") \
            or threading.current_thread() is not threading.main_thread():
        yield
        return

    def _fire(_signum, _frame):
        raise TimeoutError(
            f"hard read-deadline exceeded ({seconds:g}s); the socket-level timeout did not fire")

    prev = signal.signal(signal.SIGALRM, _fire)
    signal.setitimer(signal.ITIMER_REAL, float(seconds))
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, prev)


def _download_text(url: str, timeout: int = HP.Fetch.PMC_DOWNLOAD_TIMEOUT_SECONDS,
                   max_retries: int = HP.Fetch.PMC_DOWNLOAD_MAX_RETRIES,
                   rate_delay: float = 0.0, api_key: str | None = None) -> str:
    """Fetch ``url`` with backoff. Retries transient HTTP (429/5xx) AND transient CONNECTION drops
    (RemoteDisconnected / ConnectionError / TimeoutError — the class that aborted the harvest and is
    NOT wrapped in URLError by urllib). ``rate_delay`` throttles before each attempt (politeness at
    100k scale); a User-Agent is always sent. ``api_key`` is appended for E-utilities endpoints."""
    attempt = 0
    target = f"{url}{'&' if '?' in url else '?'}api_key={api_key}" if (api_key and "eutils" in url) else url
    while True:
        try:
            if rate_delay:
                time.sleep(rate_delay)
            req = urllib.request.Request(target, headers={"User-Agent": _USER_AGENT})
            # HARD wall-clock watchdog around connect+read: the socket-level ``timeout`` does not bound a
            # dead / suspended-across-sleep socket (see ``_hard_read_deadline``), so back it with a
            # deadline that interrupts a hung read and RAISES -> the retry loop below recovers.
            with _hard_read_deadline(timeout):
                with urllib.request.urlopen(req, timeout=timeout) as response:
                    return response.read().decode("utf-8", errors="ignore")
        except urllib.error.HTTPError as exc:
            retryable = exc.code in {429, 500, 502, 503, 504}
            if not retryable or attempt >= max_retries:
                raise
            time.sleep(min(60.0, float(2**attempt)))
            attempt += 1
        except (urllib.error.URLError, http.client.RemoteDisconnected,
                ConnectionError, TimeoutError):
            if attempt >= max_retries:
                raise
            time.sleep(min(60.0, float(2**attempt)))
            attempt += 1


def download_pmc_fulltext(
    *,
    papers: list[PaperRecord],
    html_dir: str | Path,
    text_dir: str | Path,
    overwrite: bool,
    rate_delay: float = 0.0,
    keep_html: bool = True,
    api_key: str | None = None,
) -> tuple[list[PaperRecord], dict[str, int]]:
    html_dir = Path(html_dir)
    text_dir = Path(text_dir)
    html_dir.mkdir(parents=True, exist_ok=True)
    text_dir.mkdir(parents=True, exist_ok=True)

    updated: list[PaperRecord] = []
    metrics = {
        "total_papers": len(papers),
        "with_pmcid": 0,
        "downloaded": 0,
        "reused_existing": 0,
        "missing_pmcid": 0,
        "failed": 0,
    }

    for paper in papers:
        record = from_dict(PaperRecord, to_dict(paper))
        pmcid = (record.pmcid or "").strip()
        if not pmcid:
            metrics["missing_pmcid"] += 1
            updated.append(record)
            continue

        metrics["with_pmcid"] += 1
        # `.xml`, NOT `.html`. This path holds whatever `_download_text` returned,
        # and since the efetch pivot that is **JATS XML** — the module docstring at the
        # top of this file says so outright. The `.html` name is a fossil of the pre-pivot scraper,
        # whose output was reCAPTCHA-stubbed and is long dead.
        #
        # Why it mattered enough to change: the 2026-07-17 v23 run wrote 10,953 full texts and kept
        # none of their XML, so `artifacts/full_text/jats_xml` stops dead at 2026-07-07 while
        # `text_tablefree` runs to 07-17. Re-fetching with `--html-dir` pointed at that cache would
        # have dropped `PMC*.html` into a directory of `PMC*.xml`, and every consumer globbing
        # `*.xml` would have silently missed the recovered papers — a fresh instance of the exact
        # "declared-not-wired" shape this project keeps paying for. The extension now follows the
        # content. No test asserts the old suffix (they pass `html_dir` as a bare path only).
        html_path = html_dir / f"{pmcid}.xml"
        text_path = text_dir / f"{pmcid}.txt"

        if not overwrite and text_path.exists():
            record.full_text_path = str(text_path.resolve())
            metrics["reused_existing"] += 1
            updated.append(record)
            continue

        try:
            numeric = pmcid.upper().replace("PMC", "").strip()
            url = f"{PMC_EFETCH_URL}?db=pmc&id={numeric}&retmode=xml"
            xml_text = _download_text(url, rate_delay=rate_delay, api_key=api_key)
            if keep_html:
                ensure_parent(html_path)
                html_path.write_text(xml_text, encoding="utf-8")

            text = extract_jats_body_text(xml_text)
            if not text:
                raise ValueError(f"No OA full-text body for {pmcid}")
            ensure_parent(text_path)
            text_path.write_text(text, encoding="utf-8")
            record.full_text_path = str(text_path.resolve())
            metrics["downloaded"] += 1
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError,
                TimeoutError, ValueError, OSError) as exc:
            # No-stop skip: an individual paper's failure (after _download_text's retries) must NOT
            # abort the ~104.5k run. Log which pmcid + why, mark failed, continue.
            metrics["failed"] += 1
            sys.stderr.write(f"WARNING: PMC full-text {pmcid} failed ({type(exc).__name__}); skipped.\n")
        updated.append(record)

    return updated, metrics


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download PMC full text for harvested papers with PMCID and attach full_text_path.",
    )
    parser.add_argument("--papers", default="artifacts/papers.jsonl")
    parser.add_argument("--output", default="artifacts/papers_with_fulltext.jsonl")
    parser.add_argument("--html-dir", default="artifacts/full_text/html")
    parser.add_argument("--text-dir", default="artifacts/full_text/text")
    parser.add_argument("--manifest-dir", default="artifacts/manifests")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--validate-schema", action="store_true")
    parser.add_argument("--rate-delay", type=float, default=0.34,
                        help="seconds to sleep before each request (politeness at scale; "
                             "~0.34 without an API key, ~0.1 with one).")
    parser.add_argument("--no-keep-html", action="store_true",
                        help="do not persist raw HTML — keep only extracted text (saves ~20GB at "
                             "104k scale).")
    parser.add_argument("--api-key-env", default="NCBI_API_KEY",
                        help="env var with an NCBI API key (raises the polite rate ceiling).")
    parser.add_argument("--limit", type=int, default=0,
                        help="process only the first N papers that HAVE a PMCID (0=all; smoke test).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    papers = [from_dict(PaperRecord, row) for row in read_jsonl(args.papers)]
    if args.limit:
        papers = [p for p in papers if (p.pmcid or "").strip()][: args.limit]
    api_key = os.getenv(args.api_key_env)
    updated, metrics = download_pmc_fulltext(
        papers=papers,
        html_dir=args.html_dir,
        text_dir=args.text_dir,
        overwrite=args.overwrite,
        rate_delay=args.rate_delay,
        keep_html=not args.no_keep_html,
        api_key=api_key,
    )

    if args.validate_schema:
        schema = load_schema("papers.schema.json")
        for idx, rec in enumerate(updated):
            try:
                validate_record(to_dict(rec), schema)
            except SchemaValidationError as exc:
                raise SchemaValidationError(f"papers[{idx}] invalid: {exc}") from exc

    count = write_jsonl(args.output, updated)
    manifest_metrics = dict(metrics)
    manifest_metrics["papers_written"] = count
    outputs = {
        "papers": str(Path(args.output).resolve()),
        "html_dir": str(Path(args.html_dir).resolve()),
        "text_dir": str(Path(args.text_dir).resolve()),
    }
    params = {
        "papers": str(Path(args.papers).resolve()),
        "overwrite": args.overwrite,
    }
    write_manifest(
        manifest_dir=args.manifest_dir,
        stage="download_pmc_fulltext",
        params=params,
        metrics=manifest_metrics,
        outputs=outputs,
        command=" ".join(sys.argv),
    )
    print(
        {
            "output": args.output,
            "metrics": manifest_metrics,
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
