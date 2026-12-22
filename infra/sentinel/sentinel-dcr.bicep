targetScope = 'resourceGroup'

@description('Name of the existing Log Analytics / Microsoft Sentinel workspace in this resource group.')
@minLength(4)
@maxLength(63)
param workspaceName string

@description('Azure region for the Data Collection Rule. Must match the Log Analytics workspace region.')
param location string = resourceGroup().location

@description('Name for the Direct Data Collection Rule.')
@minLength(3)
@maxLength(64)
param dcrName string = 'dcr-quovy-bridge-audit'

@description('Custom stream name in the DCR. Must start with Custom- and end with _CL; the custom table name is the suffix after Custom-.')
param streamName string = 'Custom-QuovyBridgeAudit_CL'

@description('Optional. Interactive retention in days for the custom table (4-730). Leave 0 to inherit the workspace default.')
@minValue(0)
@maxValue(730)
param retentionInDays int = 0

@description('Optional. Total retention in days including archive (4-4383). Leave 0 to inherit the workspace default.')
@minValue(0)
@maxValue(4383)
param totalRetentionInDays int = 0

@description('Optional. Resource ID of an existing Data Collection Endpoint for Azure Monitor Private Link Scope (AMPLS) deployments. Leave empty to use the DCR managed endpoint.')
param dataCollectionEndpointId string = ''

@description('Optional. Principal (object) ID of the Quovy Private Bridge user-assigned managed identity. When set, grants Monitoring Metrics Publisher on this DCR only.')
param bridgeIdentityPrincipalId string = ''

@description('Optional. Resource tags applied to the Data Collection Rule.')
param tags object = {}

var streamNameIsValid = startsWith(streamName, 'Custom-') && endsWith(streamName, '_CL') && length(streamName) > 10
var validStreamName = streamNameIsValid
  ? streamName
  : fail('streamName must start with Custom- and end with _CL (for example, Custom-QuovyBridgeAudit_CL)')

var tableName = substring(validStreamName, 7)

var retentionError = 'retentionInDays and totalRetentionInDays must be 0 (workspace default) or at least 4, with totalRetentionInDays >= retentionInDays when both are set'
var retentionIsValid = (retentionInDays == 0 || retentionInDays >= 4) && (totalRetentionInDays == 0 || totalRetentionInDays >= 4) && (retentionInDays == 0 || totalRetentionInDays == 0 || totalRetentionInDays >= retentionInDays)
var validRetentionInDays = retentionIsValid ? retentionInDays : fail(retentionError)
var validTotalRetentionInDays = retentionIsValid ? totalRetentionInDays : fail(retentionError)

var dceSegments = split(toLower(dataCollectionEndpointId), '/')
// Ternaries compile to ARM's lazy if(), preventing out-of-bounds indexing on empty or short IDs.
var dceIdIsValid = empty(dataCollectionEndpointId)
  ? true
  : length(dceSegments) != 9
      ? false
      : empty(dceSegments[0]) && dceSegments[1] == 'subscriptions' && !empty(dceSegments[2]) && dceSegments[3] == 'resourcegroups' && !empty(dceSegments[4]) && dceSegments[5] == 'providers' && dceSegments[6] == 'microsoft.insights' && dceSegments[7] == 'datacollectionendpoints' && !empty(dceSegments[8])
var validDataCollectionEndpointId = dceIdIsValid
  ? dataCollectionEndpointId
  : fail('dataCollectionEndpointId must be a Data Collection Endpoint resource ID (/subscriptions/<id>/resourceGroups/<group>/providers/Microsoft.Insights/dataCollectionEndpoints/<name>), or empty')

// Built-in Monitoring Metrics Publisher role; grants Logs Ingestion API write on this DCR only.
var monitoringMetricsPublisherRoleDefinitionId = '/providers/Microsoft.Authorization/roleDefinitions/3913510d-42f4-4e42-8a64-420c390055eb'

// Shared by both the Log Analytics custom table and the DCR stream declaration so the 21-column contract cannot drift.
var auditColumns = [
  {
    name: 'TimeGenerated'
    type: 'datetime'
  }
  {
    name: 'EventId'
    type: 'string'
  }
  {
    name: 'WorkspaceId'
    type: 'string'
  }
  {
    name: 'BridgeId'
    type: 'string'
  }
  {
    name: 'ActorType'
    type: 'string'
  }
  {
    name: 'ActorId'
    type: 'string'
  }
  {
    name: 'ActorEmail'
    type: 'string'
  }
  {
    name: 'OnBehalfOfEmail'
    type: 'string'
  }
  {
    name: 'ClientIp'
    type: 'string'
  }
  {
    name: 'AgentRunId'
    type: 'string'
  }
  {
    name: 'Action'
    type: 'string'
  }
  {
    name: 'Status'
    type: 'string'
  }
  {
    name: 'IntegrationKind'
    type: 'string'
  }
  {
    name: 'StorageAccount'
    type: 'string'
  }
  {
    name: 'FileShare'
    type: 'string'
  }
  {
    name: 'FilePath'
    type: 'string'
  }
  {
    name: 'DestFilePath'
    type: 'string'
  }
  {
    name: 'Bytes'
    type: 'long'
  }
  {
    name: 'DurationMs'
    type: 'int'
  }
  {
    name: 'CorrelationId'
    type: 'string'
  }
  {
    name: 'Metadata'
    type: 'dynamic'
  }
]

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: workspaceName
}

resource auditTable 'Microsoft.OperationalInsights/workspaces/tables@2022-10-01' = {
  parent: workspace
  name: tableName
  properties: {
    plan: 'Analytics'
    // retentionIsValid rejects 1..3 via fail(); 0 omits the property to inherit workspace default.
    #disable-next-line BCP329
    retentionInDays: validRetentionInDays > 0 ? validRetentionInDays : null
    #disable-next-line BCP329
    totalRetentionInDays: validTotalRetentionInDays > 0 ? validTotalRetentionInDays : null
    schema: {
      name: tableName
      columns: auditColumns
    }
  }
}

resource dcr 'Microsoft.Insights/dataCollectionRules@2023-03-11' = {
  name: dcrName
  location: location
  // Direct DCRs use a built-in ingestion endpoint and cannot be combined with a custom DCE (AMPLS).
  kind: empty(validDataCollectionEndpointId) ? 'Direct' : null
  tags: tags
  properties: {
    description: 'Direct Logs Ingestion DCR for Quovy Private Bridge audit events.'
    dataCollectionEndpointId: empty(validDataCollectionEndpointId) ? null : validDataCollectionEndpointId
    streamDeclarations: {
      '${validStreamName}': {
        columns: auditColumns
      }
    }
    destinations: {
      logAnalytics: [
        {
          workspaceResourceId: workspace.id
          name: 'sentinel-workspace'
        }
      ]
    }
    dataFlows: [
      {
        streams: [
          validStreamName
        ]
        destinations: [
          'sentinel-workspace'
        ]
        transformKql: 'source | extend TimeGenerated = todatetime(TimeGenerated)'
        outputStream: validStreamName
      }
    ]
  }
  dependsOn: [
    auditTable
  ]
}

resource dcrPublisherRoleAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(bridgeIdentityPrincipalId)) {
  name: guid(dcr.id, bridgeIdentityPrincipalId, monitoringMetricsPublisherRoleDefinitionId)
  scope: dcr
  properties: {
    roleDefinitionId: '${subscription().id}${monitoringMetricsPublisherRoleDefinitionId}'
    principalId: bridgeIdentityPrincipalId
    principalType: 'ServicePrincipal'
  }
}

output workspaceResourceId string = workspace.id
output sentinelLogsEndpoint string = empty(validDataCollectionEndpointId)
  ? dcr.properties.endpoints.logsIngestion
  : reference(validDataCollectionEndpointId, '2023-03-11').logsIngestion.endpoint
output sentinelDcrImmutableId string = dcr.properties.immutableId
output sentinelDcrResourceId string = dcr.id
output sentinelStreamName string = validStreamName
