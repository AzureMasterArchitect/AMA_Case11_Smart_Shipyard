// The shipyard-ui application (08 §5.2). Declared twice by entra-apps.bicep: once before shipyard-api
// exists (Microsoft Graph User.Read only), and once afterwards with the shipyard-api scopes added to
// requiredResourceAccess. shipyard-ui and shipyard-api reference each other's appId, so a single
// declaration would be a dependency cycle. Both declarations share this body and uniqueName (upsert).
extension microsoftGraphV1

@description('uniqueName of the application (shipyard-ui-<token>).')
param uniqueName string

@description('Display name of the application.')
param displayName string

@description('Tags of the application.')
param tags string[]

@description('Public URL of the UI (https://<ui fqdn>), used as the SPA redirect URI.')
param uiUrl string

@description('appId of shipyard-api, or an empty string before shipyard-api exists.')
param apiAppId string

@description('Delegated permission (scope) IDs of shipyard-api to request.')
param apiScopeIds string[]

var graphAppId = '00000003-0000-0000-c000-000000000000'
var graphUserReadScopeId = 'e1fe6dd8-ba31-4d61-89e7-88639da4683d'

var graphAccess = [
  {
    resourceAppId: graphAppId
    resourceAccess: [
      {
        id: graphUserReadScopeId
        type: 'Scope'
      }
    ]
  }
]

var apiAccess = empty(apiAppId)
  ? []
  : [
      {
        resourceAppId: apiAppId
        resourceAccess: map(apiScopeIds, scopeId => { id: scopeId, type: 'Scope' })
      }
    ]

resource app 'Microsoft.Graph/applications@v1.0' = {
  uniqueName: uniqueName
  displayName: displayName
  signInAudience: 'AzureADMyOrg'
  tags: tags
  identifierUris: [
    'api://${uniqueName}'
  ]
  api: {
    requestedAccessTokenVersion: 2
    oauth2PermissionScopes: [
      {
        id: guid(uniqueName, 'scope', 'user_impersonation')
        value: 'user_impersonation'
        type: 'User'
        isEnabled: true
        adminConsentDisplayName: 'Use the Smart Shipyard control tower'
        adminConsentDescription: 'Allows the control tower UI to call its backend on behalf of the signed-in user.'
        userConsentDisplayName: 'Use the Smart Shipyard control tower'
        userConsentDescription: 'Allows the control tower UI to call its backend on your behalf.'
      }
    ]
  }
  appRoles: [
    {
      id: guid(uniqueName, 'role', 'Planner')
      value: 'Planner'
      displayName: 'Planner'
      description: 'Plans, approves and commits schedule changes.'
      allowedMemberTypes: [
        'User'
      ]
      isEnabled: true
    }
    {
      id: guid(uniqueName, 'role', 'SafetyOfficer')
      value: 'SafetyOfficer'
      displayName: 'Safety officer'
      description: 'Issues hot-work permits in the PTW simulator.'
      allowedMemberTypes: [
        'User'
      ]
      isEnabled: true
    }
  ]
  spa: {
    redirectUris: [
      '${uiUrl}/'
      'http://localhost:8000/'
    ]
  }
  publicClient: {
    redirectUris: [
      'http://localhost'
    ]
  }
  isFallbackPublicClient: true
  requiredResourceAccess: concat(graphAccess, apiAccess)
}

output appId string = app.appId
output id string = app.id
