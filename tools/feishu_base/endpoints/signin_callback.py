from collections.abc import Mapping

from werkzeug import Request, Response

from dify_plugin import Endpoint
from tools.feishu_api_utils import handle_signin_callback


class SignInCallbackEndpoint(Endpoint):
    """Redirect URI for "Each user signs in": stores the authorization code for the tool to redeem."""

    def _invoke(self, r: Request, values: Mapping, settings: Mapping) -> Response:
        return handle_signin_callback(self.session.storage, r)
