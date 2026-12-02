targetScope = 'resourceGroup'

@description('Azure region for the private endpoint.')
param location string

@description('Tags for every resource.')
param tags object

@description('Customer tags to keep, keyed by resource name. Each resource unions its own set under tags, so a customer key never overrides one the template sets.')
param resourceTags object = {}

@description('Resource ID of the Key Vault the endpoint reaches.')
param keyVaultId string

@description('Resource ID of the virtual network the private DNS zone is linked to.')
param virtualNetworkId string

@description('Resource ID of the undelegated subnet the endpoint sits in.')
param subnetId string

@description('Name of the private endpoint.')
param privateEndpointName string

@description('Name of the zone link to the virtual network.')
param linkName string

var keyVaultPrivateDnsZoneName = 'privatelink.vaultcore.azure.net'

resource keyVaultPrivateDnsZone 'Microsoft.Network/privateDnsZones@2024-06-01' = {
  name: keyVaultPrivateDnsZoneName
  location: 'global'
  tags: union(resourceTags[?keyVaultPrivateDnsZoneName] ?? {}, tags)
}

resource keyVaultPrivateDnsZoneLink 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = {
  parent: keyVaultPrivateDnsZone
  name: linkName
  location: 'global'
  properties: {
    registrationEnabled: false
    virtualNetwork: {
      id: virtualNetworkId
    }
  }
  tags: union(resourceTags[?linkName] ?? {}, tags)
}

resource keyVaultPrivateEndpointResource 'Microsoft.Network/privateEndpoints@2024-05-01' = {
  name: privateEndpointName
  location: location
  properties: {
    subnet: {
      id: subnetId
    }
    privateLinkServiceConnections: [
      {
        name: privateEndpointName
        properties: {
          privateLinkServiceId: keyVaultId
          groupIds: [
            'vault'
          ]
        }
      }
    ]
  }
  tags: union(resourceTags[?privateEndpointName] ?? {}, tags)
}

resource keyVaultPrivateDnsZoneGroup 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2024-05-01' = {
  parent: keyVaultPrivateEndpointResource
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'vault'
        properties: {
          privateDnsZoneId: keyVaultPrivateDnsZone.id
        }
      }
    ]
  }
  dependsOn: [
    keyVaultPrivateDnsZoneLink
  ]
}
