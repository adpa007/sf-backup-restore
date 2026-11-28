@IsTest
private class SFBackupRestResourceTest {

    private static void post(String action, Map<String, Object> body) {
        RestRequest req = new RestRequest();
        req.requestURI = '/services/apexrest/sfbackup/v1/' + action;
        req.httpMethod = 'POST';
        req.requestBody = Blob.valueOf(JSON.serialize(body));
        RestContext.request = req;
        RestContext.response = new RestResponse();
        SFBackupRestResource.handle();
    }

    @IsTest
    static void bypassIsSetForTheCallerOnly() {
        post('bypass', new Map<String, Object>{ 'enabled' => true });
        Assert.isTrue(SFBackupBypass.isActive());
        Assert.isFalse(SFBackup_Settings__c.getOrgDefaults().Bypass_Automation__c == true);
        post('bypass', new Map<String, Object>{ 'enabled' => false });
        Assert.isFalse(SFBackupBypass.isActive());
    }

    @IsTest
    static void undeleteReturnsPerRecordResults() {
        // Uses the package's own object, so org-specific rules on standard objects can't interfere.
        Restore_Job__c acc = new Restore_Job__c(Object_Name__c = 'Account');
        insert acc;
        delete acc;
        post('undelete', new Map<String, Object>{ 'ids' => new List<String>{ acc.Id } });
        List<Object> results = (List<Object>) JSON.deserializeUntyped(RestContext.response.responseBody.toString());
        Map<String, Object> first = (Map<String, Object>) results[0];
        Assert.areEqual(true, first.get('success'));
        Assert.areEqual(1, [SELECT COUNT() FROM Restore_Job__c WHERE Id = :acc.Id]);

        // undeleting a record that isn't deleted reports an error instead of failing the batch
        post('undelete', new Map<String, Object>{ 'ids' => new List<String>{ acc.Id } });
        results = (List<Object>) JSON.deserializeUntyped(RestContext.response.responseBody.toString());
        Assert.areEqual(false, ((Map<String, Object>) results[0]).get('success'));
    }

    @IsTest
    static void unknownActionAndBadBody() {
        post('nope', new Map<String, Object>());
        Assert.areEqual(404, RestContext.response.statusCode);

        RestRequest req = new RestRequest();
        req.requestURI = '/services/apexrest/sfbackup/v1/undelete';
        req.requestBody = Blob.valueOf('{"ids":["not-an-id"]}');
        RestContext.request = req;
        RestContext.response = new RestResponse();
        SFBackupRestResource.handle();
        Assert.areEqual(400, RestContext.response.statusCode);
    }
}
