@IsTest
private class SFBackupSetupControllerTest {

    private class FakeConnector implements SFBackupSetupController.Connector {
        public String url = 'https://REPLACE-WITH-FUNCTION-APP-HOST.azurewebsites.net';
        public String key;
        public Boolean fail = false;
        public String getCalloutUrl(String nc) { return url; }
        public void setCalloutUrl(String nc, String ec, String value) {
            if (fail) { throw new CalloutException('insufficient access'); }
            url = value;
        }
        public void setKey(String ec, String principal, String value) { key = value; }
    }

    private class Mock implements HttpCalloutMock {
        Integer status;
        String body;
        Mock(Integer status, String body) { this.status = status; this.body = body; }
        public HttpResponse respond(HttpRequest req) {
            HttpResponse res = new HttpResponse();
            res.setStatusCode(status);
            res.setBody(body);
            return res;
        }
    }

    @IsTest
    static void statusShowsNotConnectedUntilSaved() {
        FakeConnector fake = new FakeConnector();
        SFBackupSetupController.connector = fake;
        Map<String, Object> status = SFBackupSetupController.getStatus();
        Assert.areEqual(false, status.get('connected'));
        Assert.isTrue(((String) status.get('deployToAzureUrl')).startsWith('https://portal.azure.com/'));

        status = SFBackupSetupController.saveConnection('sfbackup-func-abc.azurewebsites.net/', 'k'.repeat(40));
        Assert.areEqual(true, status.get('connected'));
        Assert.areEqual('https://sfbackup-func-abc.azurewebsites.net', fake.url);
        Assert.areEqual('k'.repeat(40), fake.key);
    }

    @IsTest
    static void badInputIsExplained() {
        SFBackupSetupController.connector = new FakeConnector();
        try {
            SFBackupSetupController.saveConnection('https://example.com', 'k'.repeat(40));
            Assert.fail('expected an error');
        } catch (AuraHandledException e) {
            Assert.isTrue(e.getMessage().contains('Function App URL'));
        }
        try {
            SFBackupSetupController.saveConnection('https://a.azurewebsites.net', 'short');
            Assert.fail('expected an error');
        } catch (AuraHandledException e) {
            Assert.isTrue(e.getMessage().contains('function key'));
        }
        FakeConnector failing = new FakeConnector();
        failing.fail = true;
        SFBackupSetupController.connector = failing;
        try {
            SFBackupSetupController.saveConnection('https://a.azurewebsites.net', 'k'.repeat(40));
            Assert.fail('expected an error');
        } catch (AuraHandledException e) {
            Assert.isTrue(e.getMessage().contains('named credentials'));
        }
    }

    @IsTest
    static void testConnectionReportsSuccessAndFailure() {
        Test.setMock(HttpCalloutMock.class, new Mock(200, '[]'));
        Map<String, Object> ok = SFBackupSetupController.testConnection();
        Assert.areEqual(true, ok.get('ok'));

        Test.setMock(HttpCalloutMock.class, new Mock(401, '{"error":"unauthorized"}'));
        Map<String, Object> bad = SFBackupSetupController.testConnection();
        Assert.areEqual(false, bad.get('ok'));
        Assert.isTrue(((String) bad.get('message')).contains('key'));
    }

    @IsTest
    static void explainCoversCommonFailures() {
        Assert.isTrue(SFBackupSetupController.explain('Unable to tunnel through proxy').contains('reached'));
        Assert.isTrue(SFBackupSetupController.explain('boom').contains('boom'));
    }
}
