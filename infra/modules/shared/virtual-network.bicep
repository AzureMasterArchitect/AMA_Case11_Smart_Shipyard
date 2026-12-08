// Virtual network with its subnets and the private DNS zones linked to it (08 §3.10, SEC-10). Used for the tower
// network of the function apps and the private endpoints.
import { subnetInfo } from 'types.bicep'

@description('Azure region.')
param location string

@description('Tags of every resource.')
param tags object

@description('Name of the virtual network.')
param name string

@description('Address space of the virtual network (CIDR).')
param addressPrefix string

@description('Subnets: Flex Consumption subnets are delegated, private-endpoint subnets are not.')
param subnets subnetInfo[]

@description('Private DNS zones of the private endpoints in this network; they are created here and linked to it.')
param privateDnsZoneNames string[]

resource network 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: name
  location: location
  tags: tags
  properties: {
    addressSpace: {
      addressPrefixes: [
        addressPrefix
      ]
    }
    subnets: [
      for subnet in subnets: {
        name: subnet.name
        properties: {
          addressPrefix: subnet.addressPrefix
          delegations: empty(subnet.?delegation ?? '')
            ? []
            : [
                {
                  name: 'delegation'
                  properties: {
                    serviceName: subnet.?delegation ?? ''
                  }
                }
              ]
          privateEndpointNetworkPolicies: 'Disabled'
        }
      }
    ]
  }
}

resource zones 'Microsoft.Network/privateDnsZones@2024-06-01' = [
  for zoneName in privateDnsZoneNames: {
    name: zoneName
    location: 'global'
    tags: tags
  }
]

// The link is named after the virtual network, so the zone name (which may contain WINDOWS) is not repeated.
resource links 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = [
  for (zoneName, index) in privateDnsZoneNames: {
    parent: zones[index]
    name: name
    location: 'global'
    tags: tags
    properties: {
      registrationEnabled: false
      virtualNetwork: {
        id: network.id
      }
    }
  }
]

output id string = network.id
output name string = network.name

@description('Subnet resource IDs keyed by subnet name.')
output subnetIds object = toObject(
  subnets,
  subnet => subnet.name,
  subnet => resourceId('Microsoft.Network/virtualNetworks/subnets', network.name, subnet.name)
)

@description('Private DNS zone resource IDs keyed by zone name.')
output privateDnsZoneIds object = toObject(
  privateDnsZoneNames,
  zoneName => zoneName,
  zoneName => resourceId('Microsoft.Network/privateDnsZones', zoneName)
)
