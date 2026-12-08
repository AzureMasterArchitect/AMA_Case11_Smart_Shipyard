// Container app with the azd image-upsert pattern (08 §3.5). No secrets are used.
import { envVar, identityInfo, placeholderImage } from 'types.bicep'

@description('Azure region.')
param location string

@description('Tags of every resource.')
param tags object

@description('Name of the container app.')
param name string

@description('azd service name (azd-service-name tag).')
param serviceName string

@description('Resource ID of the managed environment.')
param environmentId string

@description('True when the app exists already; its current image is then kept.')
param exists bool

@description('Login server of the container registry.')
param registryServer string

@description('User-assigned identities of the app; the first one pulls images from the registry.')
@minLength(1)
param identities identityInfo[]

@description('True for external ingress, false for environment-internal ingress.')
param externalIngress bool

@description('Port the container listens on.')
param targetPort int

@description('vCPU of the container, for example 0.5.')
param cpu string

@description('Memory of the container, for example 1Gi.')
param memory string

@description('Environment variables of the container (08 §7).')
param env envVar[]

module fetchImage 'fetch-container-image.bicep' = {
  name: '${name}-image'
  params: {
    exists: exists
    name: name
  }
}

resource app 'Microsoft.App/containerApps@2025-01-01' = {
  name: name
  location: location
  tags: union(tags, { 'azd-service-name': serviceName })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: toObject(identities, identity => identity.id, identity => {})
  }
  properties: {
    managedEnvironmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: externalIngress
        targetPort: targetPort
        transport: 'auto'
        allowInsecure: false
      }
      registries: [
        {
          server: registryServer
          identity: identities[0].id
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'main'
          image: exists ? fetchImage.outputs.containers[0].image : placeholderImage
          resources: {
            cpu: json(cpu)
            memory: memory
          }
          env: env
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
}

output name string = app.name
output fqdn string = app.properties.configuration.ingress.fqdn
