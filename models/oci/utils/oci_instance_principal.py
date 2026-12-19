def instance_principal_config(credentials: dict) -> dict:
    """Build the OCI client config used with an instance principal signer.

    Without a region in the config, the OCI SDK sends requests to the region of the
    instance itself. Models such as Cohere Embed 4 are only served on-demand in some
    regions, so honour the provider's Default Region instead.
    """
    region = (credentials.get("default_region") or "").strip()
    return {"region": region} if region else {}
