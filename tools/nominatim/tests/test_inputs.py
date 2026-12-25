import unittest
from unittest.mock import MagicMock, patch

from dify_plugin.entities.tool import ToolRuntime

from tools.nominatim_lookup import NominatimLookupTool
from tools.nominatim_reverse import NominatimReverseTool
from tools.nominatim_search import NominatimSearchTool


class NominatimInputTests(unittest.TestCase):
    def make_tool(self, tool_class):
        return tool_class(
            runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
            session=MagicMock(),
        )

    def test_missing_input_stops_before_request(self):
        coordinates = "Please provide both latitude and longitude"
        cases = [
            (NominatimSearchTool, {}, "Please input a search query"),
            (NominatimSearchTool, {"query": ""}, "Please input a search query"),
            (NominatimLookupTool, {}, "Please provide OSM IDs"),
            (NominatimLookupTool, {"osm_ids": ""}, "Please provide OSM IDs"),
            (NominatimReverseTool, {"lat": 0}, coordinates),
            (NominatimReverseTool, {"lon": 0}, coordinates),
        ]
        for tool_class, params, prompt in cases:
            with self.subTest(tool=tool_class.__name__, params=params):
                tool = self.make_tool(tool_class)
                with patch.object(tool_class, "_make_request") as request:
                    messages = list(tool.invoke(params))
                    request.assert_not_called()
                self.assertEqual([m.message.text for m in messages], [prompt])

    def test_zero_coordinates_are_valid(self):
        tool = self.make_tool(NominatimReverseTool)
        with patch.object(NominatimReverseTool, "_make_request") as request:
            request.return_value = tool.create_text_message("ok")
            messages = list(tool.invoke({"lat": 0, "lon": 0}))
            request.assert_called_once_with(
                "reverse", {"lat": 0, "lon": 0, "format": "json", "addressdetails": 1}
            )
        self.assertEqual([m.message.text for m in messages], ["ok"])
