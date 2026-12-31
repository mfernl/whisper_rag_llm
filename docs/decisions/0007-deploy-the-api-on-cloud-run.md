# 0007 — Deploy the API on Google Cloud Run instead of Render

- Status: Accepted; point 3 changed on 2026-12-31 (3 GiB, see "Changes")
- Date: 2026-12-15
- Constitution: v4.0.1 → v4.1.0 (MINOR: section 2 changes the deployment target and its memory limit; it relaxes a constraint, so no existing spec becomes non-compliant)
- Changes: `specs/000-vision.md` (the sections that say "deployed on Render", roadmap row 10), `docs/architecture.md` section 10 (the memory decision), `docs/spikes/render-memory-check.md` (clean-up), the notes for spec 010 (`CLAUDE.md` section 6)

## Context
- Constitution section 2 fixes the deployment on Render's free tier, 512 MB of RAM. The API with Whisper `tiny` does not fit: it is OOM-killed while transcribing a 7-second file, locally with swap off (spec 004 T13) and on Render itself ("Ran out of memory (used over 512MB)", spike of 2026-12-15, `docs/spikes/render-memory-check.md`). MiniLM (Phase 5) will add more. The constitution requires a decision before spec 005 relies on the 512 MB.
- Options studied (`docs/architecture.md` section 10): transcribe in the Phase 9 worker (each service its own 512 MB; Render's free plan may not include background workers); a lighter Whisper runtime (a stack change); a paid Render plan; another host with more RAM.
- Free hosts compared on 2026-12-15: Koyeb's free instance ([instances](https://www.koyeb.com/docs/reference/instances)) and Railway's free plan ([plans](https://docs.railway.com/pricing/plans)) also give about 512 MB, so they don't help; Fly.io has no free tier for new accounts ([pricing](https://fly.io/pricing), [free trial](https://fly.io/docs/about/free-trial/)); Hugging Face Spaces' free CPU tier ([hardware](https://huggingface.co/docs/hub/main/spaces-gpus)) is contradicted by recent forum reports ([example](https://discuss.huggingface.co/t/free-cpu-basic-quota-is-0-on-new-account/180764)); Oracle Cloud Always Free gives up to 24 GB but is a server to run by hand ([Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/resourceref.htm)); Railway's 30-day trial gives 2 GB, then 5 USD a month ([free trial](https://docs.railway.com/pricing/free-trial)).
- The developer (Marco) wanted the option that is quick to set up and that he trusts, and chose Cloud Run over Railway.

What the documentation says (checked 2026-12-15; the pages were read through search results limited to Google's and Render's domains):

| Fact | Source |
|---|---|
| Memory per instance is configurable up to 32 GiB; more than 512 MiB needs at least 0.5 vCPU, more than 1 GiB needs at least 1 vCPU | [memory limits](https://docs.cloud.google.com/run/docs/configuring/services/memory-limits), [quotas](https://docs.cloud.google.com/run/quotas) |
| Free tier, request-based billing (the default): 180,000 vCPU-seconds, 360,000 GiB-seconds and 2 million requests per month, per billing account | [pricing](https://cloud.google.com/run/pricing), [free features](https://docs.cloud.google.com/free/docs/free-cloud-features) |
| The free tier is a discount at Tier 1 prices; `europe-west3` (Frankfurt) is Tier 2, so there it covers fewer seconds | [pricing](https://cloud.google.com/run/pricing), [locations](https://docs.cloud.google.com/run/docs/locations) |
| The container must listen on `0.0.0.0`; requests go to 8080 by default, the port is configurable, and Cloud Run sets `PORT` | [container contract](https://docs.cloud.google.com/run/docs/container-contract), [configure containers](https://docs.cloud.google.com/run/docs/configuring/services/containers) |
| **The writable file system is in memory**: files written by the container use the instance's memory and are lost when it stops | [container contract](https://docs.cloud.google.com/run/docs/container-contract) |
| `gcloud run deploy --source .` builds with the existing `Dockerfile` in Cloud Build and stores the image in Artifact Registry (repository `cloud-run-source-deploy`, created if missing) | [deploy from source](https://docs.cloud.google.com/run/docs/deploying-source-code), [`gcloud run deploy`](https://docs.cloud.google.com/sdk/gcloud/reference/run/deploy) |
| Default startup probe: TCP, one attempt with a 240 s window; can be extended | [health checks](https://docs.cloud.google.com/run/docs/configuring/healthchecks) |
| A maximum number of instances can be set | [maximum instances](https://docs.cloud.google.com/run/docs/configuring/max-instances-limits) |
| A budget sends alerts (by default at 50 %, 90 %, 100 %) but does not cap spending; spend-cap budgets pause usage, for a limited set of services | [budgets](https://docs.cloud.google.com/billing/docs/how-to/budgets), [spend caps](https://docs.cloud.google.com/billing/docs/how-to/budgets-spend-caps) |
| Google advises against plain environment variables for credentials; Secret Manager can expose a secret as an environment variable (pin a version: environment variables are read at startup) | [configure secrets](https://docs.cloud.google.com/run/docs/configuring/services/secrets), [environment variables](https://docs.cloud.google.com/run/docs/configuring/services/environment-variables) |
| Secret Manager free tier: 6 active secret versions and 10,000 access operations per month | [free features](https://docs.cloud.google.com/free/docs/free-cloud-features) |
| Render free Postgres: expires 30 days after creation, deleted 14 days later with its data; upgrading in place removes the expiry | [Render: free](https://render.com/docs/free#free-postgres) |

## Decision
1. **The API is deployed on Google Cloud Run** (a service, request-based billing, scale to zero), built from the repository's `Dockerfile` with `gcloud run deploy --source .`. Render's web service is no longer the target.
2. **Region `europe-west3` (Frankfurt)**, next to the database. The free tier covers fewer seconds there than in a Tier 1 region; for a demo with little traffic that is accepted, in exchange for low latency to the database.
3. **Memory: 2 GiB and 1 vCPU per instance.** About four times the measured peak (more than 480 MiB anonymous memory, spec 004 T13), leaving room for MiniLM, the in-memory file system and longer audio. Measured again in spec 005, when MiniLM is added.
4. **Whisper `tiny` is baked into the image** (downloaded during `docker build`), not at startup. Files that are part of the image are not written at runtime, so they don't use the in-memory file system; cold starts don't wait for a 75.6 MB download (`tiny.pt`, measured in the local cache) and don't depend on the download server; every instance runs the same model file.
5. **The container keeps port 8000**: the service is deployed with `--port 8000`, so the compose file doesn't change. (Reading `PORT` in the `CMD` is a possible later clean-up, not needed now.)
6. **Cost guard:** maximum instances = 1, and a budget of 1 EUR per month on the billing account: the expected bill is 0, so any charge is a warning. If Cloud Run accepts a spend-cap budget, a spend cap is used instead of an alerts-only budget (checked during setup).
7. **Secrets in Google Secret Manager**: `SECRET_KEY` and `POSTGRES_PASSWORD` are secrets, exposed to the service as the same environment variables and pinned to a version; only the service's account can read them. The other settings (`POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USERNAME`, `POSTGRES_DB`, `PGSSLMODE`) are plain environment variables. Secrets never go into the image or the repository (constitution section 5).
8. **Database: Render's free Postgres**, through its external URL with `PGSSLMODE=require` (as in the spike). The current one expires about 2027-01-14. When a free database expires, a new one is created and migrated, and **the deployed data is lost**. Accepted while the deployment is a demo; revisited when the deployed data must survive (upgrading in place starts at about 6 USD a month, [Render: managed Postgres pricing](https://render.com/articles/managed-postgresql-pricing-2026)).

Reasons:
- **It solves the memory problem without changing the stack**: same image, same Whisper, same code. The worker and the lighter-runtime options change the architecture or the stack, and still have to fit later models in small instances (Claude's judgment).
- **Managed and free within limits**: no server to patch (unlike Oracle), and a free tier that does not expire (unlike Railway's trial).
- **Memory is a setting, not a plan change**: if MiniLM or longer audio need more, the limit is raised with one flag (up to 32 GiB, paid beyond the free tier).
- **Secret Manager is the documented good practice** for credentials on Cloud Run, at no cost for two secrets.

## Consequences
- **A billing account with a card is needed**, and usage beyond the free tier is charged. An alerts-only budget does not stop spending, so maximum instances = 1 is the real guard. Watch billing in the first weeks.
- **Free-tier arithmetic** (Claude's): with 1 vCPU and 2 GiB, the free tier covers about 50 hours of request time per month at Tier 1 prices (180,000 vCPU-seconds ÷ 1 vCPU; 360,000 GiB-seconds ÷ 2 GiB), fewer in Frankfurt.
- **Cold starts**: with scale to zero, the first request after idle starts a new instance and loads Whisper from the image. The image grows by about 76 MB, and the `Dockerfile` needs a build step for the model (a task in the deployment work).
- **Uploaded audio uses memory**: the app writes it to `./temp_audio` before transcribing, so a long upload costs its size in RAM on top of the model. To keep in mind in spec 005.
- **The database is in another provider** (Render): every query crosses the internet with TLS, within Frankfurt.
- **The deployed database is recreated every 30 days** (one free database per workspace): migrations and the admin are created again from the developer's PC, and the deployed data is lost. Spec 010 should turn recreating it into a short written procedure.
- **In-memory state is lost** when an instance stops (real-time sessions; already planned to move to the database in spec 005, ADR 0002).
- **Spec 010 changes**: "README + CD to Render" becomes CD to Cloud Run. Running `alembic upgrade head && uvicorn ...` at startup still works (one instance at most), but the startup probe window (240 s by default) must cover the migration.
- **Render clean-up** once the Cloud Run service works: delete the spike's web service and the throwaway admin; the database stays.
- Constitution section 2 no longer holds the 512 MB limit; the new target and memory limit go there instead.

## Changes
**2026-12-31: 3 GiB instead of 2 GiB (point 3). 1 vCPU stays.** Constitution v4.7.0 → v4.8.0 (MINOR).
- **Why:** with Whisper and `multilingual-e5-small`, several 30 MB uploads in a row reached 1922 of 2048 MiB, and once the server died (spec 007 AC-7.3, `docs/architecture.md` section 10). The code without the agent has the same peaks. With 3 GiB, five uploads in a row peaked at 2006 MiB.
- **1 vCPU is still enough:** Cloud Run asks for 2 vCPU only above 4 GiB ([CPU limits](https://docs.cloud.google.com/run/docs/configuring/services/cpu)).
- **Price:** the free tier covers about 33 hours of request time a month at Tier 1 prices instead of 50 (360,000 GiB-seconds ÷ 3 GiB), fewer in Frankfurt.
- **Not chosen:** a smaller upload limit (about 15 MB), which would halve the longest recording; leaving it for spec 010, because the server could die meanwhile.

## Answered questions
Answered by the developer on 2026-12-15:
- Q1 constitution version: MINOR, v4.1.0.
- Q2 region and size: `europe-west3` (Frankfurt), 2 GiB, 1 vCPU.
- Q3 Whisper: baked into the image.
- Q4 budget: 1 EUR, or a spend cap if Cloud Run supports one.
- Q5 database: Render's free Postgres, recreated when it expires.
- Q6 secrets: Google Secret Manager.

## When
Decided 2026-12-15, after this ADR was accepted: **the deployment is set up at the end, in spec 010**, after the local implementation of specs 005 to 009. Until then nothing runs in the cloud. Before the setup, check again the facts in the table (prices and free tiers change) and whether Google asks this account for a validation prepayment: it depends on country, currency, payment method and an automated risk check ([payment methods](https://docs.cloud.google.com/billing/docs/how-to/payment-methods)); if it does and that is not acceptable, this ADR is revisited.

## Still to verify on the first deploy
- The request timeout (default and maximum) for long transcriptions.
- How Cloud Run reports an out-of-memory kill.
- Whether Cloud Run accepts a spend-cap budget.
