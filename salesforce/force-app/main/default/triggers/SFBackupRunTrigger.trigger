trigger SFBackupRunTrigger on Backup_Run__c (after insert, after update) {
    SFBackupNotifier.handle(Trigger.new, Trigger.isUpdate ? Trigger.oldMap : null);
}
