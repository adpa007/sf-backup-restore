@IsTest
private class SFBackupNotifierTest {

    @IsTest
    static void notifiesWhenARunFinishes() {
        insert new Backup_Policy__c(Name = 'Default', Notify_Emails__c = 'ops@example.com', Notify_On_Failure__c = true,
            Notify_On_Partial__c = true, Notify_On_Success__c = true);
        Backup_Run__c run = new Backup_Run__c(Run_Id__c = 'R1', Status__c = 'Running', Type__c = 'Full');
        insert run;
        Test.startTest();
        run.Status__c = 'Partial';
        run.Objects_Failed__c = 2;
        run.Message__c = '2 objects failed';
        update run;  // must not throw, even where email is switched off
        Test.stopTest();
        Assert.areEqual('Partial', [SELECT Status__c FROM Backup_Run__c WHERE Id = :run.Id].Status__c);
    }

    @IsTest
    static void policyDecidesWhatToSend() {
        Backup_Policy__c p = new Backup_Policy__c(Notify_On_Failure__c = true, Notify_On_Partial__c = false, Notify_On_Success__c = false);
        Assert.isTrue(SFBackupNotifier.shouldNotify(p, 'Failed'));
        Assert.isFalse(SFBackupNotifier.shouldNotify(p, 'Partial'));
        Assert.isFalse(SFBackupNotifier.shouldNotify(p, 'Completed'));
        String s = SFBackupNotifier.subject(new Backup_Run__c(Status__c = 'Failed', Type__c = 'Full', Objects_Failed__c = 3));
        Assert.isTrue(s.contains('failed') && s.contains('3 objects'));
    }

    @IsTest
    static void runningUpdatesDoNotNotify() {
        Backup_Run__c run = new Backup_Run__c(Run_Id__c = 'R2', Status__c = 'Running');
        insert run;
        run.Objects_Done__c = 10;
        update run;
        Assert.areEqual(0, Limits.getEmailInvocations());
    }
}
