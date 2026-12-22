from tools import search
from tools._models import VerticalSearchRequest


class VerticalSearchTool(search.SearchTool):
    request_model = VerticalSearchRequest
