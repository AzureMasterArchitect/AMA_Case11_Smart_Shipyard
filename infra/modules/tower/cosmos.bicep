// Cosmos DB (serverless, Entra-only) with the operational containers and data-plane roles (08 §3.3, R03-R05).
// No open public access (08 §3.10, SEC-10): the function apps use the private endpoint; the orchestrator and the tower
// seeding job come through the tower network security perimeter (managed identities of this subscription only).

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Principal ID of id-orchestrator (Data Contributor on proposals, runs and checkpoints, R03).')
param orchestratorPrincipalId string

@description('Principal ID of id-commit-api (Data Contributor on the database, R04).')
param commitApiPrincipalId string

@description('Principal ID of id-yard-tools (Data Reader on the database, R05).')
param yardToolsPrincipalId string

@description('Principal ID of id-seed-tower (Data Contributor on the database for seeding, R04).')
param seedPrincipalId string

@description('Resource ID of the private-endpoint subnet of the tower network.')
param privateEndpointSubnetId string

@description('Resource ID of the privatelink.documents.azure.com zone.')
param privateDnsZoneId string

var databaseName = 'shipyard'

// Must equal shipyard_common.store.CONTAINERS (VAL-U11 parses this array).
var containers = [
  { name: 'hulls', partitionKey: '/hullId' }
  { name: 'docks', partitionKey: '/dockId' }
  { name: 'blocks', partitionKey: '/hullId' }
  { name: 'activities', partitionKey: '/hullId' }
  { name: 'workPackages', partitionKey: '/hullId' }
  { name: 'contracts', partitionKey: '/contractId' }
  { name: 'subcontractors', partitionKey: '/subcontractorId' }
  { name: 'permits', partitionKey: '/zone' }
  { name: 'welders', partitionKey: '/crew' }
  { name: 'mesProgress', partitionKey: '/hullId' }
  { name: 'scheduleVersions', partitionKey: '/hullId' }
  { name: 'proposals', partitionKey: '/runId' }
  { name: 'runs', partitionKey: '/runId' }
  { name: 'checkpoints', partitionKey: '/workflow_name' }
]

var dataReaderRoleId = '00000000-0000-0000-0000-000000000001'
var dataContributorRoleId = '00000000-0000-0000-0000-000000000002'

resource account 'Microsoft.DocumentDB/databaseAccounts@2025-04-15' = {
  name: 'cosmos-${resourceToken}'
  location: location
  tags: tags
  kind: 'GlobalDocumentDB'
  properties: {
    databaseAccountOfferType: 'Standard'
    locations: [
      {
        locationName: location
        failoverPriority: 0
        isZoneRedundant: false
      }
    ]
    capabilities: [
      {
        name: 'EnableServerless'
      }
    ]
    consistencyPolicy: {
      defaultConsistencyLevel: 'Session'
    }
    disableLocalAuth: true
    disableKeyBasedMetadataWriteAccess: true
    minimalTlsVersion: 'Tls12'
    publicNetworkAccess: 'SecuredByPerimeter'
  }
}

module privateEndpoint '../shared/private-endpoint.bicep' = {
  name: 'pe-${account.name}-sql'
  params: {
    location: location
    tags: tags
    name: 'pe-${account.name}-sql'
    subnetId: privateEndpointSubnetId
    targetId: account.id
    groupId: 'Sql'
    privateDnsZoneId: privateDnsZoneId
  }
}

resource database 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2025-04-15' = {
  parent: account
  name: databaseName
  properties: {
    resource: {
      id: databaseName
    }
  }
}

resource sqlContainers 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2025-04-15' = [
  for container in containers: {
    parent: database
    name: container.name
    properties: {
      resource: {
        id: container.name
        partitionKey: {
          paths: [container.partitionKey]
          kind: 'Hash'
          version: 2
        }
      }
    }
  }
]

var databaseScope = '${account.id}/dbs/${databaseName}'

var assignments = [
  { principalId: orchestratorPrincipalId, roleId: dataContributorRoleId, scope: '${databaseScope}/colls/proposals' }
  { principalId: orchestratorPrincipalId, roleId: dataContributorRoleId, scope: '${databaseScope}/colls/runs' }
  { principalId: orchestratorPrincipalId, roleId: dataContributorRoleId, scope: '${databaseScope}/colls/checkpoints' }
  { principalId: commitApiPrincipalId, roleId: dataContributorRoleId, scope: databaseScope }
  { principalId: seedPrincipalId, roleId: dataContributorRoleId, scope: databaseScope }
  { principalId: yardToolsPrincipalId, roleId: dataReaderRoleId, scope: databaseScope }
]

// Cosmos DB rejects concurrent role-assignment writes on one account, so they are serialised.
@batchSize(1)
resource dataRoles 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2025-04-15' = [
  for assignment in assignments: {
    parent: account
    name: guid(assignment.scope, assignment.principalId, assignment.roleId)
    properties: {
      roleDefinitionId: '${account.id}/sqlRoleDefinitions/${assignment.roleId}'
      scope: assignment.scope
      principalId: assignment.principalId
    }
    dependsOn: [
      sqlContainers
    ]
  }
]

output id string = account.id
output name string = account.name
output endpoint string = account.properties.documentEndpoint
output databaseName string = database.name
