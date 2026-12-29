# AnySearch plugin privacy notice

The plugin sends requests over HTTPS to `api.anysearch.com`.
If you configure an API key, the plugin sends it as a Bearer credential to AnySearch on each request.
Saving a key requests the domain directory to validate access.
Without a key the plugin omits the authorization header.

| Operation | Data sent to AnySearch |
| --- | --- |
| General search | Query, result limit, content format and any selected region or language |
| Vertical search | The same search fields, the source tag and supplied parameters |
| Discovery | The selected domain names, if any |
| Extraction | The supplied URL, including the path and query string, with the fragment removed |

AnySearch retrieves the page from its infrastructure and may route queries to other sources.
The plugin does not contact the destination site directly.
Only submit data you are authorized to share.
Avoid secrets in queries, source parameters and URLs.

The plugin returns search results, source descriptions, extracted content and request identifiers to Dify.
It applies the extraction length limit locally.
The plugin does not persist credentials, queries, URLs or results.
Dify, AnySearch and external sources may retain data independently.
Consult the workspace operator for Dify logs and the [AnySearch privacy policy](https://www.anysearch.com/legal?type=privacy) for service data handling.
