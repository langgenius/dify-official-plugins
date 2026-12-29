import json
from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools._client import AnySearchClient
from tools._models import DiscoverRequest
from tools._output import messages


class DiscoverTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        request = DiscoverRequest.model_validate(tool_parameters)
        client = AnySearchClient(self.runtime.credentials)
        capabilities = []
        if request.domains:
            request_id, directory = client.get_sub_domains(request.domains)
            domains = []
            for domain in directory.domains:
                domains.append(
                    {
                        "domain": domain.domain,
                        "description": domain.description,
                        "sub_domain_count": len(domain.sub_domains),
                    }
                )
                for source in domain.sub_domains:
                    capabilities.append(
                        {
                            "domain": domain.domain,
                            "tag": source.sub_domain,
                            "description": source.description,
                            "parameters": [
                                {"name": name, **param.model_dump(exclude_none=True)}
                                for name, param in source.params.items()
                            ],
                        }
                    )
        else:
            request_id, directory = client.get_domains()
            domains = [domain.model_dump() for domain in directory.domains]

        payload = {
            "request_id": request_id,
            "domains": domains,
            "capabilities": capabilities,
            "metadata": directory.model_dump(exclude={"domains"}, exclude_none=True),
        }
        yield from messages(self, payload, json.dumps(capabilities or domains, ensure_ascii=False))
