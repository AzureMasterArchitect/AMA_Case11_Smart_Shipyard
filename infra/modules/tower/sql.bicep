// Azure SQL logical server (Entra-only) and the ledger database (08 §3.3, SEC-01).
// No open public access and no firewall rule (08 §3.10, SEC-10): the commit API connects through the private endpoint,
// the tower seeding job through the tower network security perimeter. The job creates the ledger table and the
// database user of id-commit-api; its identity id-seed-tower is the server's Microsoft Entra administrator (08 §3.11).
import { identityInfo } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('id-seed-tower: the Microsoft Entra administrator of the server.')
param administrator identityInfo

@description('Resource ID of the private-endpoint subnet of the tower network.')
param privateEndpointSubnetId string

@description('Resource ID of the privatelink.database.windows.net zone.')
param privateDnsZoneId string

resource server 'Microsoft.Sql/servers@2023-08-01' = {
  name: 'sql-${resourceToken}'
  location: location
  tags: tags
  properties: {
    minimalTlsVersion: '1.2'
    publicNetworkAccess: 'SecuredByPerimeter'
    administrators: {
      administratorType: 'ActiveDirectory'
      azureADOnlyAuthentication: true
      login: administrator.name
      // Azure SQL identifies an application (here a managed identity) by its application (client) ID.
      sid: administrator.clientId
      tenantId: tenant().tenantId
      principalType: 'Application'
    }
  }
}

module privateEndpoint '../shared/private-endpoint.bicep' = {
  name: 'pe-${server.name}-sqlserver'
  params: {
    location: location
    tags: tags
    name: 'pe-${server.name}-sqlserver'
    subnetId: privateEndpointSubnetId
    targetId: server.id
    groupId: 'sqlServer'
    privateDnsZoneId: privateDnsZoneId
  }
}

resource database 'Microsoft.Sql/servers/databases@2023-08-01' = {
  parent: server
  name: 'shipyard-ledger'
  location: location
  tags: tags
  sku: {
    name: 'Basic'
    tier: 'Basic'
  }
  properties: {
    maxSizeBytes: 2147483648
    zoneRedundant: false
  }
}

output id string = server.id
output serverName string = server.name
output serverFqdn string = server.properties.fullyQualifiedDomainName
output databaseName string = database.name
