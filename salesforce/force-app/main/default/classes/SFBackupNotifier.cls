/**
 * Sends email and bell notifications when a backup run finishes, as the policy asks.
 * Runs from the Backup_Run__c trigger; a notification problem never blocks the run update.
 */
public without sharing class SFBackupNotifier {
    private static final Set<String> FINAL_STATES = new Set<String>{ 'Completed', 'Partial', 'Failed', 'Cancelled' };

    public static void handle(List<Backup_Run__c> runs, Map<Id, Backup_Run__c> oldMap) {
        List<Backup_Run__c> finished = new List<Backup_Run__c>();
        for (Backup_Run__c r : runs) {
            Backup_Run__c old = oldMap == null ? null : oldMap.get(r.Id);
            Boolean changed = old == null || old.Status__c != r.Status__c;
            if (changed && FINAL_STATES.contains(r.Status__c)) {
                finished.add(r);
            }
        }
        if (finished.isEmpty()) {
            return;
        }
        List<Backup_Policy__c> policies = [
            SELECT Notify_Emails__c, Notify_On_Failure__c, Notify_On_Partial__c, Notify_On_Success__c
            FROM Backup_Policy__c ORDER BY LastModifiedDate DESC LIMIT 1
        ];
        Backup_Policy__c policy = policies.isEmpty()
            ? new Backup_Policy__c(Notify_On_Failure__c = true, Notify_On_Partial__c = true, Notify_On_Success__c = false)
            : policies[0];
        for (Backup_Run__c r : finished) {
            if (shouldNotify(policy, r.Status__c)) {
                try {
                    notify(policy, r);
                } catch (Exception e) {
                    System.debug(LoggingLevel.WARN, 'SF Backup notification failed: ' + e.getMessage());
                }
            }
        }
    }

    @TestVisible
    private static Boolean shouldNotify(Backup_Policy__c p, String status) {
        return (status == 'Failed' && p.Notify_On_Failure__c == true)
            || (status == 'Partial' && p.Notify_On_Partial__c == true)
            || (status == 'Completed' && p.Notify_On_Success__c == true);
    }

    @TestVisible
    private static String subject(Backup_Run__c r) {
        Map<String, String> words = new Map<String, String>{
            'Failed' => 'failed', 'Partial' => 'finished with errors', 'Completed' => 'completed', 'Cancelled' => 'was cancelled'
        };
        Integer failed = r.Objects_Failed__c == null ? 0 : r.Objects_Failed__c.intValue();
        return 'Salesforce backup ' + words.get(r.Status__c) + ' (' + (r.Type__c == null ? '' : r.Type__c + ', ')
            + failed + (failed == 1 ? ' object failed)' : ' objects failed)');
    }

    private static void notify(Backup_Policy__c policy, Backup_Run__c r) {
        String body = subject(r) + '\n\n' + (r.Message__c == null ? '' : r.Message__c)
            + '\n\nOpen it in Salesforce: ' + System.URL.getOrgDomainUrl().toExternalForm() + '/' + r.Id;

        List<String> emails = new List<String>();
        if (String.isNotBlank(policy.Notify_Emails__c)) {
            for (String e : policy.Notify_Emails__c.split('[,;\\s]+')) {
                if (String.isNotBlank(e)) {
                    emails.add(e.trim());
                }
            }
        }
        if (!emails.isEmpty()) {
            try {  // sandboxes often have email deliverability off; the bell notification still goes out
                Messaging.SingleEmailMessage mail = new Messaging.SingleEmailMessage();
                mail.setToAddresses(emails);
                mail.setSubject(subject(r));
                mail.setPlainTextBody(body);
                mail.setSaveAsActivity(false);
                Messaging.sendEmail(new List<Messaging.SingleEmailMessage>{ mail }, false);
            } catch (Exception e) {
                System.debug(LoggingLevel.WARN, 'SF Backup email not sent: ' + e.getMessage());
            }
        }

        List<CustomNotificationType> types = [SELECT Id FROM CustomNotificationType WHERE DeveloperName = 'SFBackup_Alert' LIMIT 1];
        Set<String> recipients = new Set<String>();
        for (PermissionSetAssignment a : [
            SELECT AssigneeId FROM PermissionSetAssignment
            WHERE PermissionSet.Name = 'SFBackup_Admin' AND Assignee.IsActive = true LIMIT 500
        ]) {
            recipients.add(a.AssigneeId);
        }
        if (!types.isEmpty() && !recipients.isEmpty()) {
            Messaging.CustomNotification bell = new Messaging.CustomNotification();
            bell.setNotificationTypeId(types[0].Id);
            bell.setTitle(subject(r));
            bell.setBody(r.Message__c == null ? 'Open the run for details.' : r.Message__c.abbreviate(700));
            bell.setTargetId(r.Id);
            bell.send(recipients);
        }
    }
}
