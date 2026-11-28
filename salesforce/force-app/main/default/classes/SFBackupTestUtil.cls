/** Test helper: a System Administrator with the SF Backup permission sets, so user-mode code sees the new fields. */
@IsTest
public class SFBackupTestUtil {
    public static User adminUser() {
        Profile p = [SELECT Id FROM Profile WHERE PermissionsModifyAllData = true AND UserType = 'Standard' ORDER BY CreatedDate LIMIT 1];
        String unique = String.valueOf(Math.abs(Crypto.getRandomInteger()));
        User u = new User(
            Alias = 'sfbk' + unique.left(4), Email = 'sfbackup.test@example.com', EmailEncodingKey = 'UTF-8',
            LastName = 'Backup Test', LanguageLocaleKey = 'en_US', LocaleSidKey = 'en_US', ProfileId = p.Id,
            TimeZoneSidKey = 'Asia/Kolkata', Username = 'sfbackup.' + unique + '@example.com.test'
        );
        insert u;
        List<PermissionSetAssignment> assignments = new List<PermissionSetAssignment>();
        for (PermissionSet ps : [SELECT Id FROM PermissionSet WHERE Name IN ('SFBackup_Admin', 'SFBackup_Integration')]) {
            assignments.add(new PermissionSetAssignment(AssigneeId = u.Id, PermissionSetId = ps.Id));
        }
        insert assignments;
        return u;
    }
}
