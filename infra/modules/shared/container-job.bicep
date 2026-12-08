// Manually triggered Container Apps job (08 §3.11): the data seeding jobs of the tower and the enclave.
// They reach the data services with their managed identities through the network security perimeters (SEC-10).
import { envVar, identityInfo, placeholderJobImage } from 'types.bicep'

@description('Azure region.')
param location string

@description('Tags of every resource.')
param tags object

@description('Name of the job.')
param name string

@description('azd service name (azd-service-name tag); empty when azd does not deploy the job image.')
param serviceName string = ''

@description('Resource ID of the managed environment.')
param environmentId string

@description('True when the job exists already; its current image is then kept.')
param exists bool = false

@description('Login server of the container registry.')
param registryServer string

@description('User-assigned identity of the job; it also pulls the image from the registry.')
param identity identityInfo

@description('Environment variables of the container (08 §7).')
param env envVar[]

module fetchImage 'fetch-job-image.bicep' = {
  name: '${name}-image'
  params: {
    exists: exists
    name: name
  }
}

resource job 'Microsoft.App/jobs@2025-01-01' = {
  name: name
  location: location
  tags: empty(serviceName) ? tags : union(tags, { 'azd-service-name': serviceName })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      // Covers the 10-minute wait for data-plane role assignments plus the seeding itself.
      replicaTimeout: 1800
      replicaRetryLimit: 0
      manualTriggerConfig: {
        parallelism: 1
        replicaCompletionCount: 1
      }
      registries: [
        {
          server: registryServer
          identity: identity.id
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'main'
          image: exists ? fetchImage.outputs.containers[0].image : placeholderJobImage
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          env: env
        }
      ]
    }
  }
}

output name string = job.name
