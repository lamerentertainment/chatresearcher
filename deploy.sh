#!/bin/bash

# Exit immediately if a command exits with a non-zero status.
set -e

# Wenn TENANT nicht in der Umgebung gesetzt ist, versuchen wir es aus .env zu lesen
if [ -z "$TENANT" ] && [ -f .env ]; then
  TENANT=$(grep '^TENANT=' .env | cut -d '=' -f2-)
fi
TENANT="${TENANT:-krg}"

# Umgebungsvariablen aus .env.<tenant> oder .env laden falls nicht bereits gesetzt
ENV_FILE=".env"
if [ -f ".env.$TENANT" ]; then
  ENV_FILE=".env.$TENANT"
fi

env_wert() { [ -f "$ENV_FILE" ] && grep "^$1=" "$ENV_FILE" | cut -d '=' -f2- | tr -d '"'; }

# Ziel je Mandant aus .env.<tenant>. Ohne Angabe gelten die bisherigen Werte
# (Projekt «Private Experimente», Frankfurt, Default-Datenbank, kein Hosting).
PROJECT_ID="${GCP_PROJECT:-$(env_wert GCP_PROJECT)}"; PROJECT_ID="${PROJECT_ID:-gen-lang-client-0915148106}"
REGION="${GCP_REGION:-$(env_wert GCP_REGION)}"; REGION="${REGION:-europe-west3}"
SERVICE="${SERVICE:-$(env_wert CLOUD_RUN_SERVICE)}"; SERVICE="${SERVICE:-chat-researcher-$TENANT}"
FIRESTORE_DATABASE="${FIRESTORE_DATABASE:-$(env_wert FIRESTORE_DATABASE)}"
HOSTING_SITE="${HOSTING_SITE:-$(env_wert HOSTING_SITE)}"
if [ -n "$HOSTING_SITE" ]; then
  FIREBASE_DOMAINS="https://${HOSTING_SITE}.web.app,https://${HOSTING_SITE}.firebaseapp.com"
else
  FIREBASE_DOMAINS="https://${PROJECT_ID}.web.app,https://${PROJECT_ID}.firebaseapp.com"
fi
echo "Ziel: Projekt $PROJECT_ID, Region $REGION, Service $SERVICE, Datenbank ${FIRESTORE_DATABASE:-(default)}, Hosting ${HOSTING_SITE:-–}"

if [ -f "$ENV_FILE" ]; then
  [ -z "$ANTHROPIC_API_KEY" ] && export ANTHROPIC_API_KEY=$(grep '^ANTHROPIC_API_KEY=' "$ENV_FILE" | cut -d '=' -f2-)
  [ -z "$ADMIN_PASSWORD" ] && export ADMIN_PASSWORD=$(grep '^ADMIN_PASSWORD=' "$ENV_FILE" | cut -d '=' -f2-)
  [ -z "$JWT_SECRET" ] && export JWT_SECRET=$(grep '^JWT_SECRET=' "$ENV_FILE" | cut -d '=' -f2-)
  [ -z "$ALLOWED_FRAME_ANCESTORS" ] && export ALLOWED_FRAME_ANCESTORS=$(grep '^ALLOWED_FRAME_ANCESTORS=' "$ENV_FILE" | cut -d '=' -f2-)
  [ -z "$SECURE_COOKIES" ] && export SECURE_COOKIES=$(grep '^SECURE_COOKIES=' "$ENV_FILE" | cut -d '=' -f2-)
  [ -z "$HERMES_API_KEY" ] && export HERMES_API_KEY=$(grep '^HERMES_API_KEY=' "$ENV_FILE" | cut -d '=' -f2-)
  [ -z "$HERMES_URL" ] && export HERMES_URL=$(grep '^HERMES_URL=' "$ENV_FILE" | cut -d '=' -f2-)
  [ -z "$HERMES_REMOTE_API_KEY" ] && export HERMES_REMOTE_API_KEY=$(grep '^HERMES_REMOTE_API_KEY=' "$ENV_FILE" | cut -d '=' -f2-)
  [ -z "$HERMES_REMOTE_URL" ] && export HERMES_REMOTE_URL=$(grep '^HERMES_REMOTE_URL=' "$ENV_FILE" | cut -d '=' -f2-)
fi

echo "--- 1. Importiere Präjudizen ---"
rm -f data/praejudizen.db
if [ -f "skills/$TENANT/Praejudizen.csv" ]; then
  PYTHONPATH=. python3 scripts/import_data.py "skills/$TENANT/Praejudizen.csv"
else
  echo "    → Keine Präjudizen-CSV für Tenant $TENANT gefunden. Überspringe Import."
fi

echo "--- 1b. Rechtliche Textbausteine aktualisieren ---"
if [ -f "skills/$TENANT/TB-Strafrecht.docx" ]; then
  python3 scripts/split_docx_to_md.py "skills/$TENANT/TB-Strafrecht.docx" "./skills/$TENANT/textbausteine-erstellen/resources/"
else
  echo "    → Keine Textbausteine-Docx für Tenant $TENANT gefunden. Überspringe Aktualisierung."
fi


echo "--- 1c. Skills zur Anthropic API hochladen ---"
python3 scripts/deploy_skills.py


echo "--- 2. Backend Deployment (Cloud Run) ---"
gcloud run deploy $SERVICE \
    --project $PROJECT_ID \
    --source . \
    --region $REGION \
    --allow-unauthenticated

echo "--- 3. CLOUD_RUN_URL und CORS_ORIGINS setzen ---"
CLOUD_RUN_URL=$(gcloud run services describe $SERVICE \
    --project $PROJECT_ID \
    --region $REGION \
    --format 'value(status.url)')
echo "    → $CLOUD_RUN_URL"

# Dynamisch die Umgebungsvariablen für gcloud zusammenbauen (verhindert das Überschreiben mit leeren Werten)
ENV_VARS="CLOUD_RUN_URL=${CLOUD_RUN_URL}|CORS_ORIGINS=${FIREBASE_DOMAINS}|TENANT=${TENANT}|GOOGLE_CLOUD_PROJECT=${PROJECT_ID}"
[ -n "$FIRESTORE_DATABASE" ] && ENV_VARS="${ENV_VARS}|FIRESTORE_DATABASE=${FIRESTORE_DATABASE}"

[ -n "$ANTHROPIC_API_KEY" ] && ENV_VARS="${ENV_VARS}|ANTHROPIC_API_KEY=${ANTHROPIC_API_KEY}"
[ -n "$ADMIN_PASSWORD" ] && ENV_VARS="${ENV_VARS}|ADMIN_PASSWORD=${ADMIN_PASSWORD}"
[ -n "$JWT_SECRET" ] && ENV_VARS="${ENV_VARS}|JWT_SECRET=${JWT_SECRET}"
[ -n "$ALLOWED_FRAME_ANCESTORS" ] && ENV_VARS="${ENV_VARS}|ALLOWED_FRAME_ANCESTORS=${ALLOWED_FRAME_ANCESTORS}"
[ -n "$SECURE_COOKIES" ] && ENV_VARS="${ENV_VARS}|SECURE_COOKIES=${SECURE_COOKIES}"

[ -n "$HERMES_API_KEY" ] && ENV_VARS="${ENV_VARS}|HERMES_API_KEY=${HERMES_API_KEY}"
[ -n "$HERMES_URL" ] && ENV_VARS="${ENV_VARS}|HERMES_URL=${HERMES_URL}"
[ -n "$HERMES_REMOTE_API_KEY" ] && ENV_VARS="${ENV_VARS}|HERMES_REMOTE_API_KEY=${HERMES_REMOTE_API_KEY}"
[ -n "$HERMES_REMOTE_URL" ] && ENV_VARS="${ENV_VARS}|HERMES_REMOTE_URL=${HERMES_REMOTE_URL}"

# ^|^ als Trennzeichen, damit das Komma in CORS_ORIGINS nicht als Env-Var-Separator gilt
gcloud run services update $SERVICE \
    --project $PROJECT_ID \
    --region $REGION \
    --update-env-vars "^|^${ENV_VARS}"

echo "--- 4. Frontend Deployment (Firebase Hosting) ---"
if [ -n "$HOSTING_SITE" ]; then
  # firebase.json leitet die Site auf $SERVICE in $REGION weiter
  firebase deploy --only "hosting:$HOSTING_SITE" --project "$PROJECT_ID"
else
  echo "    → Kein HOSTING_SITE für Tenant $TENANT. Überspringe Hosting (nie ohne Ziel deployen)."
fi

echo "--- Deployment erfolgreich abgeschlossen ---"
