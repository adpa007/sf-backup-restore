/**
 * Backs the Setup tab of the Backup Console: shows what's configured, saves the Azure connection
 * (named credential URL + function key) without anyone handling metadata, and tests the link.
 * Needs an admin who can manage named credentials.
 */
public with sharing class SFBackupSetupController {
    public static final String NAMED_CREDENTIAL = 'SFBackup_Azure';
    public static final String EXTERNAL_CREDENTIAL = 'SFBackup_Azure';
    public static final String PRINCIPAL = 'FunctionKey';
    public static final String PLACEHOLDER_HOST = 'REPLACE-WITH-FUNCTION-APP-HOST';
    public static final String DEPLOY_TO_AZURE_URL = 'https://portal.azure.com/#create/Microsoft.Template/uri/'
        + EncodingUtil.urlEncode('https://raw.githubusercontent.com/adpa007/sf-backup-restore/main/infra/azuredeploy.json', 'UTF-8');

    @TestVisible
    private static Connector connector = new ConnectApiConnector();

    // ------------------------------------------------------------------ status
    @AuraEnabled
    public static Map<String, Object> getStatus() {
        String url;
        try {
            url = connector.getCalloutUrl(NAMED_CREDENTIAL);
        } catch (Exception e) {
            url = null;
        }
        Boolean connected = String.isNotBlank(url) && !url.contains(PLACEHOLDER_HOST);
        return new Map<String, Object>{
            'myDomainUrl' => URL.getOrgDomainUrl().toExternalForm(),
            'userName' => UserInfo.getUserName(),
            'functionUrl' => connected ? url : null,
            'connected' => connected,
            'deployToAzureUrl' => DEPLOY_TO_AZURE_URL,
            'appManagerUrl' => '/lightning/setup/ManageExternalClientApplication/home',
            'namedCredentialUrl' => '/lightning/setup/NamedCredential/home'
        };
    }

    // ------------------------------------------------------------- connection
    @AuraEnabled
    public static Map<String, Object> saveConnection(String functionUrl, String functionKey) {
        String url = normalizeUrl(functionUrl);
        if (String.isBlank(functionKey) || functionKey.trim().length() < 20) {
            throw error('Paste the function key: Azure portal > your Function App > App keys > default.');
        }
        try {
            connector.setCalloutUrl(NAMED_CREDENTIAL, EXTERNAL_CREDENTIAL, url);
            connector.setKey(EXTERNAL_CREDENTIAL, PRINCIPAL, functionKey.trim());
        } catch (Exception e) {
            throw error('Could not save the connection: ' + e.getMessage()
                + ' You need permission to manage named credentials (for example, System Administrator).');
        }
        return getStatus();
    }

    @AuraEnabled
    public static Map<String, Object> testConnection() {
        Map<String, Object> result = new Map<String, Object>{ 'ok' => false };
        try {
            Object snapshots = SFBackupApi.send('GET', 'snapshots?limit=5', null);
            List<Object> runs = snapshots instanceof List<Object> ? (List<Object>) snapshots : new List<Object>();
            result.put('ok', true);
            result.put('backups', runs.size());
            result.put('message', runs.isEmpty()
                ? 'Connected. No backups yet: run the first one now.'
                : 'Connected. Latest backups are listed on the Backups tab.');
        } catch (Exception e) {
            result.put('message', explain(e.getMessage()));
        }
        return result;
    }

    // ---------------------------------------------------------------- helpers
    @TestVisible
    private static String normalizeUrl(String value) {
        String url = value == null ? '' : value.trim().removeEnd('/');
        if (url.startsWith('http://')) {
            url = 'https://' + url.removeStart('http://');
        } else if (!url.startsWith('https://')) {
            url = 'https://' + url;
        }
        if (!Pattern.matches('https://[A-Za-z0-9.-]+\\.azurewebsites\\.net', url)) {
            throw error('That doesn\'t look like a Function App URL. It should look like https://sfbackup-func-abc123.azurewebsites.net');
        }
        return url;
    }

    @TestVisible
    private static String explain(String message) {
        String m = message == null ? '' : message;
        if (m.contains('401') || m.contains('403')) {
            return 'Azure rejected the key. Copy the "default" key again from the Function App > App keys and save.';
        }
        if (m.contains('Unable to tunnel') || m.contains('Unauthorized endpoint') || m.contains('404')) {
            return 'Azure couldn\'t be reached at that address. Check the Function App URL and that the app is running.';
        }
        return 'The connection test failed: ' + m;
    }

    private static AuraHandledException error(String message) {
        AuraHandledException ex = new AuraHandledException(message);
        ex.setMessage(message);
        return ex;
    }

    // ----------------------------------------------------- Connect API seam
    public interface Connector {
        String getCalloutUrl(String namedCredential);
        void setCalloutUrl(String namedCredential, String externalCredential, String url);
        void setKey(String externalCredential, String principal, String key);
    }

    public class ConnectApiConnector implements Connector {
        public String getCalloutUrl(String namedCredential) {
            return ConnectApi.NamedCredentials.getNamedCredential(namedCredential).calloutUrl;
        }

        public void setCalloutUrl(String namedCredential, String externalCredential, String url) {
            ConnectApi.NamedCredential current = ConnectApi.NamedCredentials.getNamedCredential(namedCredential);
            ConnectApi.NamedCredentialInput input = new ConnectApi.NamedCredentialInput();
            input.developerName = namedCredential;
            input.masterLabel = current.masterLabel;
            input.type = ConnectApi.NamedCredentialType.SecuredEndpoint;
            input.calloutUrl = url;
            ConnectApi.ExternalCredentialInput ext = new ConnectApi.ExternalCredentialInput();
            ext.developerName = externalCredential;
            input.externalCredentials = new List<ConnectApi.ExternalCredentialInput>{ ext };
            ConnectApi.NamedCredentialCalloutOptionsInput options = new ConnectApi.NamedCredentialCalloutOptionsInput();
            options.allowMergeFieldsInBody = false;
            options.allowMergeFieldsInHeader = false;
            options.generateAuthorizationHeader = false;
            input.calloutOptions = options;
            ConnectApi.NamedCredentials.updateNamedCredential(namedCredential, input);
        }

        public void setKey(String externalCredential, String principal, String key) {
            ConnectApi.CredentialInput input = new ConnectApi.CredentialInput();
            input.externalCredential = externalCredential;
            input.principalName = principal;
            input.principalType = ConnectApi.CredentialPrincipalType.NamedPrincipal;
            input.authenticationProtocol = ConnectApi.CredentialAuthenticationProtocol.Custom;
            ConnectApi.CredentialValueInput value = new ConnectApi.CredentialValueInput();
            value.value = key;
            value.encrypted = true;
            input.credentials = new Map<String, ConnectApi.CredentialValueInput>{ 'Key' => value };
            try {
                ConnectApi.NamedCredentials.updateCredential(input);
            } catch (Exception notYetSet) {
                ConnectApi.NamedCredentials.createCredential(input);
            }
        }
    }
}
