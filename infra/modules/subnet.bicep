targetScope = 'resourceGroup'

@description('Name of the virtual network the subnets are added to.')
param virtualNetworkName string

@description('Name of the subnet to create.')
param subnetName string

@description('Address range for the subnet. Container Apps needs /27 or larger.')
param addressPrefix string

@description('Optional. Resource ID of a NAT gateway to attach: the template\'s own, or the customer\'s. A subnet PUT without it detaches the one the subnet has.')
param natGatewayId string = ''

@description('Optional. Resource ID of a network security group to attach. A subnet PUT without it detaches the one the subnet has.')
param networkSecurityGroupId string = ''

@description('Optional. Resource ID of a route table to attach. A subnet PUT without it detaches the one the subnet has.')
param routeTableId string = ''

@description('Optional. Service endpoints for the subnet. A subnet PUT replaces the list with this one.')
param serviceEndpoints array = []

@description('Optional. Name of a second, undelegated subnet for the Key Vault private endpoint. Empty when the endpoint is off.')
param keyVaultSubnetName string = ''

@description('Optional. Address range for that subnet, /28 or larger.')
param keyVaultSubnetPrefix string = ''

@description('Optional. Resource ID of a network security group to attach to that subnet.')
param keyVaultSubnetNetworkSecurityGroupId string = ''

@description('Optional. Resource ID of a route table to attach to that subnet.')
param keyVaultSubnetRouteTableId string = ''

@description('Optional. Service endpoints for that subnet.')
param keyVaultSubnetServiceEndpoints array = []

resource virtualNetwork 'Microsoft.Network/virtualNetworks@2024-05-01' existing = {
  name: virtualNetworkName
}

resource bridgeSubnet 'Microsoft.Network/virtualNetworks/subnets@2024-05-01' = {
  parent: virtualNetwork
  name: subnetName
  properties: {
    addressPrefix: addressPrefix
    delegations: [
      {
        name: 'container-apps-environment'
        properties: {
          serviceName: 'Microsoft.App/environments'
        }
      }
    ]
    natGateway: empty(natGatewayId) ? null : {
      id: natGatewayId
    }
    networkSecurityGroup: empty(networkSecurityGroupId) ? null : {
      id: networkSecurityGroupId
    }
    routeTable: empty(routeTableId) ? null : {
      id: routeTableId
    }
    // null, like an absent property, clears the list: the same PUT as before the parameter existed.
    serviceEndpoints: empty(serviceEndpoints) ? null : serviceEndpoints
    // Azure's default; stated so what-if stops predicting Enabled on every redeploy.
    privateEndpointNetworkPolicies: 'Disabled'
  }
}

// A delegated subnet cannot hold a private endpoint NIC, hence a second subnet.
// Created after the bridge subnet: two subnet writes on one network at the same
// time fail with AnotherOperationInProgress.
resource keyVaultSubnet 'Microsoft.Network/virtualNetworks/subnets@2024-05-01' = if (!empty(keyVaultSubnetName)) {
  parent: virtualNetwork
  name: empty(keyVaultSubnetName) ? 'unused' : keyVaultSubnetName
  properties: {
    addressPrefix: keyVaultSubnetPrefix
    networkSecurityGroup: empty(keyVaultSubnetNetworkSecurityGroupId) ? null : {
      id: keyVaultSubnetNetworkSecurityGroupId
    }
    routeTable: empty(keyVaultSubnetRouteTableId) ? null : {
      id: keyVaultSubnetRouteTableId
    }
    serviceEndpoints: empty(keyVaultSubnetServiceEndpoints) ? null : keyVaultSubnetServiceEndpoints
    privateEndpointNetworkPolicies: 'Disabled'
  }
  dependsOn: [
    bridgeSubnet
  ]
}

output subnetId string = bridgeSubnet.id
