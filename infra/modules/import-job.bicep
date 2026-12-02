targetScope = 'resourceGroup'

@description('Azure region for the job.')
param location string

@description('Tags for every resource.')
param tags object

@description('Customer tags to keep, keyed by resource name. Each resource unions its own set under tags, so a customer key never overrides one the template sets.')
param resourceTags object = {}

@description('Name of the job.')
param jobName string

@description('Name of the release import identity the job runs as.')
param identityName string

@description('Resource ID of the bridge Container Apps environment.')
param environmentId string

@description('Name of the bridge container app the job upgrades.')
param containerAppName string

@description('Release import job image, pinned by digest, in the customer registry.')
param image string

@description('Login server of the customer registry.')
param registryLoginServer string

@description('Resource ID of the customer registry the job imports into.')
param containerRegistryResourceId string

@description('Name of the bridge Key Vault.')
param keyVaultName string

@description('Name of the Key Vault secret holding the pull token.')
param pullTokenSecretName string

@description('Name of the pull token.')
param pullTokenName string

@description('Name of the Key Vault secret the job writes its state to.')
param importStateSecretName string

@description('Registry the job imports from.')
param sourceRegistry string

@description('Repository in sourceRegistry the job follows.')
param releaseRepository string

@description('Tag in releaseRepository that names the current release.')
param releaseTag string

@description('Let the job move the bridge onto each release it imports.')
param autoUpgrade bool

@description('Outbound proxy (HTTPS_PROXY); empty means none.')
param httpsProxy string

@description('Hosts reached directly, bypassing the proxy (NO_PROXY).')
param noProxy string

@description('The bridge app\'s custom-ca secret; empty without customCaCertificate.')
param customCaSecrets array

@description('Secret volumes for the custom CA chain.')
param customCaVolumes array

@description('Mounts of the custom CA chain.')
param customCaVolumeMounts array

@description('Path of the mounted chain (CUSTOM_CA_FILE); empty means none.')
param customCaFile string

// Microsoft-defined, tenant-independent built-in role ID.
var containerAppsContributorRoleDefinitionId = '358470bc-b998-42bd-ab17-a7e34c199c0f'

resource importIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: identityName
}

resource bridgeApp 'Microsoft.App/containerApps@2024-03-01' existing = {
  name: containerAppName
}

// Runs in the bridge environment, so it reaches the vault the way the bridge does.
// Its image holds the trust root (the signing identity it verifies against) and is
// changed only by a deployment, never by the job itself.
resource importJob 'Microsoft.App/jobs@2024-03-01' = {
  name: jobName
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${importIdentity.id}': {}
    }
  }
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Schedule'
      replicaTimeout: 1800
      replicaRetryLimit: 0
      scheduleTriggerConfig: {
        cronExpression: '17 * * * *'
        parallelism: 1
        replicaCompletionCount: 1
      }
      secrets: customCaSecrets
      registries: [
        {
          server: registryLoginServer
          identity: importIdentity.id
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'quovy-bridge-import'
          image: image
          env: [
            {
              name: 'AZURE_CLIENT_ID'
              value: importIdentity.properties.clientId
            }
            {
              name: 'VAULT_NAME'
              value: keyVaultName
            }
            {
              name: 'PULL_TOKEN_SECRET'
              value: pullTokenSecretName
            }
            {
              name: 'PULL_TOKEN_NAME'
              value: pullTokenName
            }
            {
              name: 'STATE_SECRET'
              value: importStateSecretName
            }
            {
              name: 'SOURCE_REGISTRY'
              value: sourceRegistry
            }
            {
              name: 'RELEASE_REPOSITORY'
              value: releaseRepository
            }
            {
              name: 'RELEASE_TAG'
              value: releaseTag
            }
            {
              name: 'TARGET_REGISTRY_ID'
              value: containerRegistryResourceId
            }
            {
              name: 'CONTAINER_APP_ID'
              value: bridgeApp.id
            }
            {
              name: 'CONTAINER_NAME'
              value: 'quovy-bridge'
            }
            {
              name: 'AUTO_UPGRADE'
              value: autoUpgrade ? 'true' : 'false'
            }
            {
              name: 'MAX_FAILURES'
              value: '3'
            }
            {
              name: 'TOKEN_WARN_DAYS'
              value: '7'
            }
            // Same outbound path as the bridge, to quovybridge.azurecr.io and Sigstore; empty means none.
            {
              name: 'HTTPS_PROXY'
              value: httpsProxy
            }
            {
              name: 'NO_PROXY'
              value: noProxy
            }
            {
              name: 'CUSTOM_CA_FILE'
              value: customCaFile
            }
          ]
          volumeMounts: customCaVolumeMounts
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
        }
      ]
      volumes: customCaVolumes
    }
  }
  tags: union(resourceTags[?jobName] ?? {}, tags)
}

// Only with autoUpgrade, and only on the bridge app: the job changes its image.
resource importRollAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (autoUpgrade) {
  scope: bridgeApp
  name: guid(bridgeApp.id, identityName, containerAppsContributorRoleDefinitionId)
  properties: {
    principalId: importIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId(
      'Microsoft.Authorization/roleDefinitions',
      containerAppsContributorRoleDefinitionId
    )
  }
}
