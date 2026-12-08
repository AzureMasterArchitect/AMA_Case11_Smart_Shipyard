// Container registry with AcrPull for the tower pull identities (R01) and AcrPush for the deployer (R02).
import { roles } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Principal IDs of the tower identities that pull images (id-ui, id-orchestrator, id-solver).')
param pullPrincipalIds string[]

@description('Object ID of the deployer.')
param principalId string

@description('Principal type of the deployer.')
@allowed(['User', 'ServicePrincipal'])
param principalType string

resource registry 'Microsoft.ContainerRegistry/registries@2025-04-01' = {
  name: 'cr${resourceToken}'
  location: location
  tags: tags
  sku: {
    name: 'Basic'
  }
  properties: {
    adminUserEnabled: false
    anonymousPullEnabled: false
  }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for pullPrincipalId in pullPrincipalIds: {
    scope: registry
    name: guid(registry.id, pullPrincipalId, roles.acrPull)
    properties: {
      principalId: pullPrincipalId
      principalType: 'ServicePrincipal'
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull)
    }
  }
]

resource acrPush 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: registry
  name: guid(registry.id, principalId, roles.acrPush)
  properties: {
    principalId: principalId
    principalType: principalType
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPush)
  }
}

output name string = registry.name
output loginServer string = registry.properties.loginServer
