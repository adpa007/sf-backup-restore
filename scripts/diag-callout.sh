#!/usr/bin/env bash
# Diagnose Salesforce -> Azure calls. Run after cloudshell-reconnect.sh. Prints status codes only, never the key.
SF_ALIAS=${SF_ALIAS:-sfbackup-jwt-check}
HOST=${B#https://}; HOST=${HOST%/api}
apex() { echo "$1" | sf apex run -o "$SF_ALIAS" 2>/dev/null | grep -oE 'RESULT [^|]{0,120}|Unauthorized endpoint|System\.[A-Za-z]+Exception[^|]{0,120}' | tail -1; }
echo "1 curl key      : $(curl -s -o /dev/null -w '%{http_code}' -H "x-functions-key: $K" "$B/status")"
echo "2 SF health     : $(apex "HttpRequest r=new HttpRequest();r.setEndpoint('callout:SFBackup_Azure/api/health');r.setMethod('GET');System.debug('RESULT '+new Http().send(r).getStatusCode());")"
echo "3 SF named cred : $(apex "HttpRequest r=new HttpRequest();r.setEndpoint('callout:SFBackup_Azure/api/status');r.setMethod('GET');System.debug('RESULT '+new Http().send(r).getStatusCode());")"
echo "4 SF ?code=key  : $(apex "HttpRequest r=new HttpRequest();r.setEndpoint('callout:SFBackup_Azure/api/status?code=$K');r.setMethod('GET');System.debug('RESULT '+new Http().send(r).getStatusCode());")"
echo "5 SF hdr direct : $(apex "HttpRequest r=new HttpRequest();r.setEndpoint('callout:SFBackup_Azure/api/status');r.setHeader('x-functions-key','$K');r.setMethod('GET');System.debug('RESULT '+new Http().send(r).getStatusCode());")"
echo "6 NC url        : $(sf api request rest '/services/data/v64.0/named-credentials/named-credential-setup/SFBackup_Azure' -o "$SF_ALIAS" 2>/dev/null | jq -r '.calloutUrl // .message' | cut -c1-80)"
echo "7 key sent by SF: $(apex "HttpRequest r=new HttpRequest();r.setEndpoint('callout:SFBackup_Azure/api/keycheck');r.setMethod('GET');System.debug('RESULT '+new Http().send(r).getBody());")"
echo "  expected      : $(printf %s "$K" | sha256sum | cut -c1-8) length ${#K}"
