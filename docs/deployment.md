# Deployment quick reference

See [README](../README.md) for full cost breakdowns, Free Tier limits, and budget alert setup.

## Local
```bash
./scripts/local-deploy.sh            # Full stack (with Elasticsearch + CDC)
./scripts/local-deploy.sh --budget   # Lean stack (PostgreSQL FTS only)
./scripts/test.sh
./scripts/test-isolation.sh
node tests/frontend-auth.js
./scripts/local-destroy.sh           # Preserves volumes
./scripts/local-destroy.sh --purge   # Deletes volumes
```

## GCP
```bash
cp infra/gcp/terraform.tfvars.example infra/gcp/terraform.tfvars
# Edit project_id and allowed_cidr
./scripts/gcp-deploy.sh --budget     # Recommended for e2-micro Free Tier
./scripts/gcp-deploy.sh              # Full Elasticsearch + CDC stack
```
Tunnel on your Mac:
```bash
gcloud compute ssh ticketmaster-lab --project=YOUR_PROJECT_ID --zone=us-central1-a -- \
  -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8080:localhost:80
```
Cleanup:
```bash
./scripts/gcp-destroy.sh
```
