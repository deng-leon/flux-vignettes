# FLUX Vignettes

A small FastAPI demo of a retail campaign workflow on the
[Black Forest Labs API](https://docs.bfl.ai): one product brief becomes a hero shot and
market variants, each **edited from that hero** so the product stays the same.

This is a personal demo project, not affiliated with or endorsed by Black Forest Labs.

![Hero shot, German winter variant, French summer variant and social story of the same mug](docs/campaign.jpg)

*One unedited run on FLUX 3 Image: hero, `winter-de`, `summer-fr` and `story`.*

## Run it

Needs [uv](https://docs.astral.sh/uv/) and a key from the
[BFL dashboard](https://dashboard.bfl.ai). Each campaign costs API credits.

```bash
cp .env.example .env        # then set BFL_API_KEY
uv run --env-file .env uvicorn app.main:app
```

Open <http://localhost:8000>, or <http://localhost:8000/docs> for the API.

## How it works

```
brief ──> hero (text-to-image) ──┬──> winter-de (edit, German headline)
                                 ├──> summer-fr (edit, French headline)
                                 └──> story     (edit, 9:16)
```

| File | Responsibility |
|---|---|
| `app/flux.py` | API client: submit, poll, download |
| `app/vignette.py` | Prompts, orchestration, storage |
| `app/scoring.py` | Brand color check |
| `app/main.py` | REST API and static UI |

## Integration decisions

- **EU by default.** Requests go to `api.eu.bfl.ai`.
- **Poll the returned `polling_url`,** and only send the key to `*.bfl.ai` over HTTPS.
- **Download at once,** because result URLs are signed and expire.
- **Retries avoid double billing.** A submit is repeated only on `429`. Polls also retry
  on `5xx`.
- **Concurrency is capped** (`BFL_CONCURRENCY`), since limits apply to running tasks.
- **Failures stay local.** Moderation or errors mark one shot, not the whole campaign.
  If the hero fails, no variants are requested.
- **Spend is bounded:** at most six variants per request.

## Evaluation

Two layers, on purpose:

1. **Measured:** color distance (CIE76 ΔE, lower is better) between the brand color
   and the closest 3% of pixels. It is cheap, repeatable and independent of product
   size, but it cannot tell whether those pixels are on the product, and lighting moves
   the score.
2. **Human:** a reviewer checks product preservation, brand fit and rendered text, then
   approves or rejects. Reviews are saved with the campaign.

Compare models on the same briefs (latency, cost, success rate, brand color):

```bash
uv run --env-file .env python compare.py   # 16 generations
```

## Not production ready

No authentication, so keep it on localhost. Background tasks run in-process, so a
restart leaves a campaign as `running`. For production I would add a queue, webhooks
instead of polling, object storage, per-user budgets and an automated vision-model judge.

## Development

```bash
uv run pytest && uv run ruff check && uv run ruff format --check
```

Tests use a fake API, so they need no key and cost nothing.

## License

[MIT](LICENSE)
