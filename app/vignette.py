"""The retail campaign vignette: brief -> hero shot -> edited variants."""

import asyncio
import base64
import io
import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from PIL import Image
from pydantic import BaseModel, Field

from .flux import FluxClient, FluxError
from .scoring import brand_color_delta_e

log = logging.getLogger(__name__)


class Variant(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9-]{1,30}$")
    instruction: str = Field(min_length=3, max_length=600)
    aspect_ratio: Literal["1:1", "4:5", "3:2", "16:9", "9:16"] = "4:5"


DEFAULT_VARIANTS = [
    Variant(
        name="winter-de",
        instruction="Move the product to a German Christmas market at dusk. "
        'Add the headline "Wärme zum Mitnehmen" above it.',
    ),
    Variant(
        name="summer-fr",
        instruction="Move the product to a sunny terrace in the south of France. "
        'Add the headline "L\'été commence ici" above it.',
    ),
    Variant(
        name="story",
        instruction="Recompose as a vertical social story with the product in the "
        "lower third and calm empty space above it.",
        aspect_ratio="9:16",
    ),
]


class Brief(BaseModel):
    product: str = Field(min_length=3, max_length=100)
    description: str = Field(min_length=3, max_length=600)
    brand_color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    model: Literal["flux-3-image", "flux-3-image-klein"] = "flux-3-image"
    # Capped so one request cannot run up an unexpected bill.
    variants: list[Variant] = Field(default=DEFAULT_VARIANTS, max_length=6)


def hero_prompt(brief: Brief) -> str:
    return (
        f"Studio product photograph of {brief.product}: {brief.description}. "
        f"The product's main color is {brief.brand_color}. Centered, soft directional "
        "light, seamless neutral backdrop, sharp focus, no text, no logos."
    )


def edit_prompt(brief: Brief, variant: Variant) -> str:
    return (
        f"{variant.instruction} Keep the {brief.product} from image 1 exactly "
        f"unchanged: same shape, material and color {brief.brand_color}."
    )


class Campaigns:
    """Campaigns as folders on disk: campaign.json plus one PNG per shot."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def create(self, brief: Brief) -> dict:
        names = ["hero", *(v.name for v in brief.variants)]
        if len(set(names)) != len(names):
            raise ValueError("Variant names must be unique and must not be 'hero'")
        campaign = {
            "id": uuid.uuid4().hex[:12],
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "status": "running",
            "brief": brief.model_dump(),
            "shots": {name: {"status": "queued"} for name in names},
        }
        (self.root / campaign["id"]).mkdir()
        self.save(campaign)
        return campaign

    def get(self, campaign_id: str) -> dict | None:
        if not campaign_id.isalnum():
            return None
        path = self.root / campaign_id / "campaign.json"
        return json.loads(path.read_text()) if path.exists() else None

    def save(self, campaign: dict) -> None:
        path = self.root / campaign["id"] / "campaign.json"
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(campaign, indent=2, ensure_ascii=False))
        temp.replace(path)

    async def run(self, flux: FluxClient, campaign_id: str) -> dict:
        campaign = self.get(campaign_id)
        brief = Brief.model_validate(campaign["brief"])
        try:
            hero = await self._shot(
                flux, campaign, "hero", hero_prompt(brief), "1:1", None
            )
            if hero is None:
                for variant in brief.variants:
                    campaign["shots"][variant.name] = {"status": "skipped"}
            else:
                reference = base64.b64encode(hero).decode()
                await asyncio.gather(
                    *(
                        self._shot(
                            flux,
                            campaign,
                            v.name,
                            edit_prompt(brief, v),
                            v.aspect_ratio,
                            [reference],
                        )
                        for v in brief.variants
                    )
                )
        finally:
            done = all(s["status"] == "ready" for s in campaign["shots"].values())
            campaign["status"] = "ready" if done else "failed"
            self.save(campaign)
        return campaign

    async def _shot(self, flux, campaign, name, prompt, aspect_ratio, images):
        shot = campaign["shots"][name] = {"status": "running", "prompt": prompt}
        self.save(campaign)
        try:
            result = await flux.generate(
                prompt,
                model=campaign["brief"]["model"],
                aspect_ratio=aspect_ratio,
                images=images,
            )
            picture = Image.open(io.BytesIO(result.image))
            path = self.root / campaign["id"] / f"{name}.png"
            picture.save(path, "PNG")
            shot.update(
                status="ready",
                file=f"/files/{campaign['id']}/{name}.png",
                seconds=result.seconds,
                credits=result.credits,
                expanded_prompt=result.expanded_prompt,
                brand_color_delta_e=brand_color_delta_e(
                    picture, campaign["brief"]["brand_color"]
                ),
            )
        except Exception as error:
            # One failed shot must not take down the rest of the campaign.
            log.exception("Shot %s of campaign %s failed", name, campaign["id"])
            message = str(error) if isinstance(error, FluxError) else "Unexpected error"
            shot.update(status="failed", error=message)
            return None
        finally:
            self.save(campaign)
        return result.image
