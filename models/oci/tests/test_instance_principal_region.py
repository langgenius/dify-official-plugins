"""Exercise OCI endpoint selection without contacting the instance metadata service."""

import sys
from pathlib import Path
from urllib.parse import urlsplit

import oci
import pytest
from dify_plugin.errors.model import CredentialsValidateFailedError

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from models.llm.llm import OCILargeLanguageModel
from models.rerank.rerank import OCIRerankModel
from models.text_embedding.text_embedding import OCITextEmbeddingModel


class TokyoInstance(oci.auth.signers.InstancePrincipalsSecurityTokenSigner):
    def __init__(self):
        self.region = "ap-tokyo-1"


@pytest.fixture(autouse=True)
def tokyo_instance(monkeypatch):
    monkeypatch.setattr(oci.auth.signers, "InstancePrincipalsSecurityTokenSigner", TokyoInstance)


@pytest.mark.parametrize(
    "model_cls", [OCILargeLanguageModel, OCITextEmbeddingModel, OCIRerankModel]
)
@pytest.mark.parametrize(
    "region, expected",
    [
        (" ap-osaka-1 ", "ap-osaka-1"),
        (None, "ap-tokyo-1"),
        ("", "ap-tokyo-1"),
        ("  ", "ap-tokyo-1"),
    ],
)
def test_instance_principal_region(model_cls, region, expected):
    credentials = {"authentication_method": "instance_principal_authentication"}
    if region is not None:
        credentials["default_region"] = region

    model = model_cls(model_schemas=[])
    client = oci.generative_ai_inference.GenerativeAiInferenceClient(
        **model._get_oci_credentials(credentials)
    )

    assert client.base_client.signer.region == "ap-tokyo-1"
    assert urlsplit(client.base_client.get_endpoint()).hostname == (
        f"inference.generativeai.{expected}.oci.oraclecloud.com"
    )


def test_instance_principal_requires_a_region_identifier():
    model = OCILargeLanguageModel(model_schemas=[])
    with pytest.raises(CredentialsValidateFailedError, match="Default Region"):
        model._get_oci_credentials(
            {
                "authentication_method": "instance_principal_authentication",
                "default_region": "Osaka, Japan",
            }
        )
