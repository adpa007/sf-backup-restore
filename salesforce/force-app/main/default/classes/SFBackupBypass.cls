/**
 * Use in triggers so restored records don't fire automation:
 *   if (SFBackupBypass.isActive()) return;
 * In flows, add an entry condition on {!$Setup.SFBackup_Settings__c.Bypass_Automation__c} = false.
 */
public with sharing class SFBackupBypass {
    public static Boolean isActive() {
        SFBackup_Settings__c setting = SFBackup_Settings__c.getInstance();
        return setting != null && setting.Bypass_Automation__c == true;
    }
}
