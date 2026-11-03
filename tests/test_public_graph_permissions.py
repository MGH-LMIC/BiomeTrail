"""Field-level publication rules preserve topology and deny unlicensed quotes."""
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def module():
    path = ROOT / "scripts/public_graph_permissions.py"
    assert path.is_file(), "The real-graph publication filter is missing"
    spec = importlib.util.spec_from_file_location("public_graph_permissions_test", path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def fixture(tmp_path, license_url="https://creativecommons.org/licenses/by/4.0/", *,
            actual_pmid="123", noncommercial=True, nested_license=False):
    jats = tmp_path / "jats"
    dumps = tmp_path / "dumps"
    jats.mkdir(exist_ok=True)
    dumps.mkdir(exist_ok=True)
    license_xml = f'<license><license_ref>{license_url}</license_ref></license>'
    article = f'''<article><front><article-meta>
      <article-id pub-id-type="pmid">{actual_pmid}</article-id>
      <article-id pub-id-type="pmcid">PMC123</article-id>
      <title-group><article-title>Test source</article-title></title-group>
      <contrib-group><contrib contrib-type="author"><name><given-names>Ada</given-names>
      <surname>Example</surname></name></contrib></contrib-group>
      <pub-date pub-type="epub"><year>2020</year></pub-date>
      <permissions><copyright-statement>© Example 2020</copyright-statement>
      {'' if nested_license else license_xml}</permissions>
      <abstract><p>A licensed abstract sentence.</p></abstract>
      </article-meta></front><body><sec><p>A <italic>licensed</italic> body sentence.</p>
      <fig><caption><p>A third-party caption. Reproduced with permission from Other (2019).</p></caption></fig>
      <fig><caption><title>Figure 2</title><p>Bacteria made butyrate in culture.</p></caption></fig>
      <table-wrap><caption><p>Licensed elsewhere.</p></caption><permissions><license><license_ref>https://example.org/terms</license_ref></license></permissions></table-wrap>
      <boxed-text><p>A boxed key point.</p></boxed-text></sec>
      <sec><title>Butyrate activates GPR43</title><p>Mice gained weight. Lactobacillus–derived acetate reduced IL‐6 levels in serum.</p></sec></body>
      <sub-article><front><article-meta><permissions>{license_xml}</permissions>
      </article-meta></front><body><p>A nested publication.</p></body></sub-article></article>'''
    (jats / "PMC123.xml").write_text(article)
    crosswalk = tmp_path / "crosswalk.json"
    crosswalk.write_text(json.dumps({"map": {"123": "PMC123"}}))
    (dumps / "hgnc_complete_set.txt").write_text(
        "hgnc_id\tsymbol\tname\tstatus\tuniprot_ids\talias_symbol\talias_name\tprev_symbol\tprev_name\n"
        "HGNC:1\tGENE1\tgene one\tApproved\tP12345\tSAFE1\t\t\t\n")
    (dumps / "gtopdb_targets_and_families.csv").write_text(
        '"Type","Human SwissProt","Target name","Target systematic name","Target abbreviated name","HGNC symbol","HGNC name","synonyms"\n'
        '"gpcr","P12345","curated receptor","","","GENE1","gene one","R&amp;R|SAFE1"\n')
    return module().PermissionIndex(jats, crosswalk, dumps, noncommercial=noncommercial)


def test_missing_quote_permission_keeps_pmid_and_does_not_return_private_text(tmp_path):
    index = fixture(tmp_path, "")
    result = index.receipt("123", "A licensed body sentence.", "licensed")
    assert result["pmid"] == "123"
    assert result["sentence"] is None and result["condition"] is None
    assert result["permission_status"] == "citation_only"
    assert result["source_url"].startswith("https://")


@pytest.mark.parametrize("license_url", [
    "https://creativecommons.org/licenses/by/4.0/",
    "http://creativecommons.org/licenses/by-nc/3.0/",
    "https://creativecommons.org/licenses/by-nc-nd/4.0/",
    "https://creativecommons.org/licenses/by-sa/4.0/",
])
def test_explicit_cc_license_permits_exact_noncommercial_excerpt(tmp_path, license_url):
    index = fixture(tmp_path, license_url)
    result = index.receipt("123", "A licensed body sentence.", "licensed")
    assert result["permission_status"] == "permitted_quote"
    assert result["sentence"] == "A licensed body sentence."
    assert result["condition"] == "licensed"
    assert result["authors"] == ["Ada Example"]
    assert result["copyright"] == "© Example 2020"
    assert result["title"] == "Test source"
    assert result["license_url"].startswith("https://creativecommons.org/")


def test_nc_permission_requires_noncommercial_surface(tmp_path):
    index = fixture(tmp_path, "https://creativecommons.org/licenses/by-nc/4.0/", noncommercial=False)
    assert index.receipt("123", "A licensed body sentence.")["permission_status"] == "citation_only"


@pytest.mark.parametrize("sentence", ["Invented text.", "A third-party caption.", "A nested publication."])
def test_licensed_article_does_not_permit_unverified_or_excluded_text(tmp_path, sentence):
    result = fixture(tmp_path).receipt("123", sentence, sentence)
    assert result["sentence"] is None and result["condition"] is None
    assert result["permission_status"] == "citation_only"


def test_identity_mismatch_and_nested_license_do_not_authorize_parent_article(tmp_path):
    assert fixture(tmp_path, actual_pmid="999").receipt("123", "A licensed body sentence.")["sentence"] is None
    assert fixture(tmp_path, nested_license=True).receipt("123", "A licensed body sentence.")["sentence"] is None


@pytest.mark.parametrize("identifiers", [
    '<article-id pub-id-type="pmcid">PMC999</article-id>',
    '<article-id pub-id-type="pmc">999</article-id>',
    '<article-id pub-id-type="pmcid">PMC123</article-id><article-id pub-id-type="pmc">999</article-id>',
    '<article-id pub-id-type="pmcid">PMC123</article-id><article-id pub-id-type="pmcid">PMC999</article-id>',
    "",
])
def test_article_identity_must_match_the_selected_pmc_source(tmp_path, identifiers):
    index = fixture(tmp_path)
    path = tmp_path / "jats/PMC123.xml"
    path.write_text(path.read_text().replace('<article-id pub-id-type="pmcid">PMC123</article-id>', identifiers))
    result = index.receipt("123", "A licensed body sentence.", "licensed")
    assert result["permission_status"] == "citation_only"
    assert result["sentence"] is None and result["condition"] is None


@pytest.mark.parametrize("identifiers", [
    '<article-id pub-id-type="pmc">123</article-id>',
    '<article-id pub-id-type="pmc">PMC123</article-id>',
    '<article-id pub-id-type="pmcid">123</article-id>',
    '<article-id pub-id-type="pmcid">PMC123</article-id><article-id pub-id-type="pmc">123</article-id>',
])
def test_supported_pmc_identity_forms_keep_licensed_quotes(tmp_path, identifiers):
    index = fixture(tmp_path)
    path = tmp_path / "jats/PMC123.xml"
    path.write_text(path.read_text().replace('<article-id pub-id-type="pmcid">PMC123</article-id>', identifiers))
    result = index.receipt("123", "A licensed body sentence.")
    assert result["permission_status"] == "permitted_quote"
    assert result["source_url"] == "https://pmc.ncbi.nlm.nih.gov/articles/PMC123/"


def test_creator_suffixes_and_collaborative_authorship_are_preserved(tmp_path):
    index = fixture(tmp_path)
    path = tmp_path / "jats/PMC123.xml"
    source = path.read_text().replace("<surname>Example</surname>", "<surname>Example</surname><suffix>Jr.</suffix>")
    source = source.replace("</contrib-group>", '<contrib contrib-type="author"><collab>Research Consortium</collab></contrib></contrib-group>')
    path.write_text(source)
    result = index.receipt("123", "A licensed body sentence.")
    assert result["permission_status"] == "permitted_quote"
    assert result["authors"] == ["Ada Example Jr.", "Research Consortium"]


def test_long_collective_credit_is_preserved_without_truncation(tmp_path):
    index = fixture(tmp_path)
    path = tmp_path / "jats/PMC123.xml"
    credit = "Research Consortium: " + "; ".join(f"Member {n}" for n in range(250))
    path.write_text(path.read_text().replace("</contrib-group>",
        f'<contrib contrib-type="author"><collab>{credit}</collab></contrib></contrib-group>'))
    result = index.receipt("123", "A licensed body sentence.")
    assert result["permission_status"] == "permitted_quote"
    assert result["authors"] == ["Ada Example", credit]


@pytest.mark.parametrize("uncredited", [
    '<contrib contrib-type="author"/>',
    '<contrib contrib-type="author"><name><surname> </surname></name></contrib>',
    '<contrib contrib-type="author"><collab> </collab></contrib>',
])
def test_partial_author_list_cannot_authorize_quotation(tmp_path, uncredited):
    index = fixture(tmp_path)
    path = tmp_path / "jats/PMC123.xml"
    path.write_text(path.read_text().replace("</contrib-group>", uncredited + "</contrib-group>"))
    result = index.receipt("123", "A licensed body sentence.", "licensed")
    assert result["pmid"] == "123"
    assert result["permission_status"] == "citation_only"
    assert result["sentence"] is None and result["condition"] is None


def test_official_license_domain_required(tmp_path):
    index = fixture(tmp_path, "https://creativecommons.org.attacker.test/licenses/by/4.0/")
    assert index.receipt("123", "A licensed body sentence.")["sentence"] is None


def test_prepared_and_lazy_receipts_agree_and_conditions_are_not_invented(tmp_path):
    index = fixture(tmp_path)
    index.prepare_receipts({"123": {"A licensed body sentence.", "Invented text."}})
    assert index.receipt("123", "A licensed body sentence.", "not in sentence")["condition"] is None
    assert index.receipt("123", "A licensed abstract sentence.")["sentence"] is not None
    assert index.receipt("123", "Invented text.")["sentence"] is None


def test_resource_only_gto_mapping_from_hgnc_without_dropping_node(tmp_path):
    index = fixture(tmp_path)
    label, notice = index.node_label("curated receptor", "UniProtKB:P12345")
    assert label == "gene1"
    assert notice["source"] == "HGNC"
    assert notice["license"] == "CC0"
    # Same string with a different ontology meaning must not be denied.
    assert index.node_label("curated receptor", "MONDO:123")[0] == "curated receptor"
    # Independent exact HGNC synonym remains displayable.
    assert index.node_label("safe1", "UniProtKB:P12345")[0] == "safe1"
    assert index.node_label("r&r", "UniProtKB:P12345")[0] == "gene1"
    assert index.node_label("fidaxomicin", "HMDB:HMDB0252253")[0] == "fidaxomicin"


def abstract_index(tmp_path, *, abstract):
    fixture(tmp_path)  # writes jats/, dumps/ and the crosswalk; PMID 999 has no PMC copy
    witness = tmp_path / "pubmed.jsonl"
    witness.write_text(json.dumps({"pmid": "999", "title": "Abstract-only paper", "authors": ["Bo Author"],
                                   "year": 2019, "journal": "J", "copyright": "© 2019 Publisher", "abstract": abstract}) + "\n")
    return module().PermissionIndex(tmp_path / "jats", tmp_path / "crosswalk.json", tmp_path / "dumps",
                                    abstract_witness=witness)


def test_abstract_only_sentence_is_quoted_only_when_verbatim_in_the_pubmed_abstract(tmp_path):
    index = abstract_index(tmp_path, abstract=["Butyrate activates  GPR43 in mice.", "Second sentence of a longer abstract that keeps the excerpt short."])
    result = index.receipt("999", "Butyrate activates GPR43 in mice.", "in mice")
    assert result["permission_status"] == "permitted_quote" and result["sentence"] == "Butyrate activates GPR43 in mice."
    assert result["condition"] == "in mice"
    assert result["license"].startswith("PubMed abstract excerpt") and "not openly licensed" in result["license"]
    assert result["copyright"] == "© 2019 Publisher" and result["authors"] == ["Bo Author"] and result["title"] == "Abstract-only paper"
    # Paraphrased, altered or unverifiable text stays withheld: no source witness, no quote.
    for sentence in ("Butyrate activates GPR41 in mice.", "butyrate activates GPR43 in mice.", "A body-only sentence."):
        withheld = index.receipt("999", sentence, None)
        assert withheld["permission_status"] == "citation_only" and withheld["sentence"] is None
    audit = {r["sentence_sha256"]: r["permission_status"] for s in index.manifest()["sources"] for r in s["receipts"]}
    assert audit[hashlib.sha256(b"Butyrate activates GPR43 in mice.").hexdigest()] == "abstract_excerpt"
    assert index.manifest()["policy"].endswith("v5-recovered-matches")


def test_abstract_excerpts_of_one_paper_stay_under_half_of_the_abstract(tmp_path):
    first, second = "Alpha binds beta in vitro.", "Gamma blocks delta in mice."
    index = abstract_index(tmp_path, abstract=[first, second, "Short tail."])
    assert index.receipt("999", first, None)["permission_status"] == "permitted_quote"
    assert index.receipt("999", second, None)["permission_status"] == "citation_only"   # would exceed half
    assert "short-quotation limit" in index.abstract_withheld_reason("999", second)
    assert "not in the PubMed abstract" in index.abstract_withheld_reason("999", "Never written.")
    (tmp_path / "w").mkdir()
    whole = abstract_index(tmp_path / "w", abstract=["The entire abstract is one sentence."])
    assert whole.receipt("999", "The entire abstract is one sentence.", None)["permission_status"] == "citation_only"


def test_cc_licensed_article_never_takes_the_abstract_label(tmp_path):
    index = abstract_index(tmp_path, abstract=["A licensed abstract sentence."])
    witness = tmp_path / "pubmed.jsonl"
    witness.write_text(json.dumps({"pmid": "123", "title": "t", "authors": [], "year": 2020, "journal": "J",
                                   "copyright": None, "abstract": ["Not in the licensed prose at all."]}) + "\n")
    cc = module().PermissionIndex(tmp_path / "jats", tmp_path / "crosswalk.json", tmp_path / "dumps", abstract_witness=witness)
    result = cc.receipt("123", "Not in the licensed prose at all.", None)
    assert result["permission_status"] == "citation_only"


def test_abstract_excerpts_are_single_bounded_sentences(tmp_path):
    long = "x" * 1001
    index = abstract_index(tmp_path, abstract=[long])
    assert index.receipt("999", long, None)["permission_status"] == "citation_only"


def test_cc_licence_still_wins_over_the_abstract_basis(tmp_path):
    index = abstract_index(tmp_path, abstract=["irrelevant"])
    result = index.receipt("123", "A licensed body sentence.", None)
    assert result["license_url"].startswith("https://creativecommons.org/")


def test_witness_directory_supplies_a_missing_pmc_article(tmp_path):
    fixture(tmp_path)
    witness = tmp_path / "witness"; witness.mkdir()
    (tmp_path / "jats/PMC123.xml").rename(witness / "PMC123.xml")
    without = module().PermissionIndex(tmp_path / "jats", tmp_path / "crosswalk.json", tmp_path / "dumps")
    assert without.receipt("123", "A licensed body sentence.", None)["permission_status"] == "citation_only"
    with_witness = module().PermissionIndex(tmp_path / "jats", tmp_path / "crosswalk.json", tmp_path / "dumps",
                                            witness_dirs=[witness])
    assert with_witness.receipt("123", "A licensed body sentence.", None)["permission_status"] == "permitted_quote"


def test_a_stored_title_is_quoted_as_part_of_the_citation(tmp_path):
    index = abstract_index(tmp_path, abstract=["Some other abstract text."])
    title = index.receipt("999", "ABSTRACT-ONLY paper", None)  # PubMed title "Abstract-only paper"
    assert title["permission_status"] == "permitted_quote" and title["sentence"] == "ABSTRACT-ONLY paper"
    assert title["license"] == "Article title (bibliographic citation)" and title["permission_reason"].startswith("The quoted text is the article's title")
    assert index.receipt("999", "Abstract-only paper, revisited", None)["permission_status"] == "citation_only"


def test_a_cc_articles_title_keeps_its_cc_licence(tmp_path):
    index = fixture(tmp_path)
    result = index.receipt("123", "Test source.", None)  # JATS title "Test source" (no period)
    assert result["permission_status"] == "permitted_quote" and result["license_url"].startswith("https://creativecommons.org/")


@pytest.mark.parametrize("sentence,match", [
    ("Lactobacillus-derived acetate reduced IL-6 levels in serum.", "typographic"),  # en dash / U+2010 hyphen
    ("Bacteria made butyrate in culture.", "caption"),
    ("A boxed key point.", "caption"),
    ("Butyrate activates GPR43.", "heading"),  # extraction appended the period
])
def test_unmatched_quote_is_recovered_only_from_one_element_of_the_article(tmp_path, sentence, match):
    index = fixture(tmp_path)
    result = index.receipt("123", sentence, sentence.split()[0])
    assert result["permission_status"] == "permitted_quote" and result["sentence"] == sentence
    assert result["permission_reason"] == module().RECOVERY_NOTES[match][0]
    receipts = [r for s in index.manifest()["sources"] for r in s["receipts"]]
    assert [r["match"] for r in receipts] == [match]


@pytest.mark.parametrize("sentence", [
    "Lactobacillus-derived acetate reduced IL-6 levels",          # truncated: no sentence end
    "derived acetate reduced IL-6 levels in serum.",              # starts mid-sentence
    "Butyrate activates.",                                        # part of a heading
    "Butyrate activates GPR43. Mice gained weight.",              # glued across elements
    "A third-party caption.",                                     # caption with a rights statement
    "Licensed elsewhere.",                                        # table with its own permissions
    "A nested publication.",                                      # sub-article
])
def test_truncated_glued_or_third_party_text_stays_withheld(tmp_path, sentence):
    result = fixture(tmp_path).receipt("123", sentence, sentence)
    assert result["permission_status"] == "citation_only" and result["sentence"] is None


@pytest.mark.parametrize("quote,unit,expected", [
    ("Treatment with E.", "Treatment with E. coli Nissle reduced colitis severity in mice.", False),
    ("coli Nissle reduced colitis severity in mice.", "Treatment with E. coli Nissle reduced colitis severity in mice.", False),
    ("Butyrate levels rose 2.", "Butyrate levels rose 2.5 fold after inulin feeding.", False),
    ("5 fold after inulin feeding.", "Butyrate levels rose 2.5 fold after inulin feeding.", False),
    ("showed that propionate does not activate GPR41.", "Smith et al. showed that propionate does not activate GPR41.", False),
    ("thyroxine 4'-o-.", "It included thyroxine 4'-o-.beta.-d-glucuronide (AUC=0.92).", False),
    ("Mice gained weight.", "Mice gained weight. Butyrate reduced IL-6.", True),
    ("Butyrate reduced IL-6.", "Mice gained weight. Butyrate reduced IL-6.", True),
    ("", "Ends with a period.", False),
])
def test_bounded_rejects_sentences_split_at_initials_decimals_and_abbreviations(quote, unit, expected):
    m = module()
    assert m._bounded(m._typographic_key(quote), m._typographic_key(unit)) is expected


@pytest.mark.parametrize("sentence", ["", "   ", None])
def test_blank_sentences_are_never_recovered(tmp_path, sentence):
    assert fixture(tmp_path).receipt("123", sentence)["permission_status"] == "citation_only"


def test_a_credit_line_outside_the_caption_withholds_the_caption(tmp_path):
    index = fixture(tmp_path)
    path = tmp_path / "jats/PMC123.xml"
    path.write_text(path.read_text().replace("<p>Bacteria made butyrate in culture.</p></caption>",
                                             "<p>Bacteria made butyrate in culture.</p></caption><attrib>Courtesy of Elsevier.</attrib>"))
    assert index.receipt("123", "Bacteria made butyrate in culture.")["permission_status"] == "citation_only"


@pytest.mark.parametrize("sentence", ["Lactobacillus-derived acetate reduced IL-6 levels in serum..", "Butyrate activates GPR43.."])
def test_a_doubled_closing_period_is_not_recovered(tmp_path, sentence):
    assert fixture(tmp_path).receipt("123", sentence)["permission_status"] == "citation_only"
