// Storage account of the Functions hosts and deployment packages (08 §3.6, R14), reached through private endpoints
// for blob, queue and table from the function apps' subnet (08 §3.10, SEC-10).
import { roles } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Principal IDs of the function app identities (id-yard-tools, id-commit-api).')
param functionPrincipalIds string[]

@description('Resource ID of the private-endpoint subnet of the tower network.')
param privateEndpointSubnetId string

@description('Private DNS zone IDs of the blob, queue and table endpoints.')
param privateDnsZoneIds { blob: string, queue: string, table: string }

var deploymentContainers = [
  'deploy-yard-tools'
  'deploy-commit-api'
]

var functionRoles = [
  roles.storageBlobDataOwner
  roles.storageQueueDataContributor
  roles.storageTableDataContributor
]

resource storage 'Microsoft.Storage/storageAccounts@2025-01-01' = {
  name: 'st${resourceToken}'
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: {
    name: 'Standard_LRS'
  }
  properties: {
    allowSharedKeyAccess: false
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    defaultToOAuthAuthentication: true
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: 'Disabled'
    networkAcls: {
      defaultAction: 'Deny'
      bypass: 'None'
    }
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2025-01-01' = {
  parent: storage
  name: 'default'
}

resource containers 'Microsoft.Storage/storageAccounts/blobServices/containers@2025-01-01' = [
  for container in deploymentContainers: {
    parent: blobService
    name: container
    properties: {
      publicAccess: 'None'
    }
  }
]

resource storageRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for assignment in flatten(map(
    functionPrincipalIds,
    functionPrincipalId => map(functionRoles, roleId => { principalId: functionPrincipalId, roleId: roleId })
  )): {
    scope: storage
    name: guid(storage.id, assignment.principalId, assignment.roleId)
    properties: {
      principalId: assignment.principalId
      principalType: 'ServicePrincipal'
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', assignment.roleId)
    }
  }
]

module privateEndpoints '../shared/private-endpoint.bicep' = [
  for groupId in ['blob', 'queue', 'table']: {
    name: 'pe-${storage.name}-${groupId}'
    params: {
      location: location
      tags: tags
      name: 'pe-${storage.name}-${groupId}'
      subnetId: privateEndpointSubnetId
      targetId: storage.id
      groupId: groupId
      privateDnsZoneId: privateDnsZoneIds[groupId]
    }
  }
]

output name string = storage.name
output blobEndpoint string = storage.properties.primaryEndpoints.blob
