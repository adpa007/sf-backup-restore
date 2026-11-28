/**
 * Calls the Azure backup service through the SFBackup_Azure named credential.
 * The function key is held by the external credential, never in code.
 */
public with sharing class SFBackupApi {
    public static final String ENDPOINT = 'callout:SFBackup_Azure/api/';

    public class ApiException extends Exception {}

    public static Object send(String method, String path, Object body) {
        HttpRequest req = new HttpRequest();
        req.setEndpoint(ENDPOINT + path);
        req.setMethod(method);
        req.setTimeout(60000);
        req.setHeader('Content-Type', 'application/json');
        req.setHeader('Accept', 'application/json');
        if (body != null) {
            req.setBody(JSON.serialize(body));
        }
        HttpResponse res = new Http().send(req);
        String text = res.getBody();
        if (res.getStatusCode() >= 300) {
            throw new ApiException('Backup service returned ' + res.getStatusCode() + ': ' + errorText(text));
        }
        return String.isBlank(text) ? null : JSON.deserializeUntyped(text);
    }

    private static String errorText(String text) {
        try {
            Map<String, Object> body = (Map<String, Object>) JSON.deserializeUntyped(text);
            if (body.containsKey('error')) {
                return String.valueOf(body.get('error'));
            }
        } catch (Exception e) {
            // not JSON; fall through to the raw text
        }
        return String.isBlank(text) ? 'no details' : text.abbreviate(500);
    }
}
