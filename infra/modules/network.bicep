targetScope = 'resourceGroup'

@description('Azure region for the network resources.')
param location string

@description('Tags for every resource.')
param tags object

@description('Customer tags to keep, keyed by resource name. Each resource unions its own set under tags, so a customer key never overrides one the template sets.')
param resourceTags object = {}

@description('true: add the subnets to an existing network (virtualNetworkResourceId). false: create vnetName.')
param useExistingNetwork bool

@description('Resource ID of the existing virtual network. Used only when useExistingNetwork is true.')
param virtualNetworkResourceId string

@description('Name of the virtual network to create. Used only when useExistingNetwork is false.')
param vnetName string

@description('Address space for the new virtual network.')
param vnetAddressPrefix string

@description('Name of the bridge subnet, delegated to Microsoft.App/environments.')
param subnetName string

@description('Address range for the bridge subnet.')
param bridgeSubnetPrefix string

@description('Resource ID of the network security group on the bridge subnet, or empty for none.')
param networkSecurityGroupId string

@description('Resource ID of the route table on the bridge subnet, or empty for none.')
param routeTableId string

@description('Service endpoints on the bridge subnet.')
param serviceEndpoints array

@description('Add a NAT gateway and public IP to the bridge subnet.')
param staticEgressIp bool

@description('Resource ID of your NAT gateway on the bridge subnet, or empty. main.bicep refuses it with staticEgressIp.')
param natGatewayId string

@description('Name of the NAT gateway. Used only when staticEgressIp is true.')
param natGatewayName string

@description('Name of the public IP. Used only when staticEgressIp is true.')
param egressIpName string

@description('Add the undelegated subnet the Key Vault private endpoint sits in.')
param keyVaultPrivateEndpoint bool

@description('Name of that subnet.')
param keyVaultSubnetName string

@description('Address range for that subnet.')
param keyVaultSubnetPrefix string

@description('Resource ID of the network security group on that subnet, or empty for none.')
param keyVaultSubnetNetworkSecurityGroupId string

@description('Resource ID of the route table on that subnet, or empty for none.')
param keyVaultSubnetRouteTableId string

@description('Service endpoints on that subnet.')
param keyVaultSubnetServiceEndpoints array

var vnetIdSegments = split(virtualNetworkResourceId, '/')
var vnetSubscriptionId = useExistingNetwork ? vnetIdSegments[2] : subscription().subscriptionId
var vnetResourceGroup = useExistingNetwork ? vnetIdSegments[4] : resourceGroup().name
var subnetVnetName = useExistingNetwork ? last(vnetIdSegments) : vnetName

resource egressIp 'Microsoft.Network/publicIPAddresses@2024-05-01' = if (staticEgressIp) {
  name: egressIpName
  location: location
  sku: {
    name: 'Standard'
  }
  properties: {
    publicIPAllocationMethod: 'Static'
    publicIPAddressVersion: 'IPv4'
  }
  tags: union(resourceTags[?egressIpName] ?? {}, tags)
}

resource natGateway 'Microsoft.Network/natGateways@2024-05-01' = if (staticEgressIp) {
  name: natGatewayName
  location: location
  sku: {
    name: 'Standard'
  }
  properties: {
    publicIpAddresses: [
      {
        id: egressIp.id
      }
    ]
  }
  tags: union(resourceTags[?natGatewayName] ?? {}, tags)
}

var subnetNatGatewayId = staticEgressIp ? natGateway.id : natGatewayId

// No inline subnets: a vnet PUT that carries them replaces the whole list, which
// deletes or fails on (SubnetInUse) any subnet the customer added. Without the
// property Azure keeps the subnets it has (measured on virtualNetworks@2024-05-01
// on a rehearsal install, 2026-11-03; re-measure on an API bump), and the module
// below writes ours.
resource virtualNetwork 'Microsoft.Network/virtualNetworks@2024-05-01' = if (!useExistingNetwork) {
  name: vnetName
  location: location
  properties: {
    addressSpace: {
      addressPrefixes: [
        vnetAddressPrefix
      ]
    }
  }
  tags: union(resourceTags[?vnetName] ?? {}, tags)
}

// Both modes write the subnets here, in the network's own resource group
// (an existing network usually lives in another one).
module bridgeSubnets 'subnet.bicep' = {
  name: 'bridge-subnet-${uniqueString(virtualNetworkResourceId, subnetName)}'
  scope: resourceGroup(vnetSubscriptionId, vnetResourceGroup)
  params: {
    virtualNetworkName: subnetVnetName
    subnetName: subnetName
    addressPrefix: bridgeSubnetPrefix
    natGatewayId: subnetNatGatewayId
    networkSecurityGroupId: networkSecurityGroupId
    routeTableId: routeTableId
    serviceEndpoints: serviceEndpoints
    keyVaultSubnetName: keyVaultPrivateEndpoint ? keyVaultSubnetName : ''
    keyVaultSubnetPrefix: keyVaultPrivateEndpoint ? keyVaultSubnetPrefix : ''
    keyVaultSubnetNetworkSecurityGroupId: keyVaultPrivateEndpoint ? keyVaultSubnetNetworkSecurityGroupId : ''
    keyVaultSubnetRouteTableId: keyVaultPrivateEndpoint ? keyVaultSubnetRouteTableId : ''
    keyVaultSubnetServiceEndpoints: keyVaultPrivateEndpoint ? keyVaultSubnetServiceEndpoints : []
  }
  dependsOn: [
    virtualNetwork
  ]
}

output egressIp string = staticEgressIp ? egressIp!.properties.ipAddress : ''
