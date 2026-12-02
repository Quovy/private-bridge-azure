targetScope = 'resourceGroup'

@description('Name of an existing Azure Container Registry holding the bridge image.')
param registryName string

@description('Principal ID of the identity that gets the role.')
param principalId string

@description('Built-in role definition ID granted on the registry.')
param roleDefinitionId string

resource registry 'Microsoft.ContainerRegistry/registries@2023-11-01-preview' existing = {
  name: registryName
}

resource assignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: registry
  name: guid(registry.id, principalId, roleDefinitionId)
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId(
      'Microsoft.Authorization/roleDefinitions',
      roleDefinitionId
    )
  }
}
