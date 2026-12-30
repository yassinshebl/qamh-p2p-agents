# Cloud Run Teardown Record

- **Project ID:** `qamh-p2p-agents-2026`
- **Service name:** `qamh-p2p-agents`
- **Region:** `us-central1`
- **Artifact Registry repo:** `qamh-p2p`
- **Status:** Local Docker fallback active (no Cloud Billing account linked, so no Cloud Run service or Artifact Registry image was created). Commands below are ready to run within 2 days after Demo Day if deployed to a billed project.
- **Teardown date:** N/A (not deployed to Cloud Run; local container removed after smoke test)

## Commands to Run After Demo Day (When Deployed to Cloud Run)

Delete the Cloud Run service:

```bash
gcloud run services delete qamh-p2p-agents \
  --region=us-central1 \
  --project=qamh-p2p-agents-2026 \
  --quiet
```

Delete the container image repository in Artifact Registry:

```bash
gcloud artifacts repositories delete qamh-p2p \
  --location=us-central1 \
  --project=qamh-p2p-agents-2026 \
  --quiet
```

Verify no Cloud Run services or images remain:

```bash
gcloud run services list \
  --region=us-central1 \
  --project=qamh-p2p-agents-2026 \
  --limit=10

gcloud artifacts repositories list \
  --location=us-central1 \
  --project=qamh-p2p-agents-2026 \
  --limit=10
```

## Local Docker Cleanup Command

To remove the local demo image after Demo Day:

```bash
docker rmi qamh-p2p-agents:local
```

## Notes

- All API keys (`GEMINI_API_KEY`, `LANGSMITH_API_KEY`, `DEMO_TOKEN`) are passed only at runtime via `--env-file` (Docker) or `--set-env-vars` / Secret Manager (Cloud Run) and are never baked into the container image or committed to Git.
