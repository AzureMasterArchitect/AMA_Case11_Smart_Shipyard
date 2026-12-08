// Network security perimeter of one zone (08 §3.10, SEC-10). The associated services keep publicNetworkAccess
// 'SecuredByPerimeter': in enforced mode only the inbound rule below admits public traffic, that is requests that
// authenticate with a managed identity of this subscription. Private endpoint traffic needs no rule.

@description('Azure region.')
param location string

@description('Tags of every resource.')
param tags object

@description('Name of the perimeter.')
param name string

@description('Resources associated with the perimeter in enforced mode: association name -> resource ID.')
param members object

resource perimeter 'Microsoft.Network/networkSecurityPerimeters@2025-01-01' = {
  name: name
  location: location
  tags: tags
}

resource profile 'Microsoft.Network/networkSecurityPerimeters/profiles@2025-01-01' = {
  parent: perimeter
  name: 'data'
}

resource subscriptionRule 'Microsoft.Network/networkSecurityPerimeters/profiles/accessRules@2025-01-01' = {
  parent: profile
  name: 'subscription'
  properties: {
    direction: 'Inbound'
    subscriptions: [
      {
        id: subscription().id
      }
    ]
  }
}

@batchSize(1)
resource associations 'Microsoft.Network/networkSecurityPerimeters/resourceAssociations@2025-01-01' = [
  for member in items(members): {
    parent: perimeter
    name: member.key
    properties: {
      privateLinkResource: {
        id: member.value
      }
      profile: {
        id: profile.id
      }
      accessMode: 'Enforced'
    }
    dependsOn: [
      subscriptionRule
    ]
  }
]

output id string = perimeter.id
