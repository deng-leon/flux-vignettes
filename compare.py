"""Run the same briefs on every model and write a comparison table.

    uv run --env-file .env python compare.py

Each run costs API credits: 2 briefs x 2 models x 4 images = 16 generations.
"""

import asyncio
import json
from pathlib import Path
from statistics import mean

from app.flux import MODELS, FluxClient
from app.vignette import Brief, Campaigns

OUTPUT = Path("data/compare")


def summarize(model: str, shots: list[dict]) -> str:
    ready = [s for s in shots if s["status"] == "ready"]
    if not ready:
        return f"| {model} | 0/{len(shots)} | - | - | - |"
    credits = [s["credits"] for s in ready if s["credits"] is not None]
    return (
        f"| {model} | {len(ready)}/{len(shots)} "
        f"| {mean(s['seconds'] for s in ready):.1f} "
        f"| {f'{mean(credits):.2f}' if credits else '-'} "
        f"| {mean(s['brand_color_delta_e'] for s in ready):.1f} |"
    )


async def main() -> None:
    briefs = json.loads(Path("briefs.json").read_text())
    flux = FluxClient.from_env()
    campaigns = Campaigns(OUTPUT)
    rows = [
        "| Model | Succeeded | Mean seconds | Mean credits | Mean brand color ΔE |",
        "|---|---|---|---|---|",
    ]
    try:
        for model in MODELS:
            shots = []
            for brief in briefs:
                campaign = campaigns.create(Brief(**brief, model=model))
                print(f"{model}: {brief['product']} -> {OUTPUT / campaign['id']}")
                campaign = await campaigns.run(flux, campaign["id"])
                shots += campaign["shots"].values()
            rows.append(summarize(model, shots))
    finally:
        await flux.aclose()
    report = "\n".join(rows) + "\n"
    (OUTPUT / "report.md").write_text(report)
    print(report)


if __name__ == "__main__":
    asyncio.run(main())
