// Microsoft Entra applications, service principals, federated credential and app-role assignments
// (08 §5, ADR-10). Deployed only when entraMode == 'create'. Every application is idempotent by uniqueName.
extension microsoftGraphV1

@description('azd environment name.')
param environmentName string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Public URL of the UI (https://<ui fqdn>), used as the SPA redirect URI.')
param uiUrl string

@description('Principal (object) ID of id-ui, subject of the federated credential of shipyard-ui.')
param uiIdentityPrincipalId string

@description('Principal ID of id-orchestrator (G01, G02).')
param orchestratorPrincipalId string

@description('Principal IDs of id-agent-risk, id-agent-safety and id-agent-negotiation (G02).')
param toolAgentPrincipalIds string[]

@description('Principal ID of id-apim (G03).')
param apimPrincipalId string

@description('Object ID of the deployer (G04).')
param principalId string

@description('Principal type of the deployer; people roles (G04) are assigned only to a user.')
@allowed(['User', 'ServicePrincipal'])
param principalType string

@description('Create tenant-wide delegated permission grants (admin consent, 08 §5.4).')
param grantAdminConsent bool

var appTags = [
  'azd-env-name:${environmentName}'
  'solution:smart-shipyard-case11'
]

var uiUniqueName = 'shipyard-ui-${resourceToken}'
var apiUniqueName = 'shipyard-api-${resourceToken}'
var enclaveUniqueName = 'shipyard-enclave-${resourceToken}'
var toolsUniqueName = 'shipyard-tools-${resourceToken}'
var partnersUniqueName = 'shipyard-partners-${resourceToken}'

var graphAppId = '00000003-0000-0000-c000-000000000000'

var peopleRoles = [
  {
    value: 'Planner'
    displayName: 'Planner'
    description: 'Plans, approves and commits schedule changes.'
  }
  {
    value: 'SafetyOfficer'
    displayName: 'Safety officer'
    description: 'Issues hot-work permits in the PTW simulator.'
  }
]

var apiScopes = [
  {
    value: 'Schedule.Commit'
    displayName: 'Commit schedule versions'
    description: 'Allows the control tower to commit an approved schedule version on behalf of the signed-in user.'
  }
  {
    value: 'Permit.Issue'
    displayName: 'Issue hot-work permits'
    description: 'Allows the control tower to issue a hot-work permit on behalf of the signed-in user.'
  }
]

var apiScopeIds = [for scope in apiScopes: guid(apiUniqueName, 'scope', scope.value)]

// shipyard-ui, first declaration (before shipyard-api exists).
module uiAppInitial 'entra-ui-app.bicep' = {
  name: 'entra-ui-app-initial'
  params: {
    uniqueName: uiUniqueName
    displayName: 'shipyard-ui (${environmentName})'
    tags: appTags
    uiUrl: uiUrl
    apiAppId: ''
    apiScopeIds: []
  }
}

resource apiApp 'Microsoft.Graph/applications@v1.0' = {
  uniqueName: apiUniqueName
  displayName: 'shipyard-api (${environmentName})'
  signInAudience: 'AzureADMyOrg'
  tags: appTags
  identifierUris: [
    'api://${apiUniqueName}'
  ]
  api: {
    requestedAccessTokenVersion: 2
    oauth2PermissionScopes: [
      for scope in apiScopes: {
        id: guid(apiUniqueName, 'scope', scope.value)
        value: scope.value
        type: 'User'
        isEnabled: true
        adminConsentDisplayName: scope.displayName
        adminConsentDescription: scope.description
        userConsentDisplayName: scope.displayName
        userConsentDescription: scope.description
      }
    ]
    preAuthorizedApplications: [
      {
        appId: uiAppInitial.outputs.appId
        delegatedPermissionIds: apiScopeIds
      }
    ]
  }
  appRoles: [
    for role in peopleRoles: {
      id: guid(apiUniqueName, 'role', role.value)
      value: role.value
      displayName: role.displayName
      description: role.description
      allowedMemberTypes: [
        'User'
      ]
      isEnabled: true
    }
  ]
}

// shipyard-ui, final declaration (adds the shipyard-api scopes to requiredResourceAccess).
module uiApp 'entra-ui-app.bicep' = {
  name: 'entra-ui-app'
  params: {
    uniqueName: uiUniqueName
    displayName: 'shipyard-ui (${environmentName})'
    tags: appTags
    uiUrl: uiUrl
    apiAppId: apiApp.appId
    apiScopeIds: apiScopeIds
  }
}

resource enclaveApp 'Microsoft.Graph/applications@v1.0' = {
  uniqueName: enclaveUniqueName
  displayName: 'shipyard-enclave (${environmentName})'
  signInAudience: 'AzureADMyOrg'
  tags: appTags
  identifierUris: [
    'api://${enclaveUniqueName}'
  ]
  api: {
    requestedAccessTokenVersion: 2
  }
  appRoles: [
    {
      id: guid(enclaveUniqueName, 'role', 'Impact.Read')
      value: 'Impact.Read'
      displayName: 'Read change impact'
      description: 'Calls the design-change agent of the design enclave (A2A).'
      allowedMemberTypes: [
        'Application'
      ]
      isEnabled: true
    }
  ]
}

resource toolsApp 'Microsoft.Graph/applications@v1.0' = {
  uniqueName: toolsUniqueName
  displayName: 'shipyard-tools (${environmentName})'
  signInAudience: 'AzureADMyOrg'
  tags: appTags
  identifierUris: [
    'api://${toolsUniqueName}'
  ]
  api: {
    requestedAccessTokenVersion: 2
  }
  appRoles: [
    {
      id: guid(toolsUniqueName, 'role', 'Tools.Read')
      value: 'Tools.Read'
      displayName: 'Read yard tools'
      description: 'Calls the read-only yard MCP tools.'
      allowedMemberTypes: [
        'Application'
      ]
      isEnabled: true
    }
  ]
}

resource partnersApp 'Microsoft.Graph/applications@v1.0' = {
  uniqueName: partnersUniqueName
  displayName: 'shipyard-partners (${environmentName})'
  signInAudience: 'AzureADMyOrg'
  tags: appTags
  identifierUris: [
    'api://${partnersUniqueName}'
  ]
  api: {
    requestedAccessTokenVersion: 2
  }
  appRoles: [
    {
      id: guid(partnersUniqueName, 'role', 'Partner.Invoke')
      value: 'Partner.Invoke'
      displayName: 'Invoke partner agents'
      description: 'Calls the mock partner agents (API Management only).'
      allowedMemberTypes: [
        'Application'
      ]
      isEnabled: true
    }
  ]
}

resource uiSp 'Microsoft.Graph/servicePrincipals@v1.0' = {
  appId: uiApp.outputs.appId
  appRoleAssignmentRequired: true
  tags: appTags
}

resource apiSp 'Microsoft.Graph/servicePrincipals@v1.0' = {
  appId: apiApp.appId
  appRoleAssignmentRequired: true
  tags: appTags
}

resource enclaveSp 'Microsoft.Graph/servicePrincipals@v1.0' = {
  appId: enclaveApp.appId
  appRoleAssignmentRequired: true
  tags: appTags
}

resource toolsSp 'Microsoft.Graph/servicePrincipals@v1.0' = {
  appId: toolsApp.appId
  appRoleAssignmentRequired: true
  tags: appTags
}

resource partnersSp 'Microsoft.Graph/servicePrincipals@v1.0' = {
  appId: partnersApp.appId
  appRoleAssignmentRequired: true
  tags: appTags
}

// OBO without a secret: the id-ui token is the client assertion of shipyard-ui (08 §5.3).
resource uiFederatedCredential 'Microsoft.Graph/applications/federatedIdentityCredentials@v1.0' = {
  name: '${uiUniqueName}/id-ui'
  issuer: '${environment().authentication.loginEndpoint}${tenant().tenantId}/v2.0'
  subject: uiIdentityPrincipalId
  audiences: [
    'api://AzureADTokenExchange'
  ]
  dependsOn: [
    uiApp
  ]
}

// G01: id-orchestrator -> shipyard-enclave Impact.Read
resource g01 'Microsoft.Graph/appRoleAssignedTo@v1.0' = {
  appRoleId: guid(enclaveUniqueName, 'role', 'Impact.Read')
  principalId: orchestratorPrincipalId
  resourceId: enclaveSp.id
}

// G02: id-orchestrator, id-agent-risk, id-agent-safety, id-agent-negotiation -> shipyard-tools Tools.Read
resource g02 'Microsoft.Graph/appRoleAssignedTo@v1.0' = [
  for toolPrincipalId in concat([orchestratorPrincipalId], toolAgentPrincipalIds): {
    appRoleId: guid(toolsUniqueName, 'role', 'Tools.Read')
    principalId: toolPrincipalId
    resourceId: toolsSp.id
  }
]

// G03: id-apim -> shipyard-partners Partner.Invoke
resource g03 'Microsoft.Graph/appRoleAssignedTo@v1.0' = {
  appRoleId: guid(partnersUniqueName, 'role', 'Partner.Invoke')
  principalId: apimPrincipalId
  resourceId: partnersSp.id
}

// G04: the deployer gets Planner and SafetyOfficer on shipyard-ui and shipyard-api (people only).
resource g04Ui 'Microsoft.Graph/appRoleAssignedTo@v1.0' = [
  for role in peopleRoles: if (principalType == 'User') {
    appRoleId: guid(uiUniqueName, 'role', role.value)
    principalId: principalId
    resourceId: uiSp.id
  }
]

resource g04Api 'Microsoft.Graph/appRoleAssignedTo@v1.0' = [
  for role in peopleRoles: if (principalType == 'User') {
    appRoleId: guid(apiUniqueName, 'role', role.value)
    principalId: principalId
    resourceId: apiSp.id
  }
]

// Optional tenant-wide consent (08 §5.4).
resource graphSp 'Microsoft.Graph/servicePrincipals@v1.0' existing = if (grantAdminConsent) {
  appId: graphAppId
}

resource grantApi 'Microsoft.Graph/oauth2PermissionGrants@v1.0' = if (grantAdminConsent) {
  clientId: uiSp.id
  consentType: 'AllPrincipals'
  resourceId: apiSp.id
  scope: 'Schedule.Commit Permit.Issue'
}

resource grantUi 'Microsoft.Graph/oauth2PermissionGrants@v1.0' = if (grantAdminConsent) {
  clientId: uiSp.id
  consentType: 'AllPrincipals'
  resourceId: uiSp.id
  scope: 'user_impersonation'
}

resource grantGraph 'Microsoft.Graph/oauth2PermissionGrants@v1.0' = if (grantAdminConsent) {
  clientId: uiSp.id
  consentType: 'AllPrincipals'
  resourceId: graphSp!.id
  scope: 'User.Read'
}

output uiClientId string = uiApp.outputs.appId
output uiAppIdUri string = 'api://${uiUniqueName}'
output apiClientId string = apiApp.appId
output apiAppIdUri string = 'api://${apiUniqueName}'
output enclaveClientId string = enclaveApp.appId
output enclaveAppIdUri string = 'api://${enclaveUniqueName}'
output toolsClientId string = toolsApp.appId
output toolsAppIdUri string = 'api://${toolsUniqueName}'
output partnersClientId string = partnersApp.appId
output partnersAppIdUri string = 'api://${partnersUniqueName}'
@description('Comma-separated uniqueNames, used by postdown.py to delete the applications.')
output uniqueNames string = join(
  [uiUniqueName, apiUniqueName, enclaveUniqueName, toolsUniqueName, partnersUniqueName],
  ','
)
