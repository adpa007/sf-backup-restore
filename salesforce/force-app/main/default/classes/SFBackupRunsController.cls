/** Home dashboard and Backups screen: run history from Salesforce, live progress from the service. */
public with sharing class SFBackupRunsController {

    @AuraEnabled
    public static Map<String, Object> getDashboard() {
        List<Backup_Run__c> runs = recentRuns(30);
        Map<String, Object> out = new Map<String, Object>{ 'runs' => runs };
        Integer failed7 = 0;
        Long records30 = 0;
        Long files30 = 0;
        Datetime weekAgo = Datetime.now().addDays(-7);
        for (Backup_Run__c r : runs) {
            if ((r.Status__c == 'Failed' || r.Status__c == 'Partial') && r.Started__c >= weekAgo) {
                failed7++;
            }
            files30 += r.Files_Copied__c == null ? 0 : r.Files_Copied__c.longValue();
            records30 += r.Records__c == null ? 0 : r.Records__c.longValue();
        }
        out.put('problemsLast7Days', failed7);
        out.put('filesLast30Days', files30);
        out.put('recordsLast30Days', records30);
        try {
            out.put('service', SFBackupApi.send('GET', 'status', null));
            out.put('connected', true);
        } catch (Exception e) {
            out.put('connected', false);
            out.put('serviceError', e.getMessage());
        }
        return out;
    }

    @AuraEnabled
    public static List<Backup_Run__c> getRuns(Integer limitSize) {
        return recentRuns(limitSize == null ? 50 : Math.min(limitSize, 200));
    }

    @AuraEnabled
    public static Map<String, Object> getRunDetail(String runId) {
        List<Backup_Run__c> rows = [
            SELECT Id, Name, Run_Id__c, Type__c, Status__c, Started__c, Finished__c, Objects_Total__c, Objects_Done__c,
                   Objects_Failed__c, Records__c, Files_Copied__c, Files_Failed__c, Bytes_Written__c, Triggered_By__c,
                   Message__c, (SELECT Object_Name__c, Error__c FROM Failed_Objects__r ORDER BY Object_Name__c LIMIT 500)
            FROM Backup_Run__c
            WHERE Run_Id__c = :runId
            WITH USER_MODE
        ];
        Map<String, Object> out = new Map<String, Object>{ 'run' => rows.isEmpty() ? null : rows[0] };
        try {
            out.put('live', SFBackupApi.send('GET', 'runs/' + EncodingUtil.urlEncode(runId, 'UTF-8') + '/objects', null));
        } catch (Exception e) {
            out.put('liveError', e.getMessage());
        }
        return out;
    }

    @AuraEnabled
    public static void cancelRun(String runId) {
        try {
            SFBackupApi.send('POST', 'runs/' + EncodingUtil.urlEncode(runId, 'UTF-8') + '/cancel', null);
        } catch (Exception e) {
            AuraHandledException ex = new AuraHandledException(e.getMessage());
            ex.setMessage(e.getMessage());
            throw ex;
        }
    }

    private static List<Backup_Run__c> recentRuns(Integer n) {
        return [
            SELECT Id, Name, Run_Id__c, Type__c, Status__c, Started__c, Finished__c, Objects_Total__c, Objects_Done__c,
                   Objects_Failed__c, Records__c, Files_Copied__c, Files_Failed__c, Triggered_By__c, Message__c
            FROM Backup_Run__c
            WITH USER_MODE
            ORDER BY Started__c DESC NULLS LAST
            LIMIT :n
        ];
    }
}
