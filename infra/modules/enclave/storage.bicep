// Enclave storage account (08 §3.8): design data of the enclave, readable only by id-design-agent
// (R15, R16) and id-seed-enclave (R17, seeding by the enclave seeding job). SEC-05.
// No open public access: the enclave network security perimeter admits only managed identities of this subscription
// (08 §3.10, SEC-10); the roles above limit them to the two enclave identities.
import { roles } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Principal ID of id-design-agent (R15 reader on the account, R16 contributor on impact-summaries).')
param designAgentPrincipalId string

@description('Principal ID of id-seed-enclave (R17, seeding).')
param seedPrincipalId string

// Read-only containers (seeded by the enclave seeding job); impact-summaries is declared on its own below.
var containerNames = [
  'change-orders'
  'design-extracts'
  'reference'
]

resource storage 'Microsoft.Storage/storageAccounts@2025-01-01' = {
  name: 'stenc${resourceToken}'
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
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: 'SecuredByPerimeter'
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2025-01-01' = {
  parent: storage
  name: 'default'
}

resource containers 'Microsoft.Storage/storageAccounts/blobServices/containers@2025-01-01' = [
  for containerName in containerNames: {
    parent: blobService
    name: containerName
    properties: {
      publicAccess: 'None'
    }
  }
]

// Deployed here rather than referenced as `existing`: ARM rejects a template that declares the same container twice.
resource impactSummaries 'Microsoft.Storage/storageAccounts/blobServices/containers@2025-01-01' = {
  parent: blobService
  name: 'impact-summaries'
  properties: {
    publicAccess: 'None'
  }
}

// R15
resource designAgentReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: storage
  name: guid(storage.id, designAgentPrincipalId, roles.storageBlobDataReader)
  properties: {
    principalId: designAgentPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.storageBlobDataReader)
  }
}

// R16: write access is limited to the impact-summaries container.
resource designAgentWriter 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: impactSummaries
  name: guid(impactSummaries.id, designAgentPrincipalId, roles.storageBlobDataContributor)
  properties: {
    principalId: designAgentPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.storageBlobDataContributor)
  }
}

// R17
resource seedContributor 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: storage
  name: guid(storage.id, seedPrincipalId, roles.storageBlobDataContributor)
  properties: {
    principalId: seedPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.storageBlobDataContributor)
  }
}

output id string = storage.id
output name string = storage.name
output blobEndpoint string = storage.properties.primaryEndpoints.blob
