# Setup

You need: an Azure subscription, a Salesforce org (a free Developer Edition is fine to start), and on your machine the [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli), [Azure Functions Core Tools v4](https://learn.microsoft.com/azure/azure-functions/functions-run-local), the [Salesforce CLI](https://developer.salesforce.com/tools/salesforcecli), Python 3.11 and OpenSSL.

## 1. Salesforce: integration user and connected app

**1.1 Create a certificate.** The private key stays with you and goes into Key Vault. The certificate goes to Salesforce.

```bash
openssl req -x509 -newkey rsa:2048 -nodes -keyout server.key -out server.crt -days 730 -subj "/CN=sfbackup"
```

**1.2 Set up the integration user.** The Azure service signs in as this user.

- Developer Edition: you can use your own System Administrator user while you try it out.
- Production: create a dedicated user. A Salesforce Integration licence with the *Minimum Access – API Only Integrations* profile works well. Give it a permission set with **API Enabled**, **View All Data**, **Query All Files** and, for restores, **Modify All Data**.

**1.3 Create the connected app.** Use Setup → App Manager → *New External Client App* (or *New Connected App* if your org still offers it).

- Enable OAuth and set the callback URL to `http://localhost:1717/OauthRedirect`.
- Turn on *Use digital signatures* (JWT bearer flow) and upload `server.crt`.
- OAuth scopes: *Manage user data via APIs (api)* and *Perform requests at any time (refresh_token, offline_access)*.
- Policies: set *Permitted users* to *Admin approved users are pre-authorized*, then add the integration user's profile or permission set.
- Copy the **consumer key**.

Check that the sign-in works before going further:

```bash
sf org login jwt --client-id <consumer key> --username <integration user> --jwt-key-file server.key \
  --instance-url https://login.salesforce.com --alias sfbackup
```

## 2. Azure: deploy the infrastructure

```bash
az login
az group create -n rg-sfbackup -l centralindia
```

Edit `infra/main.bicepparam` (consumer key, username, budget email), then:

```bash
az deployment group create -g rg-sfbackup -f infra/main.bicep -p infra/main.bicepparam --query properties.outputs
```

Note the outputs: `functionAppName`, `functionAppUrl` and `keyVaultName`.

**Store the private key.** The vault uses RBAC, so give yourself the right to write secrets first:

```bash
VAULT_ID=$(az keyvault show -n <keyVaultName> --query id -o tsv)
az role assignment create --role "Key Vault Secrets Officer" --assignee $(az ad signed-in-user show --query id -o tsv) --scope $VAULT_ID
az keyvault secret set --vault-name <keyVaultName> -n sf-private-key -f server.key
```

Then delete `server.key` from your machine, or keep it somewhere safe. It's the only credential for the integration user.

## 3. Publish the Function App

```bash
cd backend
func azure functionapp publish <functionAppName> --python
```

Check it's up: `curl <functionAppUrl>/api/health` should return `{"status": "ok"}`.

Get the key the Salesforce console will use:

```bash
az functionapp keys list -g rg-sfbackup -n <functionAppName> --query functionKeys.default -o tsv
```

## 4. Salesforce: deploy the Backup Console

```bash
cd salesforce
sf project deploy start --source-dir force-app --target-org sfbackup --test-level RunLocalTests
```

Then in Setup:

1. **Named Credentials → SFBackup Azure**: set the URL to your `functionAppUrl` (for example `https://sfbackup-func-abc123.azurewebsites.net`).
2. **Named Credentials → External Credentials → SFBackup Azure → Principals → FunctionKey**: add an authentication parameter named `Key` with the function key as its value.
3. **Permission sets**: assign **SF Backup Admin** to the people who restore data, and **SF Backup Integration** to the integration user.

If the external credential metadata doesn't deploy in your org, create it by hand instead. Use the *Custom* authentication protocol, a named principal `FunctionKey` with parameter `Key`, and a custom header `x-functions-key` whose value is `{!$Credential.SFBackup_Azure.Key}`.

## 5. First backup and a test restore

1. Open the **Backup Console** tab and choose **Run backup now → Full**. In a Developer Edition org it finishes within a few minutes. Refresh until it shows *Completed*.
2. Create a test Account with two Contacts and a file attached. Run another backup (incremental).
3. Delete the Account, then empty the recycle bin.
4. Go to **Restore**: choose the backup, *Account*, a condition such as *Name equals Test*, tick *Contacts*, keep *Restore files* on, then click **Preview**. You should see 1 Account and 2 Contacts marked *Gone*.
5. Click **Start restore**. The Account comes back with a new Id, and its Contacts and file are re-linked to it.

## 6. Make automation ignore restores (recommended)

During a restore, the service switches `SFBackup_Settings__c.Bypass_Automation__c` on for the integration user only. Respect it so restored records don't send emails or re-run business logic:

- **Apex triggers:** `if (SFBackupBypass.isActive()) return;`
- **Flows:** add the entry condition `{!$Setup.SFBackup_Settings__c.Bypass_Automation__c}` *Equals* `false`.
- **Validation rules:** add `&& NOT($Setup.SFBackup_Settings__c.Bypass_Automation__c)`.

## 7. GitHub Actions (optional)

| Workflow | What it needs |
|---|---|
| `ci.yml` | nothing |
| `deploy-azure.yml` | secrets `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`; variable `AZURE_RESOURCE_GROUP` |
| `deploy-salesforce.yml`, `metadata-backup.yml` | secrets `SF_CLIENT_ID`, `SF_USERNAME`, `SF_JWT_KEY` (contents of `server.key`); variable `SF_LOGIN_URL` |

For the Azure secrets, create an Entra app with a federated credential for this repository, so no password is stored in GitHub:

```bash
APP_ID=$(az ad app create --display-name sfbackup-github --query appId -o tsv)
az ad sp create --id $APP_ID
az ad app federated-credential create --id $APP_ID --parameters '{
  "name": "github-main", "issuer": "https://token.actions.githubusercontent.com",
  "subject": "repo:<you>/<repo>:environment:production", "audiences": ["api://AzureADTokenExchange"]}'
az role assignment create --role Contributor --assignee $APP_ID --scope $(az group show -n rg-sfbackup --query id -o tsv)
```

## Using SharePoint instead of Blob Storage

Set `target = 'sharepoint'` with `spTenantId`, `spClientId`, `spClientSecret` and `spDriveId`. The Entra app needs the Microsoft Graph application permission **Sites.Selected**, admin consent, and *write* access granted to the one site:

```http
POST https://graph.microsoft.com/v1.0/sites/{site-id}/permissions
{ "roles": ["write"], "grantedToIdentities": [{ "application": { "id": "<app id>", "displayName": "sfbackup" } }] }
```

The drive id is the document library: `GET https://graph.microsoft.com/v1.0/sites/{site-id}/drives`.
