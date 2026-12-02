targetScope = 'resourceGroup'

@description('Azure region for the identity and the deployment script.')
param location string

@description('Tags for every resource.')
param tags object

@description('Customer tags to keep, keyed by resource name. Each resource unions its own set under tags, so a customer key never overrides one the template sets.')
param resourceTags object = {}

@description('Name of the release import identity.')
param identityName string

@description('Name of the bridge Key Vault the token and the import state live in.')
param keyVaultName string

@description('Name of the Key Vault secret holding the pull token.')
param pullTokenSecretName string

@description('Name of the Key Vault secret the import job writes its state to.')
param importStateSecretName string

@description('Password of the pull token. Empty on a redeploy whose token is already stored.')
@secure()
param pullToken string

@description('Name of the pull token.')
param pullTokenName string

@description('Attributes of the pull token secret: exp, the token expiry as a Unix time.')
param pullTokenAttributes object

@description('Name of the deployment script that imports the release.')
param importScriptName string

@description('Registry the release is imported from.')
param sourceRegistry string

@description('Subscription of the customer registry.')
param registrySubscriptionId string

@description('Resource group of the customer registry.')
param registryResourceGroup string

@description('Name of the customer registry.')
param registryName string

@description('One line per image to import: repository, digest, signed or unsigned.')
param imports string

var pullTokenGiven = !empty(pullToken)

// Microsoft-defined, tenant-independent built-in role IDs.
var keyVaultSecretsUserRoleDefinitionId = '4633458b-17de-408a-b874-0445c86b69e6'
var keyVaultSecretsOfficerRoleDefinitionId = 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
var importerRoleDefinitionId = '577a9874-89fd-4f24-9dbd-b5034d0ad23a'

resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: keyVaultName
}

// Its own identity, so the bridge never gets write access to the registry, and the job
// reads one secret and writes another, never the bridge key.
resource importIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: identityName
  location: location
  tags: union(resourceTags[?identityName] ?? {}, tags)
}

// Like bridgeKey, read only here and in the deployment script's secureValue.
resource pullTokenSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = if (pullTokenGiven) {
  parent: keyVault
  name: pullTokenSecretName
  properties: {
    value: pullToken
    contentType: 'Quovy registry pull token ${pullTokenName}'
    attributes: pullTokenAttributes
  }
  tags: union(resourceTags[?pullTokenSecretName] ?? {}, tags)
}

// Written again only with a new token, so a redeploy keeps the job's failure count.
resource importStateSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = if (pullTokenGiven) {
  parent: keyVault
  name: importStateSecretName
  properties: {
    value: '{}'
    contentType: 'Quovy release import state'
  }
  tags: union(resourceTags[?importStateSecretName] ?? {}, tags)
}

resource pullTokenSecretRef 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: keyVault
  name: pullTokenSecretName
}

resource importStateSecretRef 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: keyVault
  name: importStateSecretName
}

// Scoped to single secrets: Key Vault enforces a role assigned at a secret.
resource pullTokenReadAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: pullTokenSecretRef
  name: guid(keyVault.id, pullTokenSecretName, identityName, keyVaultSecretsUserRoleDefinitionId)
  properties: {
    principalId: importIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId(
      'Microsoft.Authorization/roleDefinitions',
      keyVaultSecretsUserRoleDefinitionId
    )
  }
  dependsOn: [
    pullTokenSecret
  ]
}

resource importStateWriteAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: importStateSecretRef
  name: guid(keyVault.id, importStateSecretName, identityName, keyVaultSecretsOfficerRoleDefinitionId)
  properties: {
    principalId: importIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId(
      'Microsoft.Authorization/roleDefinitions',
      keyVaultSecretsOfficerRoleDefinitionId
    )
  }
  dependsOn: [
    importStateSecret
  ]
}

// Container Registry Data Importer and Data Reader: import, plus the pull the job's own image needs.
module registryImportAccess 'registry-access.bicep' = {
  name: 'registry-import-access-${uniqueString(registrySubscriptionId, registryResourceGroup, registryName)}'
  scope: resourceGroup(registrySubscriptionId, registryResourceGroup)
  params: {
    registryName: registryName
    principalId: importIdentity.properties.principalId
    roleDefinitionId: importerRoleDefinitionId
  }
}

// The same copy bridgectl.py import-image makes, done by Azure during the deployment so the
// container app is created from the customer's registry. Without a pull token the
// images must already be there (import-image, or bridgectl.py install).
resource importRelease 'Microsoft.Resources/deploymentScripts@2023-08-01' = if (pullTokenGiven) {
  name: importScriptName
  location: location
  kind: 'AzureCLI'
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${importIdentity.id}': {}
    }
  }
  properties: {
    azCliVersion: '2.77.0'
    timeout: 'PT30M'
    retentionInterval: 'PT1H'
    cleanupPreference: 'OnSuccess'
    environmentVariables: [
      {
        name: 'PULL_TOKEN'
        secureValue: pullToken
      }
      {
        name: 'PULL_TOKEN_NAME'
        value: pullTokenName
      }
      {
        name: 'SOURCE_REGISTRY'
        value: sourceRegistry
      }
      {
        name: 'TARGET_REGISTRY'
        value: registryName
      }
      {
        name: 'TARGET_SUBSCRIPTION'
        value: registrySubscriptionId
      }
      {
        name: 'IMPORTS'
        value: imports
      }
    ]
    scriptContent: loadTextContent('../scripts/import-release.sh')
  }
  tags: union(resourceTags[?importScriptName] ?? {}, tags)
  dependsOn: [
    registryImportAccess
  ]
}
