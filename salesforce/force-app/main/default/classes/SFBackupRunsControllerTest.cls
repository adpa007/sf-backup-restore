@IsTest
private class SFBackupRunsControllerTest {

    private class ServiceMock implements HttpCalloutMock {
        Integer status;
        ServiceMock(Integer status) { this.status = status; }
        public HttpResponse respond(HttpRequest req) {
            HttpResponse res = new HttpResponse();
            res.setStatusCode(status);
            if (req.getEndpoint().contains('/objects')) {
                res.setBody('{"run_id":"R1","objects":[{"object":"Account","status":"ok","records":5}]}');
            } else if (req.getEndpoint().contains('/cancel')) {
                res.setBody(status >= 300 ? '{"error":"That backup isn\'t running"}' : '{"cancelRequested":true}');
            } else {
                res.setBody('{"nextRun":"2026-11-29T20:30:00+00:00","running":null}');
            }
            return res;
        }
    }

    private static void insertRuns() {
        Backup_Run__c ok = new Backup_Run__c(Run_Id__c = 'R1', Status__c = 'Completed', Type__c = 'Full',
            Started__c = Datetime.now().addHours(-2), Records__c = 100, Files_Copied__c = 3, Objects_Total__c = 2);
        Backup_Run__c bad = new Backup_Run__c(Run_Id__c = 'R2', Status__c = 'Partial', Type__c = 'Incremental',
            Started__c = Datetime.now().addHours(-1), Records__c = 5, Objects_Failed__c = 1);
        insert new List<Backup_Run__c>{ ok, bad };
        insert new Backup_Run_Object__c(Backup_Run__c = bad.Id, Object_Name__c = 'Lead', Error__c = 'boom');
    }

    @IsTest
    static void dashboardCombinesRunsAndService() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            insertRuns();
            Test.setMock(HttpCalloutMock.class, new ServiceMock(200));
            Test.startTest();
            Map<String, Object> d = SFBackupRunsController.getDashboard();
            Test.stopTest();
            Assert.areEqual(true, d.get('connected'));
            Assert.areEqual(1, d.get('problemsLast7Days'));
            Assert.areEqual(105L, d.get('recordsLast30Days'));
            Assert.areEqual(2, SFBackupRunsController.getRuns(10).size());
        }
    }

    @IsTest
    static void dashboardStillWorksWhenServiceIsDown() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            insertRuns();
            Test.setMock(HttpCalloutMock.class, new ServiceMock(500));
            Test.startTest();
            Map<String, Object> d = SFBackupRunsController.getDashboard();
            Test.stopTest();
            Assert.areEqual(false, d.get('connected'));
            Assert.isNotNull(d.get('serviceError'));
        }
    }

    @IsTest
    static void runDetailAndCancel() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            insertRuns();
            Test.setMock(HttpCalloutMock.class, new ServiceMock(200));
            Test.startTest();
            Map<String, Object> detail = SFBackupRunsController.getRunDetail('R2');
            SFBackupRunsController.cancelRun('R2');
            Test.stopTest();
            Backup_Run__c run = (Backup_Run__c) detail.get('run');
            Assert.areEqual(1, run.Failed_Objects__r.size());
            Assert.isNotNull(detail.get('live'));
        }
    }

    @IsTest
    static void cancelErrorsReachTheUser() {
        Test.setMock(HttpCalloutMock.class, new ServiceMock(409));
        try {
            SFBackupRunsController.cancelRun('R9');
            Assert.fail('expected an error');
        } catch (AuraHandledException e) {
            Assert.isTrue(e.getMessage().contains('running'));
        }
    }
}
