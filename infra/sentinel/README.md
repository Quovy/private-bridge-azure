# Microsoft Sentinel DCR & KQL Hunting Pack

Standalone, zero-secret Bicep template for Security / SOC teams who own the Microsoft Sentinel Log Analytics workspace in a separate resource group or subscription from the Quovy Private Bridge deployment.

Deploying `sentinel-dcr.bicep` creates:

1. Custom Analytics table **`QuovyBridgeAudit_CL`** (locked 21-column schema) in your existing Log Analytics / Microsoft Sentinel workspace.
2. Direct Data Collection Rule (**`Microsoft.Insights/dataCollectionRules`**, `kind: 'Direct'`) for the Azure Monitor Logs Ingestion API — no workspace shared keys or `listKeys()`.
3. Optional **`Monitoring Metrics Publisher`** (`roleDefinitions/3913510d-42f4-4e42-8a64-420c390055eb`) RBAC assignment scoped strictly to the DCR when `bridgeIdentityPrincipalId` is provided.

---

## 1. Deploy the Table & Direct DCR

Run against the resource group containing your Microsoft Sentinel workspace. The caller needs `Microsoft.OperationalInsights/workspaces/tables/write`, `Microsoft.Insights/dataCollectionRules/write`, and (if passing `bridgeIdentityPrincipalId`) `Microsoft.Authorization/roleAssignments/write` on that resource group.

### Option A: Public `AzureMonitor` service-tag mode (default)

Uses the Direct DCR's managed Logs Ingestion endpoint. The Private Bridge subnet only needs outbound HTTPS (`443`) to the `AzureMonitor` service tag.

```bash
az deployment group create \
  --resource-group rg-sentinel \
  --name quovy-bridge-sentinel-dcr \
  --template-file infra/sentinel/sentinel-dcr.bicep \
  --parameters \
    workspaceName=law-sentinel \
    dcrName=dcr-quovy-bridge-audit \
    bridgeIdentityPrincipalId=00000000-0000-0000-0000-000000000000 \
  --query properties.outputs
```

Omit `bridgeIdentityPrincipalId` if the bridge managed identity does not exist yet, then re-run the same deployment (or assign `Monitoring Metrics Publisher` on the DCR resource) once the bridge operator sends you `identityPrincipalId`.

### Option B: Private Link / AMPLS mode

Pass your existing Data Collection Endpoint (`Microsoft.Insights/dataCollectionEndpoints`) linked to your Azure Monitor Private Link Scope (AMPLS):

```bash
az deployment group create \
  --resource-group rg-sentinel \
  --name quovy-bridge-sentinel-dcr \
  --template-file infra/sentinel/sentinel-dcr.bicep \
  --parameters \
    workspaceName=law-sentinel \
    dcrName=dcr-quovy-bridge-audit \
    dataCollectionEndpointId=/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-sentinel/providers/Microsoft.Insights/dataCollectionEndpoints/dce-sentinel \
    bridgeIdentityPrincipalId=00000000-0000-0000-0000-000000000000 \
  --query properties.outputs
```

### Outputs to hand back to the Private Bridge operator

| Output | Purpose |
| --- | --- |
| `sentinelLogsEndpoint` | Logs Ingestion endpoint URL (DCR managed endpoint, or the AMPLS DCE `logsIngestion.endpoint` when `dataCollectionEndpointId` is set) |
| `sentinelDcrImmutableId` | DCR immutable ID (`dcr-...`) used by the Logs Ingestion API path |
| `sentinelStreamName` | Stream name (`Custom-QuovyBridgeAudit_CL` by default) |
| `sentinelDcrResourceId` | ARM resource ID of the DCR (for RBAC auditing or later role assignment) |
| `workspaceResourceId` | ARM resource ID of the Sentinel Log Analytics workspace |

Optional retention overrides: set `retentionInDays` (`4`–`730`) and/or `totalRetentionInDays` (`4`–`4383`). Leave both at `0` to inherit the workspace default.

---

## 2. Enable Companion Native Azure Diagnostics

`QuovyBridgeAudit_CL` records Quovy-layer identity (`ActorEmail`, `OnBehalfOfEmail`, `ClientIp`, `AgentRunId`, `Action`, `Status`, `FilePath`). Enabling native Azure platform logs into the same Sentinel workspace gives end-to-end correlation from Quovy user to storage operation and network flow.

### Azure Files (`StorageFileLogs`)

Send `StorageRead`, `StorageWrite`, and `StorageDelete` logs from each storage account's `fileServices/default` resource to the Sentinel workspace:

```bash
az monitor diagnostic-settings create \
  --name send-file-logs-to-sentinel \
  --resource /subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-storage/providers/Microsoft.Storage/storageAccounts/stexamplefiles/fileServices/default \
  --workspace /subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-sentinel/providers/Microsoft.OperationalInsights/workspaces/law-sentinel \
  --logs '[
    {"category":"StorageRead","enabled":true},
    {"category":"StorageWrite","enabled":true},
    {"category":"StorageDelete","enabled":true}
  ]'
```

### VNet Flow Logs & Traffic Analytics (`NTANetAnalytics`)

Enable VNet Flow Logs with Traffic Analytics on the virtual network (or subnets) hosting the Private Bridge subnet (for example `10.0.250.0/27`) and any Private Endpoint subnets:

```bash
az network watcher flow-log create \
  --name fl-quovy-bridge-vnet \
  --location eastus2 \
  --vnet /subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-network/providers/Microsoft.Network/virtualNetworks/vnet-internal \
  --storage-account /subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-sentinel/providers/Microsoft.Storage/storageAccounts/stflowlogs \
  --workspace /subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-sentinel/providers/Microsoft.OperationalInsights/workspaces/law-sentinel \
  --traffic-analytics true \
  --interval 10 \
  --enabled true
```

---

## 3. Microsoft Sentinel KQL Hunting & Analytics Pack

### A. Azure Files share/folder/file access & policy denials by Quovy user and `ClientIp`

```kql
// Recent Azure Files activity and policy denials attributed to Quovy users
QuovyBridgeAudit_CL
| where TimeGenerated > ago(24h)
| where isnotempty(StorageAccount) or isnotempty(FileShare) or IntegrationKind == "azure-files"
| summarize
    Events = count(),
    Denied = countif(Status in~ ("denied", "blocked", "forbidden")),
    Errors = countif(Status =~ "error"),
    TotalBytes = sum(Bytes),
    SamplePaths = make_set(FilePath, 5)
    by ActorEmail, OnBehalfOfEmail, ClientIp, StorageAccount, FileShare, Action, Status
| order by Denied desc, Events desc
```

```kql
// Alerting query: repeated policy denials from a single user or ClientIp
QuovyBridgeAudit_CL
| where TimeGenerated > ago(1h)
| where Status in~ ("denied", "blocked", "forbidden")
| summarize
    DeniedCount = count(),
    Actions = make_set(Action, 10),
    Paths = make_set(FilePath, 10),
    Bridges = make_set(BridgeId, 5)
    by ActorEmail, OnBehalfOfEmail, ClientIp, StorageAccount, FileShare
| where DeniedCount >= 5
| order by DeniedCount desc
```

### B. Join `QuovyBridgeAudit_CL` with `StorageFileLogs` (`CallerIpAddress` + `OperationName`)

Correlates Quovy user-level audit events with Azure Storage `StorageFileLogs` within a sliding ±60-second window on storage account and share name.

```kql
let lookback = 24h;
let bridgeEvents = QuovyBridgeAudit_CL
    | where TimeGenerated > ago(lookback)
    | where isnotempty(StorageAccount)
    | extend
        TimeBucket = bin(TimeGenerated, 1m),
        StorageAccountLower = tolower(StorageAccount),
        FileShareLower = tolower(FileShare)
    | project
        TimeGenerated,
        TimeBucket,
        StorageAccountLower,
        FileShareLower,
        ActorEmail,
        OnBehalfOfEmail,
        ClientIp,
        Action,
        Status,
        StorageAccount,
        FileShare,
        FilePath,
        Bytes,
        CorrelationId;
let storageEvents = StorageFileLogs
    | where TimeGenerated > ago(lookback)
    | extend
        StorageTime = TimeGenerated,
        StorageAccountLower = tolower(AccountName),
        FileShareLower = tolower(tostring(split(trim_start("/", ObjectKey), "/")[1])),
        TimeBucket = pack_array(bin(TimeGenerated, 1m) - 1m, bin(TimeGenerated, 1m), bin(TimeGenerated, 1m) + 1m)
    | mv-expand TimeBucket to typeof(datetime)
    | project
        StorageTime,
        TimeBucket,
        StorageAccountLower,
        FileShareLower,
        CallerIpAddress,
        OperationName,
        StatusCode,
        StatusText;
bridgeEvents
| join kind=inner (storageEvents) on TimeBucket, StorageAccountLower, FileShareLower
| where abs(datetime_diff("second", TimeGenerated, StorageTime)) <= 60
| project
    TimeGenerated,
    ActorEmail,
    OnBehalfOfEmail,
    ClientIp,
    BridgeAction = Action,
    BridgeStatus = Status,
    StorageAccount,
    FileShare,
    FilePath,
    CallerIpAddress,
    OperationName,
    StatusCode,
    StatusText,
    Bytes,
    CorrelationId
| order by TimeGenerated desc
```

### C. Join `ContainerAppConsoleLogs` and `NTANetAnalytics` (`SrcIp -> DestIp:DestPort` + NSG drops)

Correlates Private Bridge container logs with VNet Flow Logs (`NTANetAnalytics`) from the bridge subnet (`10.0.250.0/27` in this example) to investigate egress destinations and NSG drops.

```kql
let lookback = 6h;
let bridgeSubnetCidr = "10.0.250.0/27";
let netFlows = NTANetAnalytics
    | where TimeGenerated > ago(lookback)
    | where SubType == "FlowLog"
    | where ipv4_is_in_range(SrcIp, bridgeSubnetCidr)
    | extend IsDropped = FlowStatus =~ "D" or DeniedInFlows > 0 or DeniedOutFlows > 0
    | project
        FlowTime = TimeGenerated,
        TimeBucket = bin(TimeGenerated, 5m),
        SrcIp,
        DestIp,
        DestPort,
        L4Protocol,
        FlowStatus,
        IsDropped,
        NSGRules,
        AllowedOutFlows,
        DeniedOutFlows;
let appLogs = ContainerAppConsoleLogs
    | where TimeGenerated > ago(lookback)
    | where ContainerAppName contains "quovy-bridge"
    | summarize
        LogLines = count(),
        SampleLog = take_any(Log)
        by TimeBucket = bin(TimeGenerated, 5m), ContainerAppName, RevisionName;
netFlows
| join kind=leftouter (appLogs) on TimeBucket
| project
    FlowTime,
    ContainerAppName,
    SrcIp,
    DestIp,
    DestPort,
    L4Protocol,
    FlowStatus,
    IsDropped,
    NSGRules,
    AllowedOutFlows,
    DeniedOutFlows,
    LogLines,
    SampleLog
| order by IsDropped desc, FlowTime desc
```

### D. Key Vault `AzureDiagnostics` `SecretGet` audit

Tracks every secret read on the Private Bridge Key Vault (bridge key, pull token, SMB or database credentials) and highlights non-success reads or unexpected caller IPs.

```kql
AzureDiagnostics
| where TimeGenerated > ago(24h)
| where ResourceProvider == "MICROSOFT.KEYVAULT"
| where OperationName == "SecretGet"
| extend SecretName = tostring(split(id_s, "/")[4])
| project
    TimeGenerated,
    KeyVault = Resource,
    SecretName,
    CallerIPAddress,
    CallerIdentity = coalesce(tostring(identity_claim_oid_g), tostring(identity_claim_appid_g), identity_claim_upn_s),
    ResultType,
    ResultSignature,
    httpStatusCode_d,
    CorrelationId
| order by TimeGenerated desc
```

---

## 4. `QuovyBridgeAudit_CL` Schema Reference

| # | Column | Type |
| --- | --- | --- |
| 1 | `TimeGenerated` | `datetime` |
| 2 | `EventId` | `string` |
| 3 | `WorkspaceId` | `string` |
| 4 | `BridgeId` | `string` |
| 5 | `ActorType` | `string` |
| 6 | `ActorId` | `string` |
| 7 | `ActorEmail` | `string` |
| 8 | `OnBehalfOfEmail` | `string` |
| 9 | `ClientIp` | `string` |
| 10 | `AgentRunId` | `string` |
| 11 | `Action` | `string` |
| 12 | `Status` | `string` |
| 13 | `IntegrationKind` | `string` |
| 14 | `StorageAccount` | `string` |
| 15 | `FileShare` | `string` |
| 16 | `FilePath` | `string` |
| 17 | `DestFilePath` | `string` |
| 18 | `Bytes` | `long` |
| 19 | `DurationMs` | `int` |
| 20 | `CorrelationId` | `string` |
| 21 | `Metadata` | `dynamic` |
