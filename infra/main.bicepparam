using 'main.bicep'

// Fill these in, then deploy:
//   az deployment group create -g rg-sfbackup -f infra/main.bicep -p infra/main.bicepparam
param prefix = 'sfbackup'
param sfLoginUrl = 'https://<your-domain>.my.salesforce.com'
param sfClientId = '<connected app consumer key>'
param sfUsername = '<integration user username>'
param target = 'blob'
param retentionDays = 30
param monthlyBudget = 10
param budgetEmail = '<your email for budget alerts>'
// The private key is set separately so it never sits in this file:
//   az keyvault secret set --vault-name <keyVaultName> -n sf-private-key -f server.key
