"""A session for requests that can safely be sent more than once."""

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


def retrying_session() -> requests.Session:
    """
    Return a session that sends a request again when the connection fails or GitHub
    answers 502, 503 or 504: up to three more times, waiting three seconds in all.

    Never use it to create or change something. A connection can break after GitHub
    has acted on the request, and urllib3 repeats any method on a TLS error, whatever
    `allowed_methods` says.
    """
    retry = Retry(
        total=3,
        backoff_factor=0.5,
        allowed_methods=None,
        status_forcelist=(502, 503, 504),
        # The last answer goes to the caller, which explains it.
        raise_on_status=False,
        # A rate limit can ask for minutes: report it instead of holding the tool.
        respect_retry_after_header=False,
    )
    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session
