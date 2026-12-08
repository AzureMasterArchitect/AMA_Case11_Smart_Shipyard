// Shared user-defined types and constants (compile-time imports only; this file deploys nothing).

@export()
@description('A user-assigned managed identity as passed between modules.')
type identityInfo = {
  @description('Resource ID of the identity.')
  id: string
  @description('Resource name of the identity.')
  name: string
  @description('Client (application) ID of the identity.')
  clientId: string
  @description('Object (principal) ID of the identity service principal.')
  principalId: string
}

@export()
@description('One environment variable of a container app (no secrets are used).')
type envVar = {
  name: string
  value: string
}

@export()
@description('Built-in Azure role definition IDs used by the RBAC matrix (08 §4).')
var roles = {
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  acrPush: '8311e382-0749-4cb8-b61a-304f252e45ec'
  searchIndexDataReader: '1407120a-92aa-4202-b7e9-c0e197c71c8f'
  searchIndexDataContributor: '8ebe5a00-799e-43f5-93ac-243d3dce84a7'
  searchServiceContributor: '7ca78c08-252a-4471-8644-bb5ff32d4ba0'
  cognitiveServicesOpenAIUser: '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
  cognitiveServicesUser: 'a97b65f3-24c7-4388-baec-2e87135dc908'
  azureAIUser: '53ca6127-db72-4b80-b1b0-d745d6d5456d'
  keyVaultSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
  storageBlobDataOwner: 'b7e6dc6d-f1e8-4753-8033-0f276bb0955b'
  storageQueueDataContributor: '974c5e8b-45b9-4653-ba55-5f855dd0fb88'
  storageTableDataContributor: '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3'
  storageBlobDataReader: '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1'
  storageBlobDataContributor: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
}

@export()
@description('Content filters of the guardrail (RAI) policy shipyard-guardrail (08 §3.4, SEC-07).')
var guardrailContentFilters = [
  { name: 'Hate', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Prompt' }
  { name: 'Hate', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Completion' }
  { name: 'Sexual', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Prompt' }
  { name: 'Sexual', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Completion' }
  { name: 'Violence', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Prompt' }
  { name: 'Violence', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Completion' }
  { name: 'Selfharm', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Prompt' }
  { name: 'Selfharm', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Completion' }
  { name: 'Jailbreak', blocking: true, enabled: true, source: 'Prompt' }
  { name: 'Indirect Attack', blocking: true, enabled: true, source: 'Prompt' }
]

@export()
@description('Placeholder image used until azd deploys the service image (08 §3.5).')
var placeholderImage = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'

@export()
@description('Placeholder image of a Container Apps job until azd deploys the job image (08 §3.11); it exits at once.')
var placeholderJobImage = 'mcr.microsoft.com/k8se/quickstart-jobs:latest'

@export()
@description('One subnet of a virtual network (08 §3.10).')
type subnetInfo = {
  @description('Subnet name.')
  name: string
  @description('Address prefix (CIDR).')
  addressPrefix: string
  @description('Service the subnet is delegated to, for example Microsoft.App/environments; omitted for none.')
  delegation: string?
}
