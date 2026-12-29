"""Bounded JSON transport shared by the external adapters."""

import json
import re
import time

import httpx

from ..config import Budget, EngineError, Settings

MAX_RESPONSE_BYTES = 2_000_000


class JsonHTTP:
    def __init__(self, client: httpx.Client, settings: Settings, budget: Budget):
        self.client = client
        self.settings = settings
        self.budget = budget
        self.last_request: dict[str, float] = {}

    def request(
        self,
        service: str,
        method: str,
        url: str,
        *,
        interval: float = 0,
        tokens: int = 0,
        **kwargs,
    ) -> dict:
        for attempt in range(self.settings.retries + 1):
            self.budget.reserve(tokens)
            since = time.monotonic() - self.last_request.get(service, float("-inf"))
            if since < interval:
                time.sleep(interval - since)
            self.last_request[service] = time.monotonic()
            delay = min(2**attempt, 8)
            try:
                with self.client.stream(method, url, **kwargs) as response:
                    status = response.status_code
                    if 200 <= status < 300:
                        return self._json(service, response)
                    if status not in {408, 429, 500, 502, 503, 504}:
                        raise EngineError(f"{service} rejected the request (HTTP {status}).")
                    failure = f"HTTP {status}"
                    retry_after = response.headers.get("Retry-After", "")
                    if retry_after:
                        if not re.fullmatch(r"[0-9]{1,2}", retry_after):
                            raise EngineError(f"{service} asked to retry later (HTTP {status}).")
                        delay = max(delay, int(retry_after))
                        if delay > 15:
                            raise EngineError(f"{service} asked to retry later (HTTP {status}).")
            except httpx.RequestError as exc:
                failure = type(exc).__name__
            if attempt < self.settings.retries:
                time.sleep(delay)
        raise EngineError(f"{service} unavailable after bounded attempts ({failure}).")

    @staticmethod
    def _json(service: str, response: httpx.Response) -> dict:
        raw = bytearray()
        for chunk in response.iter_bytes(chunk_size=65536):
            raw.extend(chunk)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise EngineError(f"{service} response exceeds the size limit.")
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            raise EngineError(f"{service} returned invalid JSON.") from None
        if not isinstance(data, dict):
            raise EngineError(f"{service} returned an unexpected JSON envelope.")
        return data
