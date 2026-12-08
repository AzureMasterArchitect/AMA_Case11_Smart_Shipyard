// Reads the image of an existing Container Apps job (azd image-upsert pattern, 08 §3.11).
// Re-provisioning therefore keeps the image that `azd deploy` set (DEP-04).

@description('True when azd reports that the service resource already exists (SERVICE_<NAME>_RESOURCE_EXISTS).')
param exists bool

@description('Name of the Container Apps job.')
param name string

resource existingJob 'Microsoft.App/jobs@2025-01-01' existing = if (exists) {
  name: name
}

@description('Containers of the existing job, or an empty array.')
output containers array = exists ? existingJob!.properties.template.containers : []
