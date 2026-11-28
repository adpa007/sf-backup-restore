#!/usr/bin/env bash
# Rebuild a fresh (ephemeral) Cloud Shell for working on an existing install:
#   source <(curl -fsSL https://raw.githubusercontent.com/adpa007/sf-backup-restore/main/scripts/cloudshell-reconnect.sh)
# Installs the Salesforce CLI, clones the repo, logs in to Salesforce with the JWT key held in Key Vault
# (alias sfbackup-jwt-check), and exports APP, RG, B (API base URL) and K (function key) for curl calls.
# Nothing secret is printed; the key file is deleted straight after login.

RG=${RG:-rg-sfbackup}
export PATH="$HOME/.npm-global/bin:$PATH"
npm config set prefix "$HOME/.npm-global"
command -v sf >/dev/null || { echo "Installing the Salesforce CLI (about 2 minutes)..."; \
  npm install --global @salesforce/cli --allow-scripts=@salesforce/cli >/dev/null 2>&1; }
[ -d "$HOME/sf-backup-restore" ] || git clone -q https://github.com/adpa007/sf-backup-restore "$HOME/sf-backup-restore"
git -C "$HOME/sf-backup-restore" pull -q

APP=$(az functionapp list -g "$RG" --query "[0].name" -o tsv)
VAULT=$(az keyvault list -g "$RG" --query "[0].name" -o tsv)
setting() { az functionapp config appsettings list -g "$RG" -n "$APP" --query "[?name=='$1'].value | [0]" -o tsv; }
SF_CLIENT_ID=$(setting SF_CLIENT_ID); SF_USERNAME=$(setting SF_USERNAME); SF_LOGIN_URL=$(setting SF_LOGIN_URL)

KEYFILE=$(mktemp); chmod 600 "$KEYFILE"
az keyvault secret show --vault-name "$VAULT" -n sf-private-key --query value -o tsv > "$KEYFILE"
if sf org login jwt --client-id "$SF_CLIENT_ID" --username "$SF_USERNAME" --jwt-key-file "$KEYFILE" \
     --instance-url "$SF_LOGIN_URL" --alias sfbackup-jwt-check >/dev/null 2>&1; then
  echo "Salesforce: logged in as $SF_USERNAME (alias sfbackup-jwt-check)"
else
  echo "Salesforce: JWT login failed"
fi
rm -f "$KEYFILE"

# az functionapp show returns nulls on Flex Consumption, so read the site resource directly
B="https://$(az resource show -g "$RG" -n "$APP" --resource-type Microsoft.Web/sites --query properties.defaultHostName -o tsv)/api"
K=$(az functionapp keys list -g "$RG" -n "$APP" --query functionKeys.default -o tsv)
export APP RG B K
cd "$HOME/sf-backup-restore"
echo "Function app: $APP   Health: $(curl -s -o /dev/null -w '%{http_code}' -H "x-functions-key: $K" "$B/health")"
