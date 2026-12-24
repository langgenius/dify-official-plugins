import unittest
from unittest.mock import patch

from tools.pubmed_search import PubMedAPIWrapper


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
