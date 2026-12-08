// Key Vault in RBAC mode (08 §3.2). Holds the APIM partner subscription keys written by apim.bicep (an ARM
// control-plane write, unaffected by the network rules). The orchestrator reads them through the tower network
// security perimeter, which admits only managed identities of this subscription (08 §3.10, SEC-10).
import { roles } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Principal ID of id-agent-negotiation (Key Vault Secrets User, R13).')
param negotiationPrincipalId string

// Purge protection is intentionally not set, so `azd down --purge` can purge the vault.
resource vault 'Microsoft.KeyVault/vaults@2024-11-01' = {
  name: 'kv-${resourceToken}'
  location: location
  tags: tags
  properties: {
    tenantId: tenant().tenantId
    sku: {
      family: 'A'
      name: 'standard'
    }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    publicNetworkAccess: 'SecuredByPerimeter'
  }
}

resource secretsUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: vault
  name: guid(vault.id, negotiationPrincipalId, roles.keyVaultSecretsUser)
  properties: {
    principalId: negotiationPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsUser)
  }
}

output id string = vault.id
output name string = vault.name
output uri string = vault.properties.vaultUri
