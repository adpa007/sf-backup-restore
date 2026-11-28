@IsTest
private class SFBackupConsoleControllerTest {

    private class ServiceMock implements HttpCalloutMock {
        public List<String> calls = new List<String>();
        public HttpResponse respond(HttpRequest req) {
            calls.add(req.getMethod() + ' ' + req.getEndpoint());
            HttpResponse res = new HttpResponse();
            res.setHeader('Content-Type', 'application/json');
            String ep = req.getEndpoint();
            if (ep.contains('/fail')) {
                res.setStatusCode(500);
                res.setBody('{"error":"boom"}');
            } else if (ep.contains('previews?') || ep.contains('previews/')) {
                res.setStatusCode(200);
                res.setBody('{"status":"Ready","page":{"total":0,"rows":[]}}');
            } else if (ep.endsWith('previews')) {
                res.setStatusCode(202);
                res.setBody('{"previewId":"preview-123"}');
            } else if (ep.endsWith('restores')) {
                res.setStatusCode(202);
                res.setBody('{"restoreId":"restore-preview-123"}');
            } else if (ep.contains('snapshots')) {
                res.setStatusCode(200);
                res.setBody('[{"id":"20261128T202800Z","status":"Completed"}]');
            } else {
                res.setStatusCode(202);
                res.setBody('{"instanceId":"abc"}');
            }
            return res;
        }
    }

    private static String request() {
        return JSON.serialize(new Map<String, Object>{
            'snapshot' => '20261128T202800Z', 'object' => 'Account', 'mode' => 'restore_deleted',
            'filter' => new Map<String, Object>{ 'ids' => new List<String>() }
        });
    }

    // Salesforce allows no callout after uncommitted DML, so each test inserts its data before
    // Test.startTest() and makes its callouts inside it, the same order the component uses.
    private static Restore_Job__c insertJob(String status, String previewId, String restoreId) {
        Restore_Job__c job = new Restore_Job__c(Status__c = status, Request_JSON__c = request(),
            Object_Name__c = 'Account', Mode__c = 'restore_deleted', Snapshot_Id__c = '20261128T202800Z',
            Preview_Instance_Id__c = previewId, Restore_Instance_Id__c = restoreId);
        insert job;
        return job;
    }

    @IsTest
    static void startPreviewSendsTheJobId() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            ServiceMock mock = new ServiceMock();
            Test.setMock(HttpCalloutMock.class, mock);
            Id jobId = SFBackupConsoleController.createRestoreJob(request());
            Test.startTest();
            Restore_Job__c job = SFBackupConsoleController.startPreview(jobId);
            Test.stopTest();
            Assert.areEqual('preview-123', job.Preview_Instance_Id__c);
            Assert.areEqual('Previewing', job.Status__c);
            Assert.isTrue(mock.calls[0].startsWith('POST callout:SFBackup_Azure/api/previews'));
        }
    }

    @IsTest
    static void getPreviewPassesFilters() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            ServiceMock mock = new ServiceMock();
            Test.setMock(HttpCalloutMock.class, mock);
            Restore_Job__c job = insertJob('Ready', 'preview-123', null);
            Test.startTest();
            Object page = SFBackupConsoleController.getPreview(job.Id, 2, 'missing', 'Account');
            Test.stopTest();
            Assert.isNotNull(page);
            Assert.isTrue(mock.calls[0].contains('page=2') && mock.calls[0].contains('status=missing'));
        }
    }

    @IsTest
    static void startRestoreQueuesTheJob() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            Test.setMock(HttpCalloutMock.class, new ServiceMock());
            Restore_Job__c job = insertJob('Ready', 'preview-123', null);
            Test.startTest();
            job = SFBackupConsoleController.startRestore(job.Id);
            Test.stopTest();
            Assert.areEqual('Queued', job.Status__c);
            Assert.areEqual('restore-preview-123', job.Restore_Instance_Id__c);
            Assert.areEqual(1, SFBackupConsoleController.recentJobs().size());
            Assert.areEqual(job.Id, SFBackupConsoleController.getJob(job.Id).Id);
        }
    }

    @IsTest
    static void cancelCallsTheService() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            ServiceMock mock = new ServiceMock();
            Test.setMock(HttpCalloutMock.class, mock);
            Restore_Job__c job = insertJob('Running', 'preview-123', 'restore-preview-123');
            Test.startTest();
            SFBackupConsoleController.cancelRestore(job.Id);
            Test.stopTest();
            Assert.isTrue(mock.calls[0].endsWith('/cancel'));
        }
    }

    @IsTest
    static void restoreNeedsReadyPreview() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            Test.setMock(HttpCalloutMock.class, new ServiceMock());
            Id jobId = SFBackupConsoleController.createRestoreJob(request());
            try {
                SFBackupConsoleController.startRestore(jobId);
                Assert.fail('Expected an exception');
            } catch (AuraHandledException e) {
                Assert.isTrue(e.getMessage().contains('preview'));
            }
        }
    }

    @IsTest
    static void backupsAndDescribe() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            Test.setMock(HttpCalloutMock.class, new ServiceMock());
            Test.startTest();
            Assert.isNotNull(SFBackupConsoleController.listSnapshots());
            Assert.isNotNull(SFBackupConsoleController.getSnapshot('20261128T202800Z'));
            Assert.isNotNull(SFBackupConsoleController.startBackup('FULL'));
            Assert.isNotNull(SFBackupConsoleController.getInstance('abc'));
            Test.stopTest();
            Assert.isFalse(SFBackupConsoleController.getFields('Account').isEmpty());
            Assert.isFalse(SFBackupConsoleController.getChildRelationships('Account').isEmpty());
        }
    }

    @IsTest
    static void serviceErrorsReachTheUser() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            Test.setMock(HttpCalloutMock.class, new ServiceMock());
            Test.startTest(); // starts a fresh transaction after the test user was created
            try {
                SFBackupApi.send('GET', 'fail', null);
                Assert.fail('Expected an exception');
            } catch (SFBackupApi.ApiException e) {
                Assert.isTrue(e.getMessage().contains('boom'));
            }
        }
    }

    @IsTest
    static void badInputIsRejected() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            try {
                SFBackupConsoleController.createRestoreJob('not json');
                Assert.fail('Expected an exception');
            } catch (AuraHandledException e) {
                Assert.isNotNull(e.getMessage());
            }
            try {
                SFBackupConsoleController.getFields('No_Such_Object__c');
                Assert.fail('Expected an exception');
            } catch (AuraHandledException e) {
                Assert.isNotNull(e.getMessage());
            }
        }
    }
}
