// Private endpoint of one sub-resource with its private DNS zone group (08 §3.10, SEC-10).

@description('Azure region.')
param location string

@description('Tags of every resource.')
param tags object

@description('Name of the private endpoint: pe-<resource name>-<sub-resource>.')
param name string

@description('Resource ID of the private-endpoint subnet.')
param subnetId string

@description('Resource ID of the resource that the endpoint connects to.')
param targetId string

@description('Sub-resource (group ID): Sql (Cosmos DB), sqlServer, vault, blob, queue or table.')
param groupId string

@description('Resource ID of the private DNS zone of the sub-resource.')
param privateDnsZoneId string

resource endpoint 'Microsoft.Network/privateEndpoints@2024-05-01' = {
  name: name
  location: location
  tags: tags
  properties: {
    subnet: {
      id: subnetId
    }
    privateLinkServiceConnections: [
      {
        name: name
        properties: {
          privateLinkServiceId: targetId
          groupIds: [
            groupId
          ]
        }
      }
    ]
  }
}

// Registers the endpoint's private IP address in the zone, so the public host name resolves to it in the network.
resource dnsZoneGroup 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2024-05-01' = {
  parent: endpoint
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'zone'
        properties: {
          privateDnsZoneId: privateDnsZoneId
        }
      }
    ]
  }
}

output id string = endpoint.id
