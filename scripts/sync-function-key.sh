#!/usr/bin/env bash
# Copy the Function App's current default key into Salesforce's SFBackup_Azure external credential.
# Use when the console says "Azure rejected the key" (the key was renewed or the app was redeployed).
#   SF_ALIAS=<org alias> bash scripts/sync-function-key.sh      (run after cloudshell-reconnect.sh)
# The key never appears on screen.
set -euo pipefail
RG=${RG:-rg-sfbackup}
SF_ALIAS=${SF_ALIAS:-sfbackup-jwt-check}
APP=${APP:-$(az functionapp list -g "$RG" --query "[0].name" -o tsv)}
API=$(sf org display -o "$SF_ALIAS" --json | jq -r '.result.apiVersion // "64.0"')
CRED_PATH="/services/data/v$API/named-credentials/credential"
BODY=$(mktemp); chmod 600 "$BODY"
FKEY=$(az functionapp keys list -g "$RG" -n "$APP" --query functionKeys.default -o tsv | tr -d '\r\n ')
[ ${#FKEY} -ge 20 ] || { echo "Could not read the function key from $APP (got ${#FKEY} characters)"; exit 1; }
echo "Read a ${#FKEY}-character key from $APP"
jq -n --arg k "$FKEY" \
  '{externalCredential:"SFBackup_Azure", principalName:"FunctionKey", principalType:"NamedPrincipal",
    credentials:{Key:{value:$k, encrypted:true}}}' > "$BODY"
set_cred() { sf api request rest "$CRED_PATH" -X "$1" -b "$(cat "$BODY")" -H "Content-Type: application/json" -o "$SF_ALIAS" 2>/dev/null; }
if [ "${RECREATE:-0}" = 1 ]; then  # start clean: delete the stored key, then create it again
  sf api request rest "$CRED_PATH?externalCredential=SFBackup_Azure&principalName=FunctionKey&principalType=NamedPrincipal" \
    -X DELETE -o "$SF_ALIAS" >/dev/null 2>&1 || true
  RESULT=$(set_cred POST || true)
else
  RESULT=$(set_cred PUT || true)
fi
if grep -q '"errorCode"' <<<"$RESULT"; then RESULT=$(set_cred POST || true); fi
rm -f "$BODY"
if grep -q '"errorCode"' <<<"$RESULT"; then
  echo "Could not update the credential: $(jq -r '.[0].message? // .' <<<"$RESULT" 2>/dev/null | head -c 300)"; exit 1
fi
echo "Function key copied into Salesforce (SFBackup_Azure): $(jq -c '{revision: .credentials.Key.revision}' <<<"$RESULT" 2>/dev/null || echo "$RESULT" | head -c 200)"
