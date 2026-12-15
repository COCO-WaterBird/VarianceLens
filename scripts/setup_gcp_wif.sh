#!/usr/bin/env bash
# One-time GCP setup for the GitHub Actions workflow (run by a project owner).
#
# Creates:
#   - datasets finops_raw and finops_mart (old pipeline) and variancelens
#     (BQ_DATASET, the variancelens package; workflow variancelens.yml)
#   - service account finops-reporter with least privilege:
#       roles/bigquery.jobUser    (project: run queries and load jobs)
#       roles/bigquery.dataEditor (granted on these datasets only, not the project)
#   - a Workload Identity Pool + GitHub OIDC provider restricted to ONE repository,
#     so the workflow gets short-lived credentials and no key file ever exists.
#
# Usage: PROJECT_ID=my-proj GITHUB_REPO=owner/ai-finops-variance-reporter bash scripts/setup_gcp_wif.sh
set -euo pipefail

: "${PROJECT_ID:?set PROJECT_ID}"
: "${GITHUB_REPO:?set GITHUB_REPO as owner/name}"
LOCATION="${BQ_LOCATION:-US}"
DATASET="${BQ_DATASET:-variancelens}"
SA_NAME="finops-reporter"
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
POOL="github-pool"
PROVIDER="github-provider"

gcloud config set project "$PROJECT_ID"
gcloud services enable bigquery.googleapis.com iamcredentials.googleapis.com sts.googleapis.com

for ds in finops_raw finops_mart "$DATASET"; do
  bq --location="$LOCATION" mk --dataset --force "${PROJECT_ID}:${ds}" || true
done

gcloud iam service-accounts create "$SA_NAME" --display-name="FinOps variance reporter" || true
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${SA_EMAIL}" --role="roles/bigquery.jobUser" --condition=None

# Dataset-level dataEditor (least privilege: no access to other datasets).
for ds in finops_raw finops_mart "$DATASET"; do
  bq query --use_legacy_sql=false --location="$LOCATION" \
    "GRANT \`roles/bigquery.dataEditor\` ON SCHEMA \`${PROJECT_ID}.${ds}\` TO \"serviceAccount:${SA_EMAIL}\""
done

PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
gcloud iam workload-identity-pools create "$POOL" --location=global --display-name="GitHub Actions" || true
gcloud iam workload-identity-pools providers create-oidc "$PROVIDER" \
  --location=global --workload-identity-pool="$POOL" \
  --issuer-uri="https://token.actions.githubusercontent.com" \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
  --attribute-condition="assertion.repository == '${GITHUB_REPO}'" || true

gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" \
  --role="roles/iam.workloadIdentityUser" \
  --member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL}/attribute.repository/${GITHUB_REPO}"

echo
echo "Set these GitHub repository VARIABLES (Settings > Secrets and variables > Actions > Variables):"
echo "  VARIANCELENS_BACKEND=bigquery"
echo "  GCP_PROJECT_ID=${PROJECT_ID}        (variancelens.yml)"
echo "  BQ_DATASET=${DATASET}"
echo "  GCP_PROJECT=${PROJECT_ID}           (old monthly_report.yml only)"
echo "  GCP_SERVICE_ACCOUNT=${SA_EMAIL}"
echo "  GCP_WIF_PROVIDER=projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL}/providers/${PROVIDER}"
echo "Optional SECRETS: SLACK_WEBHOOK_URL, ALERT_SLACK_WEBHOOK_URL, SMTP_PASSWORD, and the API key of LLM_MODEL"
echo "(e.g. GEMINI_API_KEY). Without them runs are dry runs with the offline model (docs/runbook.md section 16)."
