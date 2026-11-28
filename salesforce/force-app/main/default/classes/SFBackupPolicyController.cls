/** Policies screen: schedule, retention, files, notifications, and which objects to back up. */
public with sharing class SFBackupPolicyController {

    @AuraEnabled
    public static Backup_Policy__c getPolicy() {
        List<Backup_Policy__c> rows = [
            SELECT Id, Name, Active__c, Schedule_Type__c, Schedule_Hour__c, Schedule_Minute__c, Schedule_Days__c,
                   Hourly_Interval__c, Time_Zone__c, Full_Backup_Day__c, Retention_Days__c, Backup_Files__c,
                   Backup_Attachments__c, Object_Mode__c, Parallelism__c, Notify_Emails__c, Notify_On_Failure__c,
                   Notify_On_Partial__c, Notify_On_Success__c, LastModifiedDate, LastModifiedBy.Name
            FROM Backup_Policy__c
            WITH USER_MODE
            ORDER BY LastModifiedDate DESC
            LIMIT 1
        ];
        if (!rows.isEmpty()) {
            return rows[0];
        }
        // Not saved yet: the defaults the backup service uses until someone saves a policy.
        return new Backup_Policy__c(
            Name = 'Default', Active__c = true, Schedule_Type__c = 'Daily', Schedule_Hour__c = 2,
            Schedule_Minute__c = 0, Hourly_Interval__c = 4, Time_Zone__c = 'Asia/Kolkata',
            Full_Backup_Day__c = 'Sunday', Retention_Days__c = 30, Backup_Files__c = true,
            Backup_Attachments__c = true, Object_Mode__c = 'All', Parallelism__c = 12,
            Notify_Emails__c = UserInfo.getUserEmail(), Notify_On_Failure__c = true, Notify_On_Partial__c = true,
            Notify_On_Success__c = false
        );
    }

    @AuraEnabled
    public static Backup_Policy__c savePolicy(Backup_Policy__c policy) {
        validate(policy);
        upsert as user policy;
        return getPolicy();
    }

    /** Objects the service can back up, merged with the current selection. */
    @AuraEnabled
    public static List<Map<String, Object>> getObjects() {
        Backup_Policy__c policy = getPolicy();
        Map<String, Boolean> chosen = new Map<String, Boolean>();
        for (Backup_Object__c row : [SELECT Object_Name__c, Include__c FROM Backup_Object__c WITH USER_MODE]) {
            chosen.put(row.Object_Name__c, row.Include__c);
        }
        Boolean selectedMode = policy.Object_Mode__c == 'Selected';
        List<Map<String, Object>> out = new List<Map<String, Object>>();
        Object response;
        try {
            response = SFBackupApi.send('GET', 'objects', null);
        } catch (Exception e) {
            throw error('Could not load the object list from the backup service: ' + e.getMessage());
        }
        for (Object item : (List<Object>) response) {
            Map<String, Object> o = (Map<String, Object>) item;
            String name = (String) o.get('name');
            Boolean included;
            if (selectedMode) {
                included = chosen.get(name) == true;
            } else {
                included = chosen.containsKey(name) ? chosen.get(name) : (o.get('defaultIncluded') == true);
            }
            o.put('included', included);
            out.add(o);
        }
        return out;
    }

    /**
     * mode = 'All': back up everything except `excluded`; mode = 'Selected': only `included`.
     * Stores one Backup_Object__c row per listed object.
     */
    @AuraEnabled
    public static void saveObjects(String mode, List<String> included, List<String> excluded) {
        if (mode != 'All' && mode != 'Selected') {
            throw error('Choose "All objects" or "Only selected objects".');
        }
        if (mode == 'Selected' && (included == null || included.isEmpty())) {
            throw error('Select at least one object to back up.');
        }
        delete [SELECT Id FROM Backup_Object__c WITH USER_MODE];
        List<Backup_Object__c> rows = new List<Backup_Object__c>();
        if (mode == 'Selected') {
            for (String name : included) {
                rows.add(new Backup_Object__c(Object_Name__c = name, Include__c = true));
            }
        } else if (excluded != null) {
            for (String name : excluded) {
                rows.add(new Backup_Object__c(Object_Name__c = name, Include__c = false));
            }
        }
        insert as user rows;
        Backup_Policy__c policy = getPolicy();
        policy.Object_Mode__c = mode;
        upsert as user policy;
    }

    @TestVisible
    private static void validate(Backup_Policy__c p) {
        if (p.Schedule_Hour__c != null && (p.Schedule_Hour__c < 0 || p.Schedule_Hour__c > 23)) {
            throw error('Hour must be between 0 and 23.');
        }
        if (p.Schedule_Minute__c != null && (p.Schedule_Minute__c < 0 || p.Schedule_Minute__c > 59)) {
            throw error('Minute must be between 0 and 59.');
        }
        if (p.Retention_Days__c != null && (p.Retention_Days__c < 1 || p.Retention_Days__c > 3650)) {
            throw error('Retention must be between 1 and 3650 days.');
        }
        if (p.Hourly_Interval__c != null && (p.Hourly_Interval__c < 1 || p.Hourly_Interval__c > 12)) {
            throw error('Run every 1 to 12 hours.');
        }
        if (String.isNotBlank(p.Notify_Emails__c)) {
            for (String email : p.Notify_Emails__c.split('[,;\\s]+')) {
                if (String.isNotBlank(email) && !Pattern.matches('[^@\\s]+@[^@\\s]+\\.[^@\\s]+', email)) {
                    throw error('Not a valid email address: ' + email);
                }
            }
        }
    }

    private static AuraHandledException error(String message) {
        AuraHandledException ex = new AuraHandledException(message);
        ex.setMessage(message);
        return ex;
    }
}
