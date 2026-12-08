// Partner resource group composition (08 §3.9): identity, Container Apps environment, the mock partner
// app (three A2A personas) and its Easy Auth configuration. Only API Management (id-apim) may call it.
import { envVar, identityInfo, roles } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Name of the tower resource group (registry and Log Analytics workspace).')
param towerResourceGroupName string

@description('Name of the tower Log Analytics workspace.')
param logAnalyticsWorkspaceName string

@description('Name of the tower container registry.')
param registryName string

@description('Login server of the tower container registry.')
param registryServer string

@description('True when ca-partners exists already (SERVICE_PARTNERS_RESOURCE_EXISTS).')
param partnersExists bool

@description('Client ID of shipyard-partners (Easy Auth registration).')
param partnersClientId string

@description('Identifier URI of shipyard-partners (Easy Auth audience).')
param partnersAppIdUri string

@description('Client ID of id-apim, the only application allowed to call the partner app.')
param apimClientId string

@description('Application Insights connection string (an identifier, not a credential).')
param appInsightsConnectionString string

var appName = 'ca-partners-${resourceToken}'

resource partnersIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = {
  name: 'id-partners-${resourceToken}'
  location: location
  tags: tags
}

var partners identityInfo = {
  id: partnersIdentity.id
  name: partnersIdentity.name
  clientId: partnersIdentity.properties.clientId
  principalId: partnersIdentity.properties.principalId
}

module containerEnv '../shared/container-env.bicep' = {
  name: 'partners-environment'
  params: {
    location: location
    tags: tags
    name: 'cae-partners-${resourceToken}'
    logAnalyticsWorkspaceName: logAnalyticsWorkspaceName
    logAnalyticsResourceGroupName: towerResourceGroupName
  }
}

// R01 (cross-RG): id-partners pulls images from the tower registry. It has no other role.
module acrPull '../shared/role-assignment.bicep' = {
  name: 'acrpull-partners-${resourceToken}'
  scope: resourceGroup(towerResourceGroupName)
  params: {
    principalId: partners.principalId
    roleDefinitionId: roles.acrPull
    registryName: registryName
  }
}

var partnersEnv envVar[] = [
  { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appInsightsConnectionString }
  { name: 'AZURE_TENANT_ID', value: tenant().tenantId }
  { name: 'AZURE_CLIENT_ID', value: partners.clientId }
  { name: 'PUBLIC_BASE_URL', value: 'https://${appName}.${containerEnv.outputs.defaultDomain}' }
]

module app '../shared/container-app.bicep' = {
  name: 'partners-app'
  params: {
    location: location
    tags: tags
    name: appName
    serviceName: 'partners'
    environmentId: containerEnv.outputs.id
    exists: partnersExists
    registryServer: registryServer
    identities: [
      partners
    ]
    externalIngress: true
    targetPort: 8082
    cpu: '0.25'
    memory: '0.5Gi'
    env: partnersEnv
  }
  dependsOn: [
    acrPull
  ]
}

resource partnersApp 'Microsoft.App/containerApps@2025-01-01' existing = {
  name: appName
}

// Easy Auth: only tokens of id-apim for api://<shipyard-partners> reach the app (SEC-06).
resource auth 'Microsoft.App/containerApps/authConfigs@2025-01-01' = {
  parent: partnersApp
  name: 'current'
  properties: {
    platform: {
      enabled: true
    }
    globalValidation: {
      unauthenticatedClientAction: 'Return401'
      excludedPaths: [
        '/healthz'
      ]
    }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          clientId: partnersClientId
          openIdIssuer: '${environment().authentication.loginEndpoint}${tenant().tenantId}/v2.0'
        }
        validation: {
          allowedAudiences: [
            partnersAppIdUri
          ]
          defaultAuthorizationPolicy: {
            allowedApplications: [
              apimClientId
            ]
          }
        }
      }
    }
  }
  dependsOn: [
    app
  ]
}

output fqdn string = app.outputs.fqdn
output url string = 'https://${app.outputs.fqdn}'
