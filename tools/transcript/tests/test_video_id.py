import unittest
from unittest.mock import patch

from tools.transcript import YouTubeTranscriptTool


class VideoIdTests(unittest.TestCase):
    def setUp(self):
        self.tool = YouTubeTranscriptTool.from_credentials({})

    def test_privacy_enhanced_embeds(self):
        for url in (
            "https://www.youtube-nocookie.com/embed/AbC123_xY-z?start=12",
            "youtube-nocookie.com/embed/AbC123_xY-z",
            "//www.youtube-nocookie.com/embed/AbC123_xY-z#section",
        ):
            with self.subTest(url=url):
                self.assertEqual(self.tool._extract_video_id(url), "AbC123_xY-z")

    def test_existing_inputs(self):
        for value in (
            "AbC123_xY-z",
            "https://www.youtube.com/watch?v=AbC123_xY-z",
            "youtu.be/AbC123_xY-z?t=2",
            "https://youtube.com/embed/AbC123_xY-z",
            "https://youtube.com/shorts/AbC123_xY-z",
            "https://youtube.com/live/AbC123_xY-z",
        ):
            with self.subTest(value=value):
                self.assertEqual(self.tool._extract_video_id(value), "AbC123_xY-z")

    @patch("tools.transcript.YouTubeTranscriptApi")
    def test_fetch_receives_only_the_video_id(self, api):
        api.return_value.fetch.return_value = [{"text": "Example"}]
        url = "https://www.youtube-nocookie.com/embed/AbC123_xY-z?start=12"
        messages = list(self.tool.invoke({"video_id": url}))
        api.return_value.fetch.assert_called_once_with(
            "AbC123_xY-z", preserve_formatting=False
        )
        self.assertEqual([m.message.text for m in messages], ["Example"])

    def test_unrelated_hosts_and_incomplete_embeds_are_not_extracted(self):
        for url in (
            "https://youtube-nocookie.com.example.org/embed/AbC123_xY-z",
            "https://www.youtube-nocookie.com/embed/",
        ):
            with self.subTest(url=url):
                self.assertEqual(self.tool._extract_video_id(url), url)
