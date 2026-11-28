#!/usr/bin/env bash
# One-shot setup, run in Azure Cloud Shell (Bash) from the repository root:
#   SF_ALIAS=sfbackup-sandbox EMAIL=you@example.com bash scripts/setup-cloudshell.sh
#
# Before running: `sf org login device --instance-url https://test.salesforce.com --alias sfbackup-sandbox`
# The script never prints a secret: the private key and the function key go straight from one system to the other.
set -euo pipefail

RG=${RG:-rg-sfbackup}
LOCATION=${LOCATION:-centralindia}
SF_ALIAS=${SF_ALIAS:-sfbackup-sandbox}
EMAIL=${EMAIL:?Set EMAIL for budget alerts and the connected app contact}
STATE_DIR="$HOME/.sfbackup"
mkdir -p "$STATE_DIR" && chmod 700 "$STATE_DIR"
step() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }

command -v jq >/dev/null || { echo "jq is required"; exit 1; }
# Cloud Shell can't write to the system npm folder, so global installs go to the home folder.
export PATH="$HOME/.npm-global/bin:$PATH"
npm config set prefix "$HOME/.npm-global"
command -v sf >/dev/null || { step "Installing the Salesforce CLI"; npm install --global @salesforce/cli >/dev/null; }

step "1/9 Salesforce org"
ORG_JSON=$(sf org display -o "$SF_ALIAS" --json)
SF_USERNAME=$(jq -r .result.username <<<"$ORG_JSON")
INSTANCE_URL=$(jq -r .result.instanceUrl <<<"$ORG_JSON")
if [[ "$INSTANCE_URL" == *sandbox* || "$INSTANCE_URL" == *test.salesforce* || "$INSTANCE_URL" == *.cs* ]]; then
  SF_LOGIN_URL=${SF_LOGIN_URL:-https://test.salesforce.com}
else
  SF_LOGIN_URL=${SF_LOGIN_URL:-https://login.salesforce.com}
fi
echo "User: $SF_USERNAME   Org: $INSTANCE_URL   Login URL: $SF_LOGIN_URL"

step "2/9 Certificate for the JWT sign-in"
if [[ ! -f "$STATE_DIR/server.key" ]]; then
  openssl req -x509 -newkey rsa:2048 -nodes -keyout "$STATE_DIR/server.key" -out "$STATE_DIR/server.crt" \
    -days 730 -subj "/CN=sfbackup" 2>/dev/null
  chmod 600 "$STATE_DIR/server.key"
fi
if [[ ! -f "$STATE_DIR/consumer_key" ]]; then
  echo "SFBACKUP$(openssl rand -hex 24 | tr 'a-f' 'A-F')" > "$STATE_DIR/consumer_key"
fi
CONSUMER_KEY=$(cat "$STATE_DIR/consumer_key")
echo "Certificate and consumer key ready (kept in $STATE_DIR)."

if [[ "${RESUME_AT_SALESFORCE:-}" == "1" ]]; then
step "Resuming: reading the existing Azure deployment"
OUT=$(az deployment group show -g "$RG" -n sfbackup --query properties.outputs -o json)
APP=$(jq -r .functionAppName.value <<<"$OUT")
APP_URL=$(jq -r .functionAppUrl.value <<<"$OUT")
VAULT=$(jq -r .keyVaultName.value <<<"$OUT")
echo "Function app: $APP ($APP_URL)"
WORK=$(mktemp -d)
else
step "3/9 Connected app in Salesforce"
WORK=$(mktemp -d)
mkdir -p "$WORK/force-app/main/default/connectedApps"
cp salesforce/sfdx-project.json "$WORK/"
CERT=$(cat "$STATE_DIR/server.crt")
python3 - "$WORK" "$EMAIL" "$CONSUMER_KEY" "$CERT" <<'PY'
import sys
work, email, key, cert = sys.argv[1:5]
src = open("salesforce/setup/connectedApps/SFBackup_Integration.connectedApp-meta.xml").read()
out = src.replace("__EMAIL__", email).replace("__CONSUMER_KEY__", key).replace("__CERT__", cert)
open(f"{work}/force-app/main/default/connectedApps/SFBackup_Integration.connectedApp-meta.xml", "w").write(out)
PY
(cd "$WORK" && sf project deploy start --source-dir force-app -o "$SF_ALIAS" --wait 20 >/dev/null)
echo "Connected app 'SFBackup Integration' deployed."

step "4/9 Azure resources (Bicep)"
SUB=$(az account show --query id -o tsv)
echo "Subscription: $(az account show --query name -o tsv) ($SUB)"
for ns in Microsoft.Web Microsoft.Storage Microsoft.KeyVault Microsoft.Insights Microsoft.OperationalInsights Microsoft.Consumption; do
  az provider register --namespace $ns >/dev/null 2>&1 || true
done
if ! az functionapp list-flexconsumption-locations --query "[].name" -o tsv 2>/dev/null | tr -d ' ' | grep -qix "$(tr -d ' ' <<<"$LOCATION")"; then
  echo "Flex Consumption isn't offered in $LOCATION; using southeastasia."
  LOCATION=southeastasia
fi
az group create -n "$RG" -l "$LOCATION" -o none
OUT=$(az deployment group create -g "$RG" -n sfbackup -f infra/main.bicep \
  -p sfClientId="$CONSUMER_KEY" sfUsername="$SF_USERNAME" sfLoginUrl="$SF_LOGIN_URL" budgetEmail="$EMAIL" \
  --query properties.outputs -o json)
APP=$(jq -r .functionAppName.value <<<"$OUT")
APP_URL=$(jq -r .functionAppUrl.value <<<"$OUT")
VAULT=$(jq -r .keyVaultName.value <<<"$OUT")
echo "Function app: $APP ($APP_URL)   Key Vault: $VAULT"

step "5/9 Private key into Key Vault"
ME=$(az ad signed-in-user show --query id -o tsv)
VAULT_ID=$(az keyvault show -n "$VAULT" --query id -o tsv)
az role assignment create --role "Key Vault Secrets Officer" --assignee-object-id "$ME" \
  --assignee-principal-type User --scope "$VAULT_ID" -o none 2>/dev/null || true
for i in $(seq 1 20); do
  if az keyvault secret set --vault-name "$VAULT" -n sf-private-key -f "$STATE_DIR/server.key" -o none 2>/dev/null; then
    echo "Stored sf-private-key."; break
  fi
  echo "Waiting for the Key Vault role to apply ($i)..."; sleep 15
done

step "6/9 Publish the function code"
command -v func >/dev/null || npm install --global azure-functions-core-tools@4 --unsafe-perm true >/dev/null
(cd backend && func azure functionapp publish "$APP" --python)
az functionapp restart -g "$RG" -n "$APP" -o none

fi

if [[ "${RESUME_AT_WIRE:-}" != "1" ]]; then
step "7/9 Salesforce package"
rm -rf "$WORK" && WORK=$(mktemp -d)
cp -r salesforce/force-app salesforce/sfdx-project.json "$WORK/"
HOST=${APP_URL#https://}
sed -i "s|https://REPLACE-WITH-FUNCTION-APP-HOST.azurewebsites.net|https://$HOST|" \
  "$WORK/force-app/main/default/namedCredentials/SFBackup_Azure.namedCredential-meta.xml"
(cd "$WORK" && sf project deploy start --source-dir force-app -o "$SF_ALIAS" --wait 30 \
  --test-level RunSpecifiedTests --tests SFBackupConsoleControllerTest --tests SFBackupRestResourceTest)
sf org assign permset -n SFBackup_Admin -n SFBackup_Integration -o "$SF_ALIAS" >/dev/null 2>&1 || true
echo "Package deployed; permission sets assigned to $SF_USERNAME."
fi

step "8/9 Wire Salesforce to Azure"
# Pre-authorize the connected app for the integration permission set.
PS_ID=$(sf data query -o "$SF_ALIAS" --json -q "SELECT Id FROM PermissionSet WHERE Name='SFBackup_Integration'" | jq -r '.result.records[0].Id')
APP_ID=$(sf data query -o "$SF_ALIAS" --json -q "SELECT Id FROM ConnectedApplication WHERE Name='SFBackup Integration'" | jq -r '.result.records[0].Id')
sf data create record -o "$SF_ALIAS" -s SetupEntityAccess -v "ParentId=$PS_ID SetupEntityId=$APP_ID" >/dev/null 2>&1 || true
# Put the function key into the external credential without showing it.
FKEY=$(az functionapp keys list -g "$RG" -n "$APP" --query functionKeys.default -o tsv)
BODY=$(mktemp)
jq -n --arg k "$FKEY" '{externalCredential:"SFBackup_Azure", principalName:"FunctionKey", principalType:"NamedPrincipal",
  credentials:{Key:{value:$k, encrypted:true}}}' > "$BODY"
API=$(jq -r '.result.apiVersion // "64.0"' <<<"$ORG_JSON")
TOKEN=$(sf org display -o "$SF_ALIAS" --verbose --json | jq -r .result.accessToken)
CRED_URL="$INSTANCE_URL/services/data/v$API/named-credentials/credential"
code=$(curl -s -o /tmp/cred.out -w '%{http_code}' -X POST "$CRED_URL" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" --data @"$BODY")
if [[ "$code" != 2* ]]; then  # already set once: update it instead
  code=$(curl -s -o /tmp/cred.out -w '%{http_code}' -X PUT "$CRED_URL" -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" --data @"$BODY")
fi
unset TOKEN
if [[ "$code" != 2* ]]; then echo "Could not set the external credential (HTTP $code): $(cat /tmp/cred.out)"; exit 1; fi
rm -f /tmp/cred.out
rm -f "$BODY"; unset FKEY
echo "Function key stored in the SFBackup_Azure external credential."

step "9/9 Checks"
curl -fsS "$APP_URL/api/health" && echo
for i in $(seq 1 20); do
  if sf org login jwt --client-id "$CONSUMER_KEY" --username "$SF_USERNAME" --jwt-key-file "$STATE_DIR/server.key" \
       --instance-url "$SF_LOGIN_URL" --alias sfbackup-jwt-check >/dev/null 2>&1; then
    echo "JWT sign-in works."; break
  fi
  echo "Waiting for the connected app to become active (can take up to 10 minutes) ($i)..."; sleep 30
done
cat <<DONE

Setup finished.
  Function app : $APP_URL
  Resource group: $RG ($LOCATION)
  Salesforce   : $INSTANCE_URL  -> App Launcher > Backup Console
Next: Backup Console > Run backup now > Full.
DONE
