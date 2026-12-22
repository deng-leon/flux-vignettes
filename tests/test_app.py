import asyncio
import io
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.flux import FluxClient, FluxError, Moderated
from app.main import create_app
from app.scoring import brand_color_delta_e

BRIEF = {"product": "a mug", "description": "matte glaze", "brand_color": "#1f6f5c"}


def png(color="#1f6f5c") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buffer, "PNG")
    return buffer.getvalue()


class FakeBFL:
    """Stands in for the API. `statuses` are returned by successive polls."""

    def __init__(self, statuses=(), submit_codes=(), polling_host="api.eu.bfl.ai"):
        self.statuses = list(statuses)
        self.submit_codes = list(submit_codes)
        self.polling_host = polling_host
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "POST":
            if self.submit_codes:
                return httpx.Response(self.submit_codes.pop(0))
            url = f"https://{self.polling_host}/v1/get_result?id=1"
            return httpx.Response(
                200, json={"id": "1", "polling_url": url, "cost": 3.0}
            )
        if request.url.host == "delivery.eu.bfl.ai":
            return httpx.Response(200, content=png())
        status = self.statuses.pop(0) if self.statuses else "Ready"
        result = {"sample": "https://delivery.eu.bfl.ai/x.png", "prompt": "expanded"}
        return httpx.Response(
            200,
            json={"status": status, "result": result if status == "Ready" else None},
        )


def client(fake: FakeBFL) -> FluxClient:
    return FluxClient("secret", transport=httpx.MockTransport(fake), poll_interval=0)


def test_generate_retries_429_polls_and_keeps_key_off_the_download():
    fake = FakeBFL(statuses=["Pending", "Generating"], submit_codes=[429])

    result = asyncio.run(client(fake).generate("a mug"))

    assert (result.credits, result.expanded_prompt) == (3.0, "expanded")
    assert [r.method for r in fake.requests].count("POST") == 2
    assert "x-key" not in fake.requests[-1].headers


def test_submit_is_not_repeated_after_a_server_error():
    fake = FakeBFL(submit_codes=[500])

    with pytest.raises(FluxError, match="500"):
        asyncio.run(client(fake).generate("a mug"))

    assert len(fake.requests) == 1


@pytest.mark.parametrize(
    "status,error", [("Content Moderated", Moderated), ("Error", FluxError)]
)
def test_terminal_statuses_raise(status, error):
    with pytest.raises(error):
        asyncio.run(client(FakeBFL(statuses=[status])).generate("a mug"))


def test_key_is_never_sent_to_a_foreign_polling_url():
    fake = FakeBFL(polling_host="bfl.ai.attacker.example")

    with pytest.raises(FluxError, match="non-BFL"):
        asyncio.run(client(fake).generate("a mug"))

    assert len(fake.requests) == 1


def test_campaign_edits_variants_from_the_hero_and_accepts_a_review(tmp_path):
    fake = FakeBFL()
    with TestClient(create_app(client(fake), tmp_path)) as http:
        campaign_id = http.post("/api/campaigns", json=BRIEF).json()["id"]
        campaign = http.get(f"/api/campaigns/{campaign_id}").json()

        assert campaign["status"] == "ready"
        assert http.get(campaign["shots"]["story"]["file"]).status_code == 200
        posts = [json.loads(r.content) for r in fake.requests if r.method == "POST"]
        assert ["images" in p for p in posts] == [False, True, True, True]

        review = dict.fromkeys(
            ["product_preserved", "on_brand", "text_correct"], True
        ) | {"verdict": "approved"}
        url = f"/api/campaigns/{campaign_id}/shots/hero/review"
        assert http.put(url, json=review).status_code == 200
        saved = http.get(f"/api/campaigns/{campaign_id}").json()
        assert saved["shots"]["hero"]["review"]["verdict"] == "approved"


def test_failed_hero_skips_the_paid_variants(tmp_path):
    fake = FakeBFL(statuses=["Request Moderated"])
    with TestClient(create_app(client(fake), tmp_path)) as http:
        campaign_id = http.post("/api/campaigns", json=BRIEF).json()["id"]
        campaign = http.get(f"/api/campaigns/{campaign_id}").json()

    assert campaign["status"] == "failed"
    assert campaign["shots"]["story"]["status"] == "skipped"
    assert [r.method for r in fake.requests].count("POST") == 1


def test_duplicate_variant_names_are_rejected(tmp_path):
    variant = {"name": "hero", "instruction": "make it blue"}
    with TestClient(create_app(client(FakeBFL()), tmp_path)) as http:
        response = http.post("/api/campaigns", json=BRIEF | {"variants": [variant]})

    assert response.status_code == 422


def test_brand_color_score_ignores_product_size():
    scene = Image.new("RGB", (96, 96), "#ffffff")
    scene.paste("#1f6f5c", (0, 0, 24, 24))

    assert brand_color_delta_e(scene, "#1f6f5c") == 0
    assert brand_color_delta_e(scene, "#d9531e") > 30
