"""Shared HTTP transport with bounded retries for transient API failures."""

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)


class RetryableResponseError(Exception):
    """An HTTP response that may succeed if retried."""


@retry(
    retry=retry_if_exception_type(
        (httpx.TimeoutException, httpx.NetworkError, RetryableResponseError)
    ),
    wait=wait_exponential(multiplier=0.25, min=0.25, max=2),
    stop=stop_after_attempt(3),
    reraise=True,
)
def request_json(
    client: httpx.Client,
    method: str,
    url: str,
    **kwargs: object,
) -> dict[str, object]:
    """Issue an HTTP request, retrying timeouts, rate limits, and server errors."""
    response = client.request(method, url, **kwargs)
    if response.status_code == 429 or response.status_code >= 500:
        raise RetryableResponseError(
            f"Retryable HTTP response {response.status_code} from {url}"
        )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"Expected a JSON object from {url}")
    return payload
