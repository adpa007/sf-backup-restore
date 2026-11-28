// Salesforce backup and restore: all Azure resources, deployed into one resource group.
//   az deployment group create -g <rg> -f infra/main.bicep -p infra/main.bicepparam
targetScope = 'resourceGroup'

@description('Short name used to build resource names (lowercase letters and digits, 3-10 characters).')
@minLength(3)
@maxLength(10)
param prefix string = 'sfbackup'

param location string = resourceGroup().location

@description('Your Salesforce My Domain URL, e.g. https://acme.my.salesforce.com (sandbox: https://acme--dev.sandbox.my.salesforce.com). In Salesforce: Setup > My Domain.')
param sfLoginUrl string

@description('Consumer key of the External Client App (Setup > External Client App Manager > your app > OAuth Settings).')
param sfClientId string

@secure()
@description('Consumer secret of the same app (client credentials flow). Stored only in Key Vault. Leave empty if you use a certificate (JWT) instead.')
param sfClientSecret string = ''

@description('JWT only: username of the integration user. Leave empty with the client credentials flow.')
param sfUsername string = ''

@secure()
@description('JWT only: PEM private key matching the certificate in the connected app. Leave empty with the client credentials flow.')
param sfPrivateKey string = ''

param sfApiVersion string = '64.0'

@description('How often the scheduler checks the Backup Policy in Salesforce (NCRONTAB). The policy sets the actual backup time.')
param backupSchedule string = '0 */15 * * * *'

@description('Days of backups to keep.')
param retentionDays int = 30

@description('Day of the week for the weekly full backup: 0 = Monday ... 6 = Sunday.')
@minValue(0)
@maxValue(6)
param fullBackupWeekday int = 6

@allowed(['blob', 'sharepoint'])
param target string = 'blob'

@description('SharePoint only: Entra tenant, app and drive. The app needs Graph Sites.Selected with write access to the site.')
param spTenantId string = ''
param spClientId string = ''
@secure()
param spClientSecret string = ''
param spDriveId string = ''
param spRootFolder string = 'SalesforceBackup'

@description('Monthly budget for this resource group in your billing currency. 0 skips the budget.')
param monthlyBudget int = 10

@description('Zip of the function app code. Leave the default to install the latest published version; empty skips code deployment.')
param packageUri string = 'https://raw.githubusercontent.com/adpa007/sf-backup-restore/main/dist/function-app.zip'

@description('Email address for budget alerts.')
param budgetEmail string = ''

@description('First day of the current month, yyyy-MM-01 (budgets must start on the 1st).')
param budgetStartDate string = utcNow('yyyy-MM-01')

var suffix = uniqueString(resourceGroup().id)
var storageName = toLower(take('${prefix}${suffix}', 24))
var appName = '${prefix}-func-${suffix}'
var kvName = take('${prefix}-kv-${suffix}', 24)
var deployContainer = 'app-package'
var backupContainer = 'backups'

// ---------------------------------------------------------------- storage
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageName
  location: location
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false // everything signs in with Entra ID (managed identity)
    supportsHttpsTrafficOnly: true
    accessTier: 'Hot'
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
  properties: {
    deleteRetentionPolicy: { enabled: true, days: 14 }
    containerDeleteRetentionPolicy: { enabled: true, days: 14 }
  }
}

resource backupsContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: backupContainer
}

resource packageContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: deployContainer
}

// Older backups move to the Cool tier after 30 days to cut storage cost.
resource lifecycle 'Microsoft.Storage/storageAccounts/managementPolicies@2023-05-01' = {
  parent: storage
  name: 'default'
  properties: {
    policy: {
      rules: [
        {
          name: 'cool-old-backups'
          enabled: true
          type: 'Lifecycle'
          definition: {
            filters: { blobTypes: ['blockBlob'], prefixMatch: ['${backupContainer}/data/', '${backupContainer}/files/'] }
            actions: { baseBlob: { tierToCool: { daysAfterModificationGreaterThan: 30 } } }
          }
        }
      ]
    }
  }
}

// -------------------------------------------------------------- monitoring
resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${prefix}-logs-${suffix}'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: 1 }
  }
}

resource insights 'Microsoft.Insights/components@2020-02-02' = {
  name: '${prefix}-ai-${suffix}'
  location: location
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: logs.id
  }
}

// --------------------------------------------------------------- key vault
resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: kvName
  location: location
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
  }
}

resource sfKeySecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = if (!empty(sfPrivateKey)) {
  parent: vault
  name: 'sf-private-key'
  properties: { value: sfPrivateKey }
}

resource sfClientSecretValue 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = if (!empty(sfClientSecret)) {
  parent: vault
  name: 'sf-client-secret'
  properties: { value: sfClientSecret }
}

resource spSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = if (!empty(spClientSecret)) {
  parent: vault
  name: 'sp-client-secret'
  properties: { value: spClientSecret }
}

// ------------------------------------------------------------ function app
resource plan 'Microsoft.Web/serverfarms@2024-04-01' = {
  name: '${prefix}-plan-${suffix}'
  location: location
  kind: 'functionapp'
  sku: { tier: 'FlexConsumption', name: 'FC1' }
  properties: { reserved: true }
}

resource app 'Microsoft.Web/sites@2024-04-01' = {
  name: appName
  location: location
  kind: 'functionapp,linux'
  identity: { type: 'SystemAssigned' }
  properties: {
    serverFarmId: plan.id
    httpsOnly: true
    siteConfig: {
      minTlsVersion: '1.2'
      appSettings: [
        { name: 'AzureWebJobsStorage__accountName', value: storage.name }
        { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: insights.properties.ConnectionString }
        { name: 'BACKUP_SCHEDULE', value: backupSchedule }
        { name: 'SF_LOGIN_URL', value: sfLoginUrl }
        { name: 'SF_CLIENT_ID', value: sfClientId }
        { name: 'SF_USERNAME', value: sfUsername }
        { name: 'SF_PRIVATE_KEY', value: '@Microsoft.KeyVault(VaultName=${vault.name};SecretName=sf-private-key)' }
        { name: 'SF_CLIENT_SECRET', value: '@Microsoft.KeyVault(VaultName=${vault.name};SecretName=sf-client-secret)' }
        { name: 'SF_API_VERSION', value: sfApiVersion }
        { name: 'SFB_TARGET', value: target }
        { name: 'SFB_BLOB_ACCOUNT_URL', value: storage.properties.primaryEndpoints.blob }
        { name: 'SFB_TABLE_ACCOUNT_URL', value: storage.properties.primaryEndpoints.table }
        { name: 'SFB_BLOB_CONTAINER', value: backupContainer }
        { name: 'SFB_RETENTION_DAYS', value: string(retentionDays) }
        { name: 'SFB_FULL_BACKUP_WEEKDAY', value: string(fullBackupWeekday) }
        { name: 'SP_TENANT_ID', value: spTenantId }
        { name: 'SP_CLIENT_ID', value: spClientId }
        { name: 'SP_CLIENT_SECRET', value: '@Microsoft.KeyVault(VaultName=${vault.name};SecretName=sp-client-secret)' }
        { name: 'SP_DRIVE_ID', value: spDriveId }
        { name: 'SP_ROOT_FOLDER', value: spRootFolder }
      ]
    }
    functionAppConfig: {
      deployment: {
        storage: {
          type: 'blobContainer'
          value: '${storage.properties.primaryEndpoints.blob}${deployContainer}'
          authentication: { type: 'SystemAssignedIdentity' }
        }
      }
      scaleAndConcurrency: { maximumInstanceCount: 40, instanceMemoryMB: 2048 }
      runtime: { name: 'python', version: '3.11' }
    }
  }
}

// ------------------------------------------------------ role assignments
var roles = {
  blobOwner: 'b7e6dc6d-f1e8-4753-8033-0f276bb0955b'
  queueContributor: '974c5e8b-45b9-4653-ba55-5f855dd0fb88'
  tableContributor: '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3'
  kvSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
}

resource storageRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for role in ['blobOwner', 'queueContributor', 'tableContributor']: {
  scope: storage
  name: guid(storage.id, app.id, roles[role])
  properties: {
    principalId: app.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles[role])
  }
}]

resource vaultRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: vault
  name: guid(vault.id, app.id, roles.kvSecretsUser)
  properties: {
    principalId: app.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.kvSecretsUser)
  }
}

// -------------------------------------------------------- code deployment
// Installs the app code from a zip (Flex Consumption "OneDeploy"); Azure installs the Python packages.
resource code 'Microsoft.Web/sites/extensions@2024-04-01' = if (!empty(packageUri)) {
  parent: app
  name: 'onedeploy'
  #disable-next-line BCP187
  properties: {
    packageUri: packageUri
    remoteBuild: true
  }
  dependsOn: [storageRoles, vaultRole, packageContainer]
}

// ------------------------------------------------------------------ budget
resource budget 'Microsoft.Consumption/budgets@2023-11-01' = if (monthlyBudget > 0 && !empty(budgetEmail)) {
  name: '${prefix}-monthly-budget'
  properties: {
    category: 'Cost'
    amount: monthlyBudget
    timeGrain: 'Monthly'
    timePeriod: { startDate: budgetStartDate }
    notifications: {
      actual80: { enabled: true, operator: 'GreaterThan', threshold: 80, contactEmails: [budgetEmail], thresholdType: 'Actual' }
      forecast100: { enabled: true, operator: 'GreaterThan', threshold: 100, contactEmails: [budgetEmail], thresholdType: 'Forecasted' }
    }
  }
}

output functionAppName string = app.name
output functionAppUrl string = 'https://${app.properties.defaultHostName}'
output storageAccountName string = storage.name
output keyVaultName string = vault.name
output appInsightsName string = insights.name
@description('Open this, copy the "default" key, and paste it into Salesforce: Backup Console > Setup.')
output functionKeysPage string = '${environment().portal}/#@${tenant().tenantId}/resource${app.id}/appkeys'
