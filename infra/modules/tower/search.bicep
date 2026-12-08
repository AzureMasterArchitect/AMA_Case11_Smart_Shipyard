// Azure AI Search (Entra-only) with role assignments R06 and R07 (08 §3.3).
// R08 (tower Foundry project identity) is assigned in foundry.bicep to avoid a module cycle.
import { roles } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Principal ID of id-agent-risk (Search Index Data Reader, R06).')
param riskPrincipalId string

@description('Object ID of the deployer (index contributor and service contributor, R07).')
param principalId string

@description('Principal type of the deployer.')
@allowed(['User', 'ServicePrincipal'])
param principalType string

resource search 'Microsoft.Search/searchServices@2025-05-01' = {
  name: 'srch-${resourceToken}'
  location: location
  tags: tags
  sku: {
    name: 'basic'
  }
  properties: {
    replicaCount: 1
    partitionCount: 1
    disableLocalAuth: true
    semanticSearch: 'free'
    publicNetworkAccess: 'enabled'
  }
}

var assignments = [
  { principalId: riskPrincipalId, principalType: 'ServicePrincipal', roleId: roles.searchIndexDataReader }
  { principalId: principalId, principalType: principalType, roleId: roles.searchIndexDataContributor }
  { principalId: principalId, principalType: principalType, roleId: roles.searchServiceContributor }
]

resource searchRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for assignment in assignments: {
    scope: search
    name: guid(search.id, assignment.principalId, assignment.roleId)
    properties: {
      principalId: assignment.principalId
      principalType: assignment.principalType
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', assignment.roleId)
    }
  }
]

output name string = search.name
output id string = search.id
output endpoint string = 'https://${search.name}.search.windows.net'
output indexName string = 'shipyard-knowledge'
