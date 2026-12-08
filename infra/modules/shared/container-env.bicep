// Container Apps managed environment (08 §3.5); used for the tower, enclave and partner resource groups.
// The Log Analytics workspace lives in the tower resource group; its key is read here and never output.
// No environment joins a virtual network: that would create a public IP for outbound traffic (08 §3.10).

@description('Azure region.')
param location string

@description('Tags of every resource.')
param tags object

@description('Name of the managed environment.')
param name string

@description('Name of the tower Log Analytics workspace.')
param logAnalyticsWorkspaceName string

@description('Resource group of the Log Analytics workspace (the tower resource group).')
param logAnalyticsResourceGroupName string

resource workspace 'Microsoft.OperationalInsights/workspaces@2025-02-01' existing = {
  name: logAnalyticsWorkspaceName
  scope: resourceGroup(logAnalyticsResourceGroupName)
}

resource environment 'Microsoft.App/managedEnvironments@2025-01-01' = {
  name: name
  location: location
  tags: tags
  properties: {
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    zoneRedundant: false
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: workspace.properties.customerId
        sharedKey: workspace.listKeys().primarySharedKey
      }
    }
  }
}

output id string = environment.id
output name string = environment.name
@description('Default domain; public app URLs are https://<app>.<defaultDomain>, internal ones https://<app>.internal.<defaultDomain>.')
output defaultDomain string = environment.properties.defaultDomain
