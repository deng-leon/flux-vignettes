"""Small async client for the BFL API: submit, poll, download."""

import asyncio
import os
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

MODELS = ("flux-3-image", "flux-3-image-klein")
IN_PROGRESS = {"Pending", "Reasoning", "Generating"}
RETRYABLE = {429, 500, 502, 503, 504}


class FluxError(Exception):
    pass


class Moderated(FluxError):
    pass


@dataclass
class Generation:
    image: bytes
    seconds: float
    credits: float | None
    expanded_prompt: str | None


def _is_bfl(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and (parts.hostname or "").endswith(".bfl.ai")


class FluxClient:
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.eu.bfl.ai",
        *,
        concurrency: int = 4,
        poll_interval: float = 1.0,
        timeout: float = 180.0,
        max_retries: int = 4,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._headers = {"x-key": api_key}
        self._base_url = base_url.rstrip("/")
        self._slots = asyncio.Semaphore(concurrency)
        self._poll_interval = poll_interval
        self._timeout = timeout
        self._max_retries = max_retries
        self._http = httpx.AsyncClient(timeout=60, transport=transport)

    @classmethod
    def from_env(cls) -> "FluxClient":
        key = os.environ.get("BFL_API_KEY")
        if not key:
            raise FluxError("BFL_API_KEY is not set (see .env.example)")
        return cls(
            key,
            os.environ.get("BFL_BASE_URL", "https://api.eu.bfl.ai"),
            concurrency=int(os.environ.get("BFL_CONCURRENCY", "4")),
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def generate(
        self,
        prompt: str,
        *,
        model: str = "flux-3-image",
        aspect_ratio: str = "1:1",
        images: list[str] | None = None,
    ) -> Generation:
        """Generate an image, or edit one when `images` (URLs or base64) is given."""
        if model not in MODELS:
            raise FluxError(f"Unknown model: {model}")
        payload: dict = {"prompt": prompt, "aspect_ratio": aspect_ratio}
        if images:
            payload["images"] = images
        if model == "flux-3-image":
            # Web grounding is on by default; keep brand briefs self-contained.
            payload["grounding"] = False

        # The slot is held until the task finishes: BFL limits concurrent generations.
        async with self._slots:
            started = time.monotonic()
            # A submit is only retried on 429: after a 5xx the task may already exist
            # and be billed.
            task = (
                await self._request(
                    "POST",
                    f"{self._base_url}/v1/{model}",
                    retry_on={429},
                    json=payload,
                )
            ).json()
            result = await self._poll(task["polling_url"], started)
            image = await self._download(result["sample"])

        return Generation(
            image=image,
            seconds=round(time.monotonic() - started, 1),
            credits=task.get("cost"),
            expanded_prompt=result.get("prompt"),
        )

    async def _poll(self, url: str, started: float) -> dict:
        if not _is_bfl(url):
            raise FluxError("Refusing to send the API key to a non-BFL polling URL")
        while time.monotonic() - started < self._timeout:
            body = (await self._request("GET", url, retry_on=RETRYABLE)).json()
            status = body["status"]
            if status == "Ready":
                return body["result"]
            if status in ("Request Moderated", "Content Moderated"):
                reasons = (body.get("details") or {}).get("Moderation Reasons", [])
                raise Moderated(f"{status}: {', '.join(reasons) or 'no reason given'}")
            if status not in IN_PROGRESS:
                raise FluxError(f"Generation ended with status '{status}'")
            await asyncio.sleep(self._poll_interval)
        raise FluxError(f"Timed out after {self._timeout:.0f}s")

    async def _download(self, url: str) -> bytes:
        # Signed URLs expire, so fetch immediately. No API key on this request.
        response = await self._http.get(url)
        if response.is_error:
            raise FluxError(f"Download failed with HTTP {response.status_code}")
        return response.content

    async def _request(
        self, method: str, url: str, *, retry_on: set[int], **kwargs
    ) -> httpx.Response:
        for attempt in range(self._max_retries + 1):
            response = await self._http.request(
                method, url, headers=self._headers, **kwargs
            )
            if response.status_code not in retry_on or attempt == self._max_retries:
                break
            await asyncio.sleep(self._poll_interval * 2**attempt)
        if response.is_error:
            raise FluxError(f"HTTP {response.status_code}: {response.text[:300]}")
        return response
