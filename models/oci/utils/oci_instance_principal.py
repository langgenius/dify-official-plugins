import re

import oci
from dify_plugin.errors.model import CredentialsValidateFailedError


def instance_principal_credentials(credentials: dict) -> dict:
    """Use the provider region for requests and the instance region for identity."""
    region = (credentials.get("default_region") or "").strip().lower()
    # OCI accepts full domains too. This field is only for region identifiers and short codes.
    if region and not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", region):
        raise CredentialsValidateFailedError(
            "Default Region must be an OCI region ID, e.g. ap-osaka-1"
        )

    return {
        "config": {"region": region} if region else {},
        "signer": oci.auth.signers.InstancePrincipalsSecurityTokenSigner(),
    }
