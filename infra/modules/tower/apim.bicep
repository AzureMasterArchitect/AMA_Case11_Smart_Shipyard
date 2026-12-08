// API Management (08 §3.7, §8; ADR-05): the only path from the control tower to the partners.
// One API, product and subscription per partner persona; the subscription keys are written straight
// to Key Vault (no key passes through an output). The allowlist policy is generated from
// src/shared/shipyard_common/data/wp_allowlist.json (SEC-06).
import { identityInfo } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Publisher e-mail address (required by API Management).')
param publisherEmail string

@description('User-assigned identity id-apim (backend tokens for the partner app).')
param apimIdentity identityInfo

@description('Name of the Application Insights component in this resource group (logger).')
param appInsightsName string

@description('Name of the Key Vault in this resource group (partner subscription keys).')
param keyVaultName string

@description('FQDN of the partner container app.')
param partnersFqdn string

@description('Identifier URI of shipyard-partners (backend token audience).')
param partnersAppIdUri string

var personas = [
  'welding'
  'painting'
  'outfitting'
]

var allowlist = loadJsonContent('../../../src/shared/shipyard_common/data/wp_allowlist.json')

// Tokens of the policy templates (08 §8). __GATEWAY_BASE__ is substituted per persona below.
var policyTokens = {
  __ALLOWED_TOP__: join(allowlist.jsonRpcFields, ',')
  __ALLOWED_METHODS__: join(allowlist.jsonRpcMethods, ',')
  __ALLOWED_PARAMS__: join(allowlist.paramsFields, ',')
  __ALLOWED_MESSAGE__: join(allowlist.messageFields, ',')
  __ALLOWED_PART__: join(allowlist.partFields, ',')
  __ALLOWED_WP__: join(allowlist.workPackageRequestFields, ',')
  __ALLOWED_WINDOW__: join(allowlist.windowFields, ',')
  __ALLOWED_QUANTITIES__: join(allowlist.quantityKeys, ',')
  __MAX_BODY_BYTES__: string(allowlist.maxBodyBytes)
  __BACKEND_RESOURCE__: partnersAppIdUri
  __APIM_CLIENT_ID__: apimIdentity.clientId
}

var inboundPolicy = reduce(
  items(policyTokens),
  loadTextContent('policies/partner-inbound.xml'),
  (xml, token) => replace(xml, token.key, token.value)
)

var agentCardPolicy = reduce(
  items(policyTokens),
  loadTextContent('policies/partner-agent-card.xml'),
  (xml, token) => replace(xml, token.key, token.value)
)

resource appInsights 'Microsoft.Insights/components@2020-02-02' existing = {
  name: appInsightsName
}

resource vault 'Microsoft.KeyVault/vaults@2024-11-01' existing = {
  name: keyVaultName
}

resource apim 'Microsoft.ApiManagement/service@2024-05-01' = {
  name: 'apim-${resourceToken}'
  location: location
  tags: tags
  sku: {
    name: 'BasicV2'
    capacity: 1
  }
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${apimIdentity.id}': {}
    }
  }
  properties: {
    publisherEmail: publisherEmail
    publisherName: 'Smart Shipyard demo'
  }
}

resource logger 'Microsoft.ApiManagement/service/loggers@2024-05-01' = {
  parent: apim
  name: 'appinsights'
  properties: {
    loggerType: 'applicationInsights'
    resourceId: appInsights.id
    credentials: {
      connectionString: appInsights.properties.ConnectionString
    }
    isBuffered: false
  }
}

resource apis 'Microsoft.ApiManagement/service/apis@2024-05-01' = [
  for persona in personas: {
    parent: apim
    name: 'partner-${persona}'
    properties: {
      displayName: 'Partner ${persona}'
      description: 'A2A JSON-RPC endpoint of the ${persona} partner agent (allow-listed work-package fields only).'
      path: 'partners/${persona}'
      protocols: [
        'https'
      ]
      apiType: 'http'
      serviceUrl: 'https://${partnersFqdn}/${persona}'
      subscriptionRequired: true
      subscriptionKeyParameterNames: {
        header: 'Ocp-Apim-Subscription-Key'
        query: 'subscription-key'
      }
    }
  }
]

resource sendMessage 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' = [
  for (persona, i) in personas: {
    parent: apis[i]
    name: 'send-message'
    properties: {
      displayName: 'Send message'
      method: 'POST'
      urlTemplate: '/'
    }
  }
]

resource sendMessagePolicy 'Microsoft.ApiManagement/service/apis/operations/policies@2024-05-01' = [
  for (persona, i) in personas: {
    parent: sendMessage[i]
    name: 'policy'
    properties: {
      format: 'rawxml'
      value: inboundPolicy
    }
  }
]

resource getAgentCard 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' = [
  for (persona, i) in personas: {
    parent: apis[i]
    name: 'get-agent-card'
    properties: {
      displayName: 'Get agent card'
      method: 'GET'
      urlTemplate: '/.well-known/agent-card.json'
    }
  }
]

resource getAgentCardPolicy 'Microsoft.ApiManagement/service/apis/operations/policies@2024-05-01' = [
  for (persona, i) in personas: {
    parent: getAgentCard[i]
    name: 'policy'
    properties: {
      format: 'rawxml'
      value: replace(agentCardPolicy, '__GATEWAY_BASE__', '${apim.properties.gatewayUrl}/partners/${persona}/')
    }
  }
]

resource apiDiagnostics 'Microsoft.ApiManagement/service/apis/diagnostics@2024-05-01' = [
  for (persona, i) in personas: {
    parent: apis[i]
    name: 'applicationinsights'
    properties: {
      loggerId: logger.id
      alwaysLog: 'allErrors'
      httpCorrelationProtocol: 'W3C'
      verbosity: 'information'
      sampling: {
        samplingType: 'fixed'
        percentage: 100
      }
      frontend: {
        request: {
          body: {
            bytes: 4096
          }
        }
        response: {
          body: {
            bytes: 4096
          }
        }
      }
      backend: {
        request: {
          body: {
            bytes: 4096
          }
        }
        response: {
          body: {
            bytes: 4096
          }
        }
      }
    }
  }
]

resource products 'Microsoft.ApiManagement/service/products@2024-05-01' = [
  for persona in personas: {
    parent: apim
    name: 'partner-${persona}'
    properties: {
      displayName: 'Partner ${persona}'
      description: 'Access to the ${persona} partner agent.'
      subscriptionRequired: true
      approvalRequired: false
      state: 'published'
    }
  }
]

resource productApis 'Microsoft.ApiManagement/service/products/apis@2024-05-01' = [
  for (persona, i) in personas: {
    parent: products[i]
    name: 'partner-${persona}'
    dependsOn: [
      apis
    ]
  }
]

resource subscriptions 'Microsoft.ApiManagement/service/subscriptions@2024-05-01' = [
  for (persona, i) in personas: {
    parent: apim
    name: 'partner-${persona}'
    properties: {
      displayName: 'Partner ${persona}'
      scope: products[i].id
      state: 'active'
      allowTracing: false
    }
  }
]

resource partnerKeys 'Microsoft.KeyVault/vaults/secrets@2024-11-01' = [
  for (persona, i) in personas: {
    parent: vault
    name: 'partner-key-${persona}'
    properties: {
      value: subscriptions[i].listSecrets().primaryKey
      contentType: 'API Management subscription key (partner-${persona})'
    }
  }
]

output name string = apim.name
output gatewayUrl string = apim.properties.gatewayUrl
output partnerGatewayUrl string = '${apim.properties.gatewayUrl}/partners'
