"""Offline tests: with instance principal authentication, every model type sends requests
to the provider's Default Region instead of the region of the instance. No network access."""

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from models.llm.llm import OCILargeLanguageModel  # noqa: E402
from models.rerank.rerank import OCIRerankModel  # noqa: E402
from models.text_embedding.text_embedding import OCITextEmbeddingModel  # noqa: E402
from utils.oci_instance_principal import instance_principal_config  # noqa: E402

SIGNER = "oci.auth.signers.InstancePrincipalsSecurityTokenSigner"
CREDENTIALS = {
    "authentication_method": "instance_principal_authentication",
    "compartment_ocid": "ocid1.compartment.oc1..example",
    "default_region": "ap-osaka-1",
}


@pytest.mark.parametrize("model_cls", [OCILargeLanguageModel, OCITextEmbeddingModel, OCIRerankModel])
def test_instance_principal_uses_default_region(model_cls):
    with patch(SIGNER) as signer_cls:
        result = model_cls.__new__(model_cls)._get_oci_credentials(dict(CREDENTIALS))
    assert result["config"] == {"region": "ap-osaka-1"}
    assert result["signer"] is signer_cls.return_value


@pytest.mark.parametrize("region", [None, "", "  "])
def test_instance_principal_without_region_keeps_instance_region(region):
    credentials = {"authentication_method": "instance_principal_authentication"}
    if region is not None:
        credentials["default_region"] = region
    assert instance_principal_config(credentials) == {}
