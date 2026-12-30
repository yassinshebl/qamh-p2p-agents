# Cloud Run Teardown Record

- **Project ID:** `qamh-p2p-agents-2026`
- **Service name:** `qamh-p2p-agents`
- **Region:** `us-central1`
- **Artifact Registry repo:** `qamh-p2p`
- **Status:** Pending teardown (to be executed within 2 days after Demo Day)
- **Teardown date:** Pending (to be filled when commands below are run after Demo Day)

## Commands to Run After Demo Day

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

## Notes

- All API keys (`GEMINI_API_KEY`, `LANGSMITH_API_KEY`, `DEMO_TOKEN`) are injected as Cloud Run runtime environment variables and are never baked into the Docker image.
- After running the commands above on Demo Day + 1, update **Status**, **Teardown date**, and paste the verification command output here, then push the commit to GitHub.
