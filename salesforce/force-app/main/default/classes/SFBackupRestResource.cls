/**
 * Endpoints the Azure service calls as the integration user:
 *   POST /services/apexrest/sfbackup/v1/bypass    {"enabled": true|false}
 *   POST /services/apexrest/sfbackup/v1/undelete  {"ids": ["001...", ...]}
 * Grant access to this class only through the SFBackup_Integration permission set.
 */
@RestResource(urlMapping='/sfbackup/v1/*')
global without sharing class SFBackupRestResource {

    @HttpPost
    global static void handle() {
        RestRequest req = RestContext.request;
        RestResponse res = RestContext.response;
        res.addHeader('Content-Type', 'application/json');
        String action = req.requestURI.substringAfterLast('/');
        Object result;
        try {
            Map<String, Object> body = req.requestBody == null || req.requestBody.size() == 0
                ? new Map<String, Object>()
                : (Map<String, Object>) JSON.deserializeUntyped(req.requestBody.toString());
            if (action == 'bypass') {
                result = setBypass(body.get('enabled') == true);
            } else if (action == 'undelete') {
                result = undeleteRecords((List<Object>) body.get('ids'));
            } else {
                res.statusCode = 404;
                result = new Map<String, Object>{ 'error' => 'Unknown action: ' + action };
            }
        } catch (Exception e) {
            res.statusCode = 400;
            result = new Map<String, Object>{ 'error' => e.getMessage() };
        }
        res.responseBody = Blob.valueOf(JSON.serialize(result));
    }

    /** Switches automation off for the calling (integration) user only, not for everyone. */
    public static Map<String, Object> setBypass(Boolean enabled) {
        SFBackup_Settings__c setting = SFBackup_Settings__c.getInstance(UserInfo.getUserId());
        if (setting == null || setting.SetupOwnerId != UserInfo.getUserId()) {
            setting = new SFBackup_Settings__c(SetupOwnerId = UserInfo.getUserId());
        }
        setting.Bypass_Automation__c = enabled;
        upsert setting;
        return new Map<String, Object>{ 'enabled' => enabled };
    }

    public static List<Map<String, Object>> undeleteRecords(List<Object> rawIds) {
        List<Id> ids = new List<Id>();
        for (Object o : rawIds == null ? new List<Object>() : rawIds) {
            ids.add(Id.valueOf(String.valueOf(o)));
        }
        List<Map<String, Object>> out = new List<Map<String, Object>>();
        if (ids.isEmpty()) {
            return out;
        }
        List<Database.UndeleteResult> results = Database.undelete(ids, false);
        for (Integer i = 0; i < results.size(); i++) {
            Database.UndeleteResult r = results[i];
            Map<String, Object> row = new Map<String, Object>{ 'id' => String.valueOf(ids[i]), 'success' => r.isSuccess() };
            if (!r.isSuccess()) {
                List<String> messages = new List<String>();
                for (Database.Error err : r.getErrors()) {
                    messages.add(err.getStatusCode() + ': ' + err.getMessage());
                }
                row.put('error', String.join(messages, '; '));
            }
            out.add(row);
        }
        return out;
    }
}
