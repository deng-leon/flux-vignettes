import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .flux import FluxClient
from .vignette import Brief, Campaigns

STATIC = Path(__file__).parent / "static"


class Review(BaseModel):
    product_preserved: bool
    on_brand: bool
    text_correct: bool
    verdict: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=500)


def create_app(flux: FluxClient | None = None, data_dir: Path | None = None) -> FastAPI:
    campaigns = Campaigns(data_dir or Path(os.environ.get("DATA_DIR", "data")))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.flux = flux or FluxClient.from_env()
        yield
        await app.state.flux.aclose()

    app = FastAPI(title="FLUX Vignettes", lifespan=lifespan)
    # There is no authentication, so only answer requests addressed to this machine.
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )

    def load(campaign_id: str) -> dict:
        campaign = campaigns.get(campaign_id)
        if campaign is None:
            raise HTTPException(404, "Campaign not found")
        return campaign

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.post("/api/campaigns", status_code=202)
    async def start(brief: Brief, tasks: BackgroundTasks, request: Request) -> dict:
        try:
            campaign = campaigns.create(brief)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        tasks.add_task(campaigns.run, request.app.state.flux, campaign["id"])
        return campaign

    @app.get("/api/campaigns/{campaign_id}")
    async def show(campaign_id: str) -> dict:
        return load(campaign_id)

    @app.put("/api/campaigns/{campaign_id}/shots/{name}/review")
    async def review(campaign_id: str, name: str, body: Review) -> dict:
        campaign = load(campaign_id)
        # The running task owns the manifest until it finishes.
        if campaign["status"] == "running":
            raise HTTPException(409, "Campaign is still running")
        shot = campaign["shots"].get(name)
        if shot is None or shot["status"] != "ready":
            raise HTTPException(404, "No finished shot with that name")
        shot["review"] = body.model_dump()
        campaigns.save(campaign)
        return shot

    app.mount("/files", StaticFiles(directory=campaigns.root), name="files")
    return app


app = create_app()
