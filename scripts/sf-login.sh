#!/usr/bin/env bash
# Signs the Salesforce CLI in from a shell with no browser (such as Azure Cloud Shell),
# using the normal browser sign-in (OAuth web flow with PKCE).
#   bash scripts/sf-login.sh [login-url] [alias]
set -euo pipefail
LOGIN_URL=${1:-https://test.salesforce.com}
ALIAS=${2:-sfbackup-sandbox}
REDIRECT="http://localhost:1717/OauthRedirect"
VERIFIER=${SF_PKCE_VERIFIER:-$(openssl rand -base64 96 | tr -d '\n=+/' | cut -c1-64)}
CHALLENGE=$(printf %s "$VERIFIER" | openssl dgst -sha256 -binary | openssl base64 | tr '+/' '-_' | tr -d '=\n')
AUTH_URL="$LOGIN_URL/services/oauth2/authorize?response_type=code&client_id=PlatformCLI&redirect_uri=$(python3 -c 'import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1],safe=""))' "$REDIRECT")&code_challenge=$CHALLENGE&code_challenge_method=S256&scope=refresh_token%20api%20web"

cat <<MSG

1. Open this address in your browser and sign in to Salesforce (click Allow if asked):

$AUTH_URL

2. The browser then lands on a page that can't load (it starts with http://localhost:1717).
   That's expected. Copy that page's full address from the address bar, paste it below and press Enter.
   (What you paste isn't shown.)
MSG
# Drop any keystrokes already waiting, then ask until something with a code is pasted.
while read -r -t 0.2 -n 10000 _discard; do :; done 2>/dev/null || true
BACK=""
until [[ "$BACK" == *"code="* ]]; do
  read -r -s -p "> " BACK; echo
  [[ "$BACK" == *"code="* ]] || echo "That doesn't look like the localhost address (it should contain code=). Try again."
done
CODE=$(python3 -c 'import sys,urllib.parse as u; print(u.parse_qs(u.urlparse(sys.argv[1].strip()).query)["code"][0])' "$BACK")
unset BACK
TOKEN_JSON=$(curl -s -X POST "$LOGIN_URL/services/oauth2/token" -d grant_type=authorization_code -d client_id=PlatformCLI \
  --data-urlencode "redirect_uri=$REDIRECT" --data-urlencode "code=$CODE" -d "code_verifier=$VERIFIER")
unset CODE
if [[ "$(jq -r '.access_token // empty' <<<"$TOKEN_JSON")" == "" ]]; then
  echo "Sign-in failed: $(jq -r '.error_description // .error // "unknown error"' <<<"$TOKEN_JSON")"; exit 1
fi
INSTANCE=$(jq -r .instance_url <<<"$TOKEN_JSON")
SF_ACCESS_TOKEN=$(jq -r .access_token <<<"$TOKEN_JSON") sf org login access-token --instance-url "$INSTANCE" \
  --alias "$ALIAS" --set-default --no-prompt >/dev/null
unset TOKEN_JSON
echo "Signed in to $INSTANCE as alias '$ALIAS'."
