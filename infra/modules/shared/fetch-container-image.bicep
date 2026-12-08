// Reads the image of an existing container app (azd image-upsert pattern, 08 §3.5).
// Re-provisioning therefore keeps the image that `azd deploy` set (DEP-04).

@description('True when azd reports that the service resource already exists (SERVICE_<NAME>_RESOURCE_EXISTS).')
param exists bool

@description('Name of the container app.')
param name string

resource existingApp 'Microsoft.App/containerApps@2025-01-01' existing = if (exists) {
  name: name
}

@description('Containers of the existing app, or an empty array.')
output containers array = exists ? existingApp!.properties.template.containers : []
