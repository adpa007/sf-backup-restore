// Turns on "Allow formulas in HTTP header" for SFBackup_Azure without touching its URL or key.
// Needed so the external credential header {!$Credential.SFBackup_Azure.Key} is replaced by the stored key.
ConnectApi.NamedCredential nc = ConnectApi.NamedCredentials.getNamedCredential('SFBackup_Azure');
ConnectApi.NamedCredentialInput i = new ConnectApi.NamedCredentialInput();
i.developerName = nc.developerName;
i.masterLabel = nc.masterLabel;
i.type = nc.type;
i.calloutUrl = nc.calloutUrl;
i.externalCredentials = new List<ConnectApi.ExternalCredentialInput>();
for (ConnectApi.ExternalCredential ec : nc.externalCredentials) {
    ConnectApi.ExternalCredentialInput e = new ConnectApi.ExternalCredentialInput();
    e.developerName = ec.developerName;
    i.externalCredentials.add(e);
}
ConnectApi.NamedCredentialCalloutOptionsInput o = new ConnectApi.NamedCredentialCalloutOptionsInput();
o.allowMergeFieldsInBody = false;
o.allowMergeFieldsInHeader = true;
o.generateAuthorizationHeader = false;
i.calloutOptions = o;
ConnectApi.NamedCredentials.updateNamedCredential('SFBackup_Azure', i);
System.debug('RESULT header formulas on for ' + nc.calloutUrl);
