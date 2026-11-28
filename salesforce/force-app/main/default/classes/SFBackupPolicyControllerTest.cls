@IsTest
private class SFBackupPolicyControllerTest {

    private class ObjectsMock implements HttpCalloutMock {
        public HttpResponse respond(HttpRequest req) {
            HttpResponse res = new HttpResponse();
            res.setStatusCode(200);
            res.setBody('[{"name":"Account","label":"Account","defaultIncluded":true,"lastRecords":10},'
                + '{"name":"Lead","label":"Lead","defaultIncluded":true},'
                + '{"name":"AccountShare","label":"Account Share","defaultIncluded":false}]');
            return res;
        }
    }

    @IsTest
    static void defaultsThenSave() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            Backup_Policy__c p = SFBackupPolicyController.getPolicy();
            Assert.isNull(p.Id);
            Assert.areEqual('Daily', p.Schedule_Type__c);
            p.Retention_Days__c = 60;
            p.Notify_Emails__c = 'a@example.com, b@example.com';
            p = SFBackupPolicyController.savePolicy(p);
            Assert.isNotNull(p.Id);
            Assert.areEqual(60, p.Retention_Days__c);
        }
    }

    @IsTest
    static void validationMessages() {
        Backup_Policy__c p = new Backup_Policy__c(Schedule_Hour__c = 25);
        assertFails(p, 'Hour');
        assertFails(new Backup_Policy__c(Schedule_Minute__c = 70), 'Minute');
        assertFails(new Backup_Policy__c(Retention_Days__c = 0), 'Retention');
        assertFails(new Backup_Policy__c(Hourly_Interval__c = 30), 'hours');
        assertFails(new Backup_Policy__c(Notify_Emails__c = 'not-an-email'), 'email');
    }

    private static void assertFails(Backup_Policy__c p, String expected) {
        try {
            SFBackupPolicyController.validate(p);
            Assert.fail('expected a validation error');
        } catch (AuraHandledException e) {
            Assert.isTrue(e.getMessage().contains(expected), e.getMessage());
        }
    }

    @IsTest
    static void objectSelectionAllAndSelected() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            Test.setMock(HttpCalloutMock.class, new ObjectsMock());
            SFBackupPolicyController.saveObjects('All', new List<String>(), new List<String>{ 'Lead' });
            Test.startTest();
            Map<String, Boolean> included = new Map<String, Boolean>();
            for (Map<String, Object> o : SFBackupPolicyController.getObjects()) {
                included.put((String) o.get('name'), (Boolean) o.get('included'));
            }
            Test.stopTest();
            Assert.isTrue(included.get('Account'));
            Assert.isFalse(included.get('Lead'));          // excluded explicitly
            Assert.isFalse(included.get('AccountShare'));  // excluded by default

            SFBackupPolicyController.saveObjects('Selected', new List<String>{ 'Account' }, null);
            Assert.areEqual('Selected', SFBackupPolicyController.getPolicy().Object_Mode__c);
            Assert.areEqual(1, [SELECT COUNT() FROM Backup_Object__c WHERE Include__c = true]);
        }
    }

    @IsTest
    static void selectedModeNeedsObjects() {
        System.runAs(SFBackupTestUtil.adminUser()) {
            try {
                SFBackupPolicyController.saveObjects('Selected', new List<String>(), null);
                Assert.fail('expected an error');
            } catch (AuraHandledException e) {
                Assert.isTrue(e.getMessage().contains('at least one'));
            }
            try {
                SFBackupPolicyController.saveObjects('Some', null, null);
                Assert.fail('expected an error');
            } catch (AuraHandledException e) {
                Assert.isTrue(e.getMessage().contains('All objects'));
            }
        }
    }
}
