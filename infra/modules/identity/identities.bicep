// User-assigned managed identities of the tower resource group (08 §3.1, SEC-02).
import { identityInfo } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

var identityRoles = [
  'ui'
  'orchestrator'
  'agent-risk'
  'agent-negotiation'
  'agent-safety'
  'agent-schedule'
  'solver'
  'yard-tools'
  'commit-api'
  'apim'
  'seed-tower'
]

resource identities 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = [
  for role in identityRoles: {
    name: 'id-${role}-${resourceToken}'
    location: location
    tags: tags
  }
]

@description('Identities keyed by role (ui, orchestrator, agent-risk, ...).')
output identities { *: identityInfo } = {
  ui: {
    id: identities[0].id
    name: identities[0].name
    clientId: identities[0].properties.clientId
    principalId: identities[0].properties.principalId
  }
  orchestrator: {
    id: identities[1].id
    name: identities[1].name
    clientId: identities[1].properties.clientId
    principalId: identities[1].properties.principalId
  }
  'agent-risk': {
    id: identities[2].id
    name: identities[2].name
    clientId: identities[2].properties.clientId
    principalId: identities[2].properties.principalId
  }
  'agent-negotiation': {
    id: identities[3].id
    name: identities[3].name
    clientId: identities[3].properties.clientId
    principalId: identities[3].properties.principalId
  }
  'agent-safety': {
    id: identities[4].id
    name: identities[4].name
    clientId: identities[4].properties.clientId
    principalId: identities[4].properties.principalId
  }
  'agent-schedule': {
    id: identities[5].id
    name: identities[5].name
    clientId: identities[5].properties.clientId
    principalId: identities[5].properties.principalId
  }
  solver: {
    id: identities[6].id
    name: identities[6].name
    clientId: identities[6].properties.clientId
    principalId: identities[6].properties.principalId
  }
  'yard-tools': {
    id: identities[7].id
    name: identities[7].name
    clientId: identities[7].properties.clientId
    principalId: identities[7].properties.principalId
  }
  'commit-api': {
    id: identities[8].id
    name: identities[8].name
    clientId: identities[8].properties.clientId
    principalId: identities[8].properties.principalId
  }
  apim: {
    id: identities[9].id
    name: identities[9].name
    clientId: identities[9].properties.clientId
    principalId: identities[9].properties.principalId
  }
  'seed-tower': {
    id: identities[10].id
    name: identities[10].name
    clientId: identities[10].properties.clientId
    principalId: identities[10].properties.principalId
  }
}
