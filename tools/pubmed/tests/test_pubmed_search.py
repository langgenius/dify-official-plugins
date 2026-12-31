import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from tools.pubmed_search import PubMedAPIWrapper


class PubMedSearchTests(unittest.TestCase):
    @patch("tools.pubmed_search.urllib.request.urlopen")
    def test_search_term_round_trips_as_one_parameter(self, request):
        request.return_value.read.return_value = (
            b'{"esearchresult":{"webenv":"history","idlist":[]}}'
        )
        api = PubMedAPIWrapper(top_k_results=7)
        for term in (
            "sleep",
            '"sleep quality"[Title] AND exercise',
            "C++ & 100% #睡眠",
        ):
            with self.subTest(term=term):
                self.assertEqual(api.load(term), [])
                url = urlsplit(request.call_args.args[0])
                self.assertEqual(url.fragment, "")
                self.assertEqual(
                    parse_qs(url.query),
                    {
                        "db": ["pubmed"],
                        "term": [term],
                        "retmode": ["json"],
                        "retmax": ["7"],
                        "usehistory": ["y"],
                    },
                )


class PubMedAbstractTests(unittest.TestCase):
    def retrieve(self, abstract):
        xml = (
            "<PubmedArticleSet><PubmedArticle><MedlineCitation><Article>"
            "<ArticleTitle>Example</ArticleTitle>"
            f"{abstract}"
            "</Article></MedlineCitation></PubmedArticle></PubmedArticleSet>"
        )
        with patch("tools.pubmed_search.urllib.request.urlopen") as request:
            request.return_value.read.return_value = xml.encode()
            return PubMedAPIWrapper().retrieve_article("123", "history")["summary"]

    def test_structured_abstract_preserves_labels_and_inline_text(self):
        summary = self.retrieve(
            "<Abstract>"
            '<AbstractText Label="METHODS" NlmCategory="METHODS">Compare A &amp; B.</AbstractText>'
            '<AbstractText Label="RESULTS">The <i>second</i> score rose.</AbstractText>'
            "</Abstract>"
        )
        self.assertEqual(
            summary, "METHODS: Compare A & B.\nRESULTS: The second score rose."
        )

    def test_unlabeled_sections_keep_document_order(self):
        summary = self.retrieve(
            "<Abstract><AbstractText>First.</AbstractText><AbstractText>Second.</AbstractText></Abstract>"
        )
        self.assertEqual(summary, "First.\nSecond.")

    def test_plain_abstract(self):
        self.assertEqual(
            self.retrieve("<Abstract><AbstractText>Plain.</AbstractText></Abstract>"),
            "Plain.",
        )

    def test_missing_abstract(self):
        self.assertEqual(self.retrieve(""), "")
