/**
 * Server side of the Backup Console LWC. Every method needs the SFBackup_Admin permission set.
 * Salesforce doesn't allow a callout after uncommitted DML, so creating a job and calling the
 * service are separate methods that the component calls one after the other.
 */
public with sharing class SFBackupConsoleController {

    // --------------------------------------------------------------- backups
    @AuraEnabled
    public static Object listSnapshots() {
        return call('GET', 'snapshots?limit=60', null);
    }

    @AuraEnabled
    public static Object getSnapshot(String snapshotId) {
        return call('GET', 'snapshots/' + EncodingUtil.urlEncode(snapshotId, 'UTF-8'), null);
    }

    @AuraEnabled
    public static Object startBackup(String backupType) {
        return call('POST', 'backups', new Map<String, Object>{ 'type' => backupType });
    }

    @AuraEnabled
    public static Object getInstance(String instanceId) {
        return call('GET', 'instances/' + EncodingUtil.urlEncode(instanceId, 'UTF-8'), null);
    }

    // --------------------------------------------------------------- restore
    @AuraEnabled
    public static Id createRestoreJob(String requestJson) {
        Map<String, Object> req = parse(requestJson);
        Restore_Job__c job = new Restore_Job__c(
            Status__c = 'Draft',
            Snapshot_Id__c = (String) req.get('snapshot'),
            Object_Name__c = (String) req.get('object'),
            Mode__c = (String) req.get('mode'),
            Request_JSON__c = requestJson,
            Requested_By__c = UserInfo.getUserId()
        );
        insert as user job;
        return job.Id;
    }

    @AuraEnabled
    public static Restore_Job__c startPreview(Id jobId) {
        Restore_Job__c job = loadJob(jobId);
        Map<String, Object> req = parse(job.Request_JSON__c);
        req.put('sfJobId', job.Id);
        Map<String, Object> res = (Map<String, Object>) call('POST', 'previews', req);
        job.Preview_Instance_Id__c = (String) res.get('previewId');
        job.Status__c = 'Previewing';
        update as user job;
        return job;
    }

    @AuraEnabled
    public static Object getPreview(Id jobId, Integer page, String status, String objectName) {
        Restore_Job__c job = loadJob(jobId);
        if (String.isBlank(job.Preview_Instance_Id__c)) {
            throw error('This job has no preview yet.');
        }
        String path = 'previews/' + job.Preview_Instance_Id__c + '?size=50&page=' + (page == null ? 1 : page);
        if (String.isNotBlank(status)) {
            path += '&status=' + EncodingUtil.urlEncode(status, 'UTF-8');
        }
        if (String.isNotBlank(objectName)) {
            path += '&object=' + EncodingUtil.urlEncode(objectName, 'UTF-8');
        }
        return call('GET', path, null);
    }

    @AuraEnabled
    public static Restore_Job__c startRestore(Id jobId) {
        Restore_Job__c job = loadJob(jobId);
        if (job.Status__c != 'Ready') {
            throw error('Run a preview and wait until it is ready before restoring.');
        }
        Map<String, Object> res = (Map<String, Object>) call('POST', 'restores', new Map<String, Object>{
            'previewId' => job.Preview_Instance_Id__c,
            'sfJobId' => job.Id
        });
        job.Restore_Instance_Id__c = (String) res.get('restoreId');
        job.Status__c = 'Queued';
        update as user job;
        return job;
    }

    @AuraEnabled
    public static void cancelRestore(Id jobId) {
        Restore_Job__c job = loadJob(jobId);
        if (String.isBlank(job.Restore_Instance_Id__c)) {
            throw error('This restore has not started.');
        }
        call('POST', 'instances/' + job.Restore_Instance_Id__c + '/cancel', null);
    }

    @AuraEnabled
    public static Restore_Job__c getJob(Id jobId) {
        return loadJob(jobId);
    }

    @AuraEnabled
    public static List<Restore_Job__c> recentJobs() {
        return [
            SELECT Id, Name, Status__c, Object_Name__c, Mode__c, Snapshot_Id__c, Progress__c,
                   Records_Total__c, Records_Processed__c, Records_Failed__c, Requested_By__r.Name,
                   CreatedDate, Completed__c
            FROM Restore_Job__c
            WITH USER_MODE
            ORDER BY CreatedDate DESC
            LIMIT 25
        ];
    }

    // ---------------------------------------------------- describe helpers
    @AuraEnabled
    public static List<Map<String, String>> getFields(String objectName) {
        List<Map<String, String>> out = new List<Map<String, String>>();
        for (Schema.SObjectField f : describe(objectName).fields.getMap().values()) {
            Schema.DescribeFieldResult d = f.getDescribe();
            String type = String.valueOf(d.getType()).toLowerCase();
            if (type == 'address' || type == 'location' || type == 'base64') {
                continue;
            }
            out.add(new Map<String, String>{ 'name' => d.getName(), 'label' => d.getLabel(), 'type' => type });
        }
        return out;
    }

    @AuraEnabled
    public static List<Map<String, String>> getChildRelationships(String objectName) {
        List<Map<String, String>> out = new List<Map<String, String>>();
        for (Schema.ChildRelationship rel : describe(objectName).getChildRelationships()) {
            Schema.DescribeSObjectResult child = rel.getChildSObject().getDescribe();
            if (rel.getRelationshipName() == null || !child.isCreateable() || !child.isQueryable()) {
                continue;
            }
            out.add(new Map<String, String>{
                'object' => child.getName(),
                'label' => child.getLabelPlural(),
                'field' => rel.getField().getDescribe().getName(),
                'relationship' => rel.getRelationshipName()
            });
        }
        return out;
    }

    // ------------------------------------------------------------- helpers
    private static Object call(String method, String path, Object body) {
        try {
            return SFBackupApi.send(method, path, body);
        } catch (Exception e) {
            AuraHandledException ex = new AuraHandledException(e.getMessage());
            ex.setMessage(e.getMessage());
            throw ex;
        }
    }

    /** AuraHandledException hides its message unless it is set explicitly. */
    private static AuraHandledException error(String message) {
        AuraHandledException ex = new AuraHandledException(message);
        ex.setMessage(message);
        return ex;
    }

    private static Map<String, Object> parse(String requestJson) {
        try {
            return (Map<String, Object>) JSON.deserializeUntyped(requestJson);
        } catch (Exception e) {
            throw error('The restore request is not valid JSON.');
        }
    }

    private static Schema.DescribeSObjectResult describe(String objectName) {
        Schema.SObjectType t = Schema.getGlobalDescribe().get(objectName);
        if (t == null) {
            throw error('Unknown object: ' + objectName);
        }
        return t.getDescribe();
    }

    private static Restore_Job__c loadJob(Id jobId) {
        List<Restore_Job__c> jobs = [
            SELECT Id, Name, Status__c, Snapshot_Id__c, Object_Name__c, Mode__c, Request_JSON__c, Summary_JSON__c,
                   Message__c, Preview_Instance_Id__c, Restore_Instance_Id__c, Records_Total__c,
                   Records_Processed__c, Records_Failed__c, Progress__c, Started__c, Completed__c, CreatedDate,
                   (SELECT ContentDocumentId, ContentDocument.Title FROM ContentDocumentLinks)
            FROM Restore_Job__c
            WHERE Id = :jobId
            WITH USER_MODE
        ];
        if (jobs.isEmpty()) {
            throw error('Restore job not found.');
        }
        return jobs[0];
    }
}
