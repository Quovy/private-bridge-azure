targetScope = 'resourceGroup'

@description('Name of the existing Data Collection Rule receiving Quovy bridge audit logs.')
param dcrName string

@description('Principal ID of the identity that gets the role.')
param principalId string

@description('Built-in role definition ID granted on the Data Collection Rule.')
param roleDefinitionId string

resource dcr 'Microsoft.Insights/dataCollectionRules@2023-03-11' existing = {
  name: dcrName
}

resource assignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: dcr
  name: guid(dcr.id, principalId, roleDefinitionId)
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId(
      'Microsoft.Authorization/roleDefinitions',
      roleDefinitionId
    )
  }
}
