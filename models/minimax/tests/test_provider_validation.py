from unittest.mock import patch

from models.llm.llm import MinimaxLargeLanguageModel
from provider.minimax import MinimaxProvider


def test_provider_validation_pings_a_listed_model() -> None:
    provider = object.__new__(MinimaxProvider)
    llm = object.__new__(MinimaxLargeLanguageModel)

    with (
        patch.object(MinimaxProvider, "get_model_instance", return_value=llm),
        patch("models.llm.llm.Anthropic") as client,
    ):
        provider.validate_provider_credentials({"minimax_api_key": "test-key"})

    request = client.return_value.messages.create.call_args.kwargs
    assert request["model"] == "MiniMax-M3.1-Flash"
