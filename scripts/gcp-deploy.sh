#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

budget_mode=false
if [[ "${1:-}" == "--budget" || "${DEPLOY_MODE:-}" == "budget" ]]; then
  budget_mode=true
fi

[[ -f infra/gcp/terraform.tfvars ]] || { echo 'Configure infra/gcp/terraform.tfvars first.'; exit 1; }
terraform -chdir=infra/gcp init
terraform -chdir=infra/gcp fmt
terraform -chdir=infra/gcp validate
terraform -chdir=infra/gcp plan -out=plan
read -r -p 'Create the Google Cloud resources shown? Type deploy: ' answer
[[ "$answer" == deploy ]] || exit 1
terraform -chdir=infra/gcp apply plan

project=$(terraform -chdir=infra/gcp output -raw project_id)
zone=$(terraform -chdir=infra/gcp output -raw zone)
instance=$(terraform -chdir=infra/gcp output -raw instance_name)
machine_type=$(terraform -chdir=infra/gcp output -raw machine_type)

if [[ "$machine_type" == *"/e2-micro" && "$budget_mode" == false ]]; then
  echo 'Note: e2-micro has 1 GiB RAM + 2 GiB swap; Elasticsearch will use swap. Pass --budget for ultra-lean PostgreSQL search mode.'
fi

ready=false
for attempt in {1..60}; do
  if gcloud compute ssh "$instance" --project="$project" --zone="$zone" --quiet --command='test -f /opt/ticketmaster/bootstrap-ready'; then
    ready=true
    break
  fi
  sleep 10
done
[[ "$ready" == true ]] || { echo 'Bootstrap failed. Resources remain; inspect serial logs or run gcp-destroy.sh.'; exit 1; }

tar -czf .bundle.tar.gz app gateway requirements.txt Dockerfile compose.yaml compose.budget.yaml .dockerignore
gcloud compute scp .bundle.tar.gz "$instance:/tmp/ticketmaster-bundle.tar.gz" --project="$project" --zone="$zone" --quiet

remote_script=$(mktemp)
trap 'unlink "$remote_script"' EXIT
cat > "$remote_script" <<REMOTE
#!/bin/bash
set -euo pipefail
cd /opt/ticketmaster
tar -xzf /tmp/ticketmaster-bundle.tar.gz
if [[ ! -f .env ]]; then
  umask 077
  printf 'POSTGRES_PASSWORD=%s\nJWT_SECRET=%s\nBIND_ADDRESS=0.0.0.0\nPORT=80\n' "\$(openssl rand -hex 24)" "\$(openssl rand -hex 32)" > .env
fi
if [[ "$budget_mode" == "true" ]]; then
  docker compose -f compose.yaml -f compose.budget.yaml up -d --build --remove-orphans --wait --wait-timeout 360
else
  docker compose -f compose.yaml up -d --build --remove-orphans --wait --wait-timeout 360
fi
curl -fsS http://127.0.0.1/health/event
curl -fsS http://127.0.0.1/health/search
curl -fsS http://127.0.0.1/health/booking
REMOTE

gcloud compute scp "$remote_script" "$instance:/tmp/ticketmaster-deploy.sh" --project="$project" --zone="$zone" --quiet
gcloud compute ssh "$instance" --project="$project" --zone="$zone" --quiet --command='sudo bash /tmp/ticketmaster-deploy.sh'
echo "Tunnel: gcloud compute ssh $instance --project=$project --zone=$zone -- -N -L 8080:localhost:80"
echo 'Open http://localhost:8080 and register/sign in.'
