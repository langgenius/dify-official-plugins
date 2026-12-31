from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

from tools._client import BattleTrainingError, get_ladder


class BattleTrainingProvider(ToolProvider):
    def _validate_credentials(self, credentials: dict) -> None:
        # The battle.training ladder API is public; no key is required.
        # Validation only checks that the arena is reachable.
        try:
            get_ladder(limit=1)
        except BattleTrainingError as exc:
            raise ToolProviderCredentialValidationError(str(exc)) from exc
