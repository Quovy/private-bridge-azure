targetScope = 'resourceGroup'

@description('Prefix for every resource name. 3-20 lowercase letters, numbers, or hyphens; starts with a letter, ends with a letter or number, no consecutive hyphens.')
@minLength(3)
@maxLength(20)
param baseName string = 'quovy-bridge'

@description('Azure region for the bridge. Defaults to the resource group location.')
param location string = resourceGroup().location

@description('existing: add a bridge subnet to a network you already have. new: create a small network you peer yourself.')
@allowed([
  'existing'
  'new'
])
param networkMode string = 'existing'

@description('Resource ID of your existing virtual network. Required when networkMode is existing.')
param virtualNetworkResourceId string = ''

@description('Address space for the new virtual network. Used only when networkMode is new.')
param vnetAddressPrefix string = '10.0.0.0/16'

@description('Unused range inside the network for the bridge subnet. Must be /27 or larger and able to reach the allowed addresses.')
param bridgeSubnetPrefix string = '10.0.250.0/27'

@description('Optional. Resource ID of your network security group for the bridge subnet. A deployment that omits it detaches the subnet\'s group; bridgectl redeploy passes the one attached now.')
param networkSecurityGroupId string = ''

@description('Optional. Resource ID of your route table for the bridge subnet, such as one sending egress through your firewall. A deployment that omits it detaches the subnet\'s route table; bridgectl redeploy passes the one attached now.')
param routeTableId string = ''

@description('Optional. Service endpoints on the bridge subnet, each { service, locations }. A deployment writes the list it is given; bridgectl redeploy passes the ones on the subnet now.')
param serviceEndpoints array = []

@description('Published bridge image, pinned by digest. Override to use a copy imported into your own registry.')
param containerImage string

@description('Deploy an image reference without a @sha256 digest. For rehearsals only; a release is always pinned.')
param allowUnpinnedImage bool = false

@description('Optional. Resource ID of a private Azure Container Registry holding the image. Leave empty when the image is publicly pullable.')
param containerRegistryResourceId string = ''

@description('Address of the Quovy bridge endpoint the bridge connects to.')
param quovyApiUrl string = 'https://bridge.quovy.com'

@description('Addresses the bridge may reach: https://host[:port][/path] (or http://), mysql://host[:port][/database], rdp://host[:port], smb://server[:port]/share[/folder], kv://vault/secret. Empty to connect idle and add addresses later with bridgectl (bridge 0.11.6+).')
param allowedAddresses array = []

@description('Replicas to run once the bridge has its key.')
@minValue(1)
@maxValue(5)
param replicas int = 2

@description('The bridge key shown in Quovy (starts with qbr_). Written to the Key Vault as quovy-bridge-key; never kept in deployment history. Leave empty on a redeploy whose key is already stored.')
@secure()
param bridgeKey string = ''

@description('true when the bridge key is already stored in the Key Vault (an update). With neither this nor bridgeKey the bridge is parked until bridgectl set-key.')
param keyStored bool = false

@description('true when bridgectl set-database-credentials has stored database sign-in credentials in the Key Vault (an update); false on a first install.')
param databaseCredentialsStored bool = false

@description('Optional. JSON object mapping an origin to the Entra scope the bridge requests for it (BRIDGE_AZURE_IDENTITY_SCOPES).')
param azureIdentityScopes string = ''

@description('Optional. BRIDGE_SMB_CREDENTIALS: file server logins as JSON whose passwords are Key Vault secrets ({"smb://server":{"user":"…","passwordSecret":"kv://vault/secret"}}). Written by bridgectl smb-login; bridge 0.10.0+.')
param smbCredentials string = ''

@description('Optional. Outbound proxy for the bridge (HTTPS_PROXY).')
param httpsProxy string = ''

@description('Optional. Comma-separated hosts the bridge reaches directly, bypassing the proxy (NO_PROXY).')
param noProxy string = ''

@description('Add a NAT gateway and public IP so the bridge always leaves from one address you can firewall. Without it the bridge still has outbound access, from Azure addresses that change.')
param staticEgressIp bool = false

@description('Optional. Resource ID of your NAT gateway for the bridge subnet. Leave it empty with staticEgressIp, which attaches the template\'s own; setting both fails the deployment. A deployment that omits it detaches the subnet\'s gateway; bridgectl redeploy passes the one attached now.')
param natGatewayId string = ''

@description('Optional resource ID of an existing Log Analytics or Microsoft Sentinel workspace (/subscriptions/.../resourceGroups/.../providers/Microsoft.OperationalInsights/workspaces/<name>). Leave empty to create <baseName>-logs in this resource group.')
param logAnalyticsWorkspaceResourceId string = ''

@description('How long Log Analytics keeps the bridge logs. Used only when creating a new workspace (logAnalyticsWorkspaceResourceId is empty).')
param logRetentionDays int = 90

@description('Optional. Data Collection Endpoint (DCE) or DCR Logs Ingestion URI for Microsoft Sentinel audit export (https://<host>.monitor.azure.com). Set together with sentinelDcrImmutableId.')
param sentinelLogsEndpoint string = ''

@description('Optional. Immutable ID of the Microsoft Sentinel Data Collection Rule (dcr-<32 lowercase hex characters>). Set together with sentinelLogsEndpoint.')
param sentinelDcrImmutableId string = ''

@description('Optional. Custom Logs Ingestion API stream name for Microsoft Sentinel audit export (Custom-<name>_CL). Used only when sentinelLogsEndpoint and sentinelDcrImmutableId are set.')
param sentinelStreamName string = 'Custom-QuovyBridgeAudit_CL'

@description('Optional. Resource ID of the Microsoft Sentinel Data Collection Rule (/subscriptions/.../resourceGroups/.../providers/Microsoft.Insights/dataCollectionRules/<name>) so the template grants the bridge identity Monitoring Metrics Publisher on it. Leave empty if a SOC admin grants the role separately.')
param sentinelDcrResourceId string = ''

@description('Reach the Key Vault only through a private endpoint: closes its public endpoint, adds a vault subnet, a private endpoint and a privatelink.vaultcore.azure.net zone linked to the network.')
param keyVaultPrivateEndpoint bool = false

@description('Unused range inside the network for the vault private endpoint. /28 or larger. Used only when keyVaultPrivateEndpoint is true.')
param keyVaultSubnetPrefix string = '10.0.250.32/28'

@description('Optional. Resource ID of your network security group for the vault subnet. Used only when keyVaultPrivateEndpoint is true. A deployment that omits it detaches the subnet\'s group; bridgectl redeploy passes the one attached now.')
param keyVaultSubnetNetworkSecurityGroupId string = ''

@description('Optional. Resource ID of your route table for the vault subnet. Used only when keyVaultPrivateEndpoint is true. A deployment that omits it detaches the subnet\'s route table; bridgectl redeploy passes the one attached now.')
param keyVaultSubnetRouteTableId string = ''

@description('Optional. Service endpoints on the vault subnet, each { service, locations }. Used only when keyVaultPrivateEndpoint is true. A deployment writes the list it is given; bridgectl redeploy passes the ones on the subnet now.')
param keyVaultSubnetServiceEndpoints array = []

@description('Protect the Key Vault from being purged during its soft-delete window. Cannot be turned off later; a reinstall with the same baseName then waits out the 7-day window.')
param enablePurgeProtection bool = false

@description('Optional. PEM certificate chain of a private certificate authority (a TLS-inspecting firewall, for example). Mounted at /etc/quovy/ca.pem and trusted through NODE_EXTRA_CA_CERTS.')
param customCaCertificate string = ''

@description('Port the bridge serves GET /healthz on (BRIDGE_HEALTH_PORT) for its liveness probe. Needs bridge 0.7.0 or later; 0 turns the endpoint and the probe off for an older image.')
@minValue(0)
@maxValue(65535)
param healthPort int = 8080

@description('true when bridgectl set-datadog-key has stored a Datadog API key in the Key Vault: runs the metrics-only Datadog agent beside the bridge.')
param datadogApiKeyStored bool = false

@description('Run the metrics-only Datadog agent beside the bridge, reporting with the key Quovy sends the bridge when it connects. It sends nothing until Quovy sends one. A key stored with bridgectl set-datadog-key takes precedence.')
param datadogAgent bool = true

@description('Datadog site the agent reports to, such as datadoghq.com or datadoghq.eu.')
@allowed([
  'datadoghq.com'
  'us3.datadoghq.com'
  'us5.datadoghq.com'
  'datadoghq.eu'
  'ap1.datadoghq.com'
  'ap2.datadoghq.com'
  'ddog-gov.com'
])
param datadogSite string = 'datadoghq.com'

@description('Datadog agent image, pinned by digest, in the same registry as the bridge image. Used only when datadogApiKeyStored is true.')
param datadogAgentImage string = ''

@description('Extra Datadog host tags, space-separated. bridgectl set-datadog-key sets the bridge and workspace ids.')
param datadogTags string = ''

@description('Name of the pull token Quovy issued for quovybridge.azurecr.io, sent with its 1Password share link. Needed with pullToken.')
param pullTokenName string = ''

@description('Password of the pull token, from the 1Password share link Quovy sent. With it the deployment imports the release into your registry and adds a job that imports new releases. Written to the Key Vault as quovy-bridge-pull-token; never kept in deployment history. Leave empty on a redeploy whose token is already stored.')
@secure()
param pullToken string = ''

@description('Expiry date of the pull token (YYYY-MM-DD, UTC), as Quovy sent it. Set on the Key Vault secret so the import job warns 7 days before. Needed with pullToken.')
param pullTokenExpiry string = ''

@description('true when the pull token is already in the Key Vault (an update): keeps the import job without writing the token again.')
param pullTokenStored bool = false

@description('Release import job image, pinned by digest, in the same registry as the bridge image. Used only with a pull token.')
param importJobImage string = ''

@description('Let the import job move the bridge onto each release it imports. Off: it only imports, and bridgectl.py upgrade moves the bridge.')
param autoUpgrade bool = false

@description('Repository in the Quovy registry the import job follows. Rehearsals only.')
param releaseRepository string = 'quovy-bridge'

@description('Tag in releaseRepository that names the current release. Rehearsals only.')
param releaseTag string = 'stable'

@description('Optional. Tags to keep on each resource, as an object keyed by resource name ({"quovy-bridge-logs": {"team": "ops"}}). Each resource\'s own tags win on a key clash, so this never overrides workload (or the container app\'s replicas/keyStored/databaseCredentialsStored/datadogApiKeyStored). bridgectl redeploy passes the tags already on each resource through it, so a redeploy never drops a tag a customer added.')
param resourceTags object = {}

var useExistingNetwork = networkMode == 'existing'

var usePrivateRegistry = !empty(containerRegistryResourceId)
var registryIdSegments = split(containerRegistryResourceId, '/')
var registrySubscriptionId = usePrivateRegistry ? registryIdSegments[2] : subscription().subscriptionId
var registryResourceGroup = usePrivateRegistry ? registryIdSegments[4] : resourceGroup().name
var registryName = usePrivateRegistry ? last(registryIdSegments) : 'unused'

// Taken from the image reference rather than the conditional module's output:
// referencing that output would evaluate even on the public-registry path,
// where the module is never deployed.
var registryLoginServer = usePrivateRegistry ? split(containerImage, '/')[0] : ''

var tags = {
  workload: 'quovy-private-bridge'
}

// Each resource's tags are union(the customer's tags for its name, the template's
// tags). union() lets the later argument win a key clash, so a customer key can
// never overwrite workload (or the app's replicas/keyStored tags). redeploy
// passes the tags already on each resource through resourceTags, so a deployment
// PUT (which replaces a resource's whole tag set) never drops one. Spelled out
// per resource rather than through a function so it reads identically in the
// modules, which are separate files.

// Key Vault is the strictest consumer of baseName: it must start with a letter
// and hold no consecutive hyphens. Checking here fails the deployment before
// the subnet is created, instead of leaving it behind in the customer's network.
var baseNameStartsWithLetter = contains('abcdefghijklmnopqrstuvwxyz', first(baseName))
var baseNameIsValid = baseNameStartsWithLetter && toLower(baseName) == baseName && !contains(baseName, '--') && last(baseName) != '-'
var validBaseName = baseNameIsValid
  ? baseName
  : fail('baseName must be 3-20 lowercase letters, numbers or hyphens, start with a letter, end with a letter or number and contain no consecutive hyphens')

// A release is always pinned by digest; allowUnpinnedImage exists for rehearsals.
var imageIsPinned = contains(containerImage, '@sha256:')
// AcrPull is granted on containerRegistryResourceId only, so an image elsewhere would never pull.
var imageInRegistry = !usePrivateRegistry || toLower(registryLoginServer) == '${toLower(registryName)}${environment().suffixes.acrLoginServer}'
var pinnedImage = !(imageIsPinned || allowUnpinnedImage)
  ? fail('containerImage must be pinned by digest (…/quovy-bridge@sha256:<64 hex>). Set allowUnpinnedImage=true only for a rehearsal')
  : !imageInRegistry
      ? fail('containerImage must be in the registry containerRegistryResourceId names (<registry>.azurecr.io/quovy-bridge@sha256:<64 hex>)')
      : containerImage

// The agent shares the bridge's registry login, and it reads the bridge's
// /healthz, so both must be available before it is added.
var agentImageIsPinned = contains(datadogAgentImage, '@sha256:')
var agentImageInBridgeRegistry = !usePrivateRegistry || startsWith(datadogAgentImage, '${registryLoginServer}/')
// A parked bridge has no key, so Quovy never sends it a Datadog key either.
var datadogKeyFromQuovy = datadogAgent && !datadogApiKeyStored && keyAvailable
var runDatadogAgent = datadogApiKeyStored || datadogKeyFromQuovy
var pinnedAgentImage = !runDatadogAgent
  ? ''
  : empty(datadogAgentImage)
      ? fail('The Datadog agent needs datadogAgentImage (…/datadog-agent@sha256:<64 hex>), or set datadogAgent=false')
      : !(agentImageIsPinned || allowUnpinnedImage)
          ? fail('datadogAgentImage must be pinned by digest. Set allowUnpinnedImage=true only for a rehearsal')
          : !agentImageInBridgeRegistry
              ? fail('datadogAgentImage must be in the same registry as containerImage')
              : healthPort == 0
                  ? fail('The Datadog agent checks the bridge /healthz, so healthPort must not be 0 (or set datadogAgent=false)')
                  : datadogAgentImage

// No regex in ARM; if() evaluates only the branch it takes, so the segments are indexed only at length 9.
var nsgIdSegments = split(toLower(networkSecurityGroupId), '/')
var nsgIdIsValid = empty(networkSecurityGroupId) || (length(nsgIdSegments) != 9
  ? false
  : empty(nsgIdSegments[0]) && nsgIdSegments[1] == 'subscriptions' && nsgIdSegments[3] == 'resourcegroups' && nsgIdSegments[5] == 'providers' && nsgIdSegments[6] == 'microsoft.network' && nsgIdSegments[7] == 'networksecuritygroups' && !empty(nsgIdSegments[8]))
var validNetworkSecurityGroupId = nsgIdIsValid
  ? networkSecurityGroupId
  : fail('networkSecurityGroupId must be a network security group resource ID (/subscriptions/<id>/resourceGroups/<group>/providers/Microsoft.Network/networkSecurityGroups/<name>), or empty')
var routeTableIdSegments = split(toLower(routeTableId), '/')
var routeTableIdIsValid = empty(routeTableId) || (length(routeTableIdSegments) != 9
  ? false
  : empty(routeTableIdSegments[0]) && routeTableIdSegments[1] == 'subscriptions' && routeTableIdSegments[3] == 'resourcegroups' && routeTableIdSegments[5] == 'providers' && routeTableIdSegments[6] == 'microsoft.network' && routeTableIdSegments[7] == 'routetables' && !empty(routeTableIdSegments[8]))
var validRouteTableId = routeTableIdIsValid
  ? routeTableId
  : fail('routeTableId must be a route table resource ID (/subscriptions/<id>/resourceGroups/<group>/providers/Microsoft.Network/routeTables/<name>), or empty')
var vaultNsgIdSegments = split(toLower(keyVaultSubnetNetworkSecurityGroupId), '/')
var vaultNsgIdIsValid = empty(keyVaultSubnetNetworkSecurityGroupId) || (length(vaultNsgIdSegments) != 9
  ? false
  : empty(vaultNsgIdSegments[0]) && vaultNsgIdSegments[1] == 'subscriptions' && vaultNsgIdSegments[3] == 'resourcegroups' && vaultNsgIdSegments[5] == 'providers' && vaultNsgIdSegments[6] == 'microsoft.network' && vaultNsgIdSegments[7] == 'networksecuritygroups' && !empty(vaultNsgIdSegments[8]))
var validKeyVaultSubnetNetworkSecurityGroupId = vaultNsgIdIsValid
  ? keyVaultSubnetNetworkSecurityGroupId
  : fail('keyVaultSubnetNetworkSecurityGroupId must be a network security group resource ID (/subscriptions/<id>/resourceGroups/<group>/providers/Microsoft.Network/networkSecurityGroups/<name>), or empty')
var vaultRouteTableIdSegments = split(toLower(keyVaultSubnetRouteTableId), '/')
var vaultRouteTableIdIsValid = empty(keyVaultSubnetRouteTableId) || (length(vaultRouteTableIdSegments) != 9
  ? false
  : empty(vaultRouteTableIdSegments[0]) && vaultRouteTableIdSegments[1] == 'subscriptions' && vaultRouteTableIdSegments[3] == 'resourcegroups' && vaultRouteTableIdSegments[5] == 'providers' && vaultRouteTableIdSegments[6] == 'microsoft.network' && vaultRouteTableIdSegments[7] == 'routetables' && !empty(vaultRouteTableIdSegments[8]))
var validKeyVaultSubnetRouteTableId = vaultRouteTableIdIsValid
  ? keyVaultSubnetRouteTableId
  : fail('keyVaultSubnetRouteTableId must be a route table resource ID (/subscriptions/<id>/resourceGroups/<group>/providers/Microsoft.Network/routeTables/<name>), or empty')
var natGatewayIdSegments = split(toLower(natGatewayId), '/')
var natGatewayIdIsValid = empty(natGatewayId) || (length(natGatewayIdSegments) != 9
  ? false
  : empty(natGatewayIdSegments[0]) && natGatewayIdSegments[1] == 'subscriptions' && natGatewayIdSegments[3] == 'resourcegroups' && natGatewayIdSegments[5] == 'providers' && natGatewayIdSegments[6] == 'microsoft.network' && natGatewayIdSegments[7] == 'natgateways' && !empty(natGatewayIdSegments[8]))
var validNatGatewayId = staticEgressIp && !empty(natGatewayId)
  ? fail('Set staticEgressIp or natGatewayId, not both: staticEgressIp attaches the template\'s own NAT gateway')
  : natGatewayIdIsValid
  ? natGatewayId
  : fail('natGatewayId must be a NAT gateway resource ID (/subscriptions/<id>/resourceGroups/<group>/providers/Microsoft.Network/natGateways/<name>), or empty')
var logWorkspaceIdSegments = split(toLower(logAnalyticsWorkspaceResourceId), '/')
var logWorkspaceIdIsValid = empty(logAnalyticsWorkspaceResourceId) || (length(logWorkspaceIdSegments) != 9
  ? false
  : empty(logWorkspaceIdSegments[0]) && logWorkspaceIdSegments[1] == 'subscriptions' && !empty(logWorkspaceIdSegments[2]) && logWorkspaceIdSegments[3] == 'resourcegroups' && !empty(logWorkspaceIdSegments[4]) && logWorkspaceIdSegments[5] == 'providers' && logWorkspaceIdSegments[6] == 'microsoft.operationalinsights' && logWorkspaceIdSegments[7] == 'workspaces' && !empty(logWorkspaceIdSegments[8]))
var validLogAnalyticsWorkspaceResourceId = logWorkspaceIdIsValid
  ? logAnalyticsWorkspaceResourceId
  : fail('logAnalyticsWorkspaceResourceId must be a Log Analytics workspace resource ID (/subscriptions/<id>/resourceGroups/<group>/providers/Microsoft.OperationalInsights/workspaces/<name>), or empty')
var createLogWorkspace = empty(validLogAnalyticsWorkspaceResourceId)

var sentinelEndpointTrimmed = endsWith(sentinelLogsEndpoint, '/')
  ? take(sentinelLogsEndpoint, max(length(sentinelLogsEndpoint) - 1, 0))
  : sentinelLogsEndpoint
var sentinelEndpointHost = startsWith(sentinelEndpointTrimmed, 'https://')
  ? substring(sentinelEndpointTrimmed, 8)
  : ''
var sentinelEndpointIsValid = empty(sentinelLogsEndpoint) || (startsWith(sentinelEndpointTrimmed, 'https://') && endsWith(sentinelEndpointTrimmed, '.monitor.azure.com') && length(sentinelEndpointHost) > length('.monitor.azure.com') && toLower(sentinelEndpointHost) == sentinelEndpointHost && !contains(sentinelEndpointHost, '/') && !contains(sentinelEndpointHost, '?') && !contains(sentinelEndpointHost, '#') && !contains(sentinelEndpointHost, ':') && !contains(sentinelEndpointHost, ' ') && !contains(sentinelEndpointHost, '..') && !startsWith(sentinelEndpointHost, '.') && !startsWith(sentinelEndpointHost, '-'))
var sentinelDcrImmutableIdIsValid = empty(sentinelDcrImmutableId) || (length(sentinelDcrImmutableId) == 36 && startsWith(sentinelDcrImmutableId, 'dcr-') && toLower(sentinelDcrImmutableId) == sentinelDcrImmutableId)
var validSentinelLogsEndpoint = empty(sentinelLogsEndpoint) != empty(sentinelDcrImmutableId)
  ? fail('Set both sentinelLogsEndpoint and sentinelDcrImmutableId, or leave both empty')
  : sentinelEndpointIsValid
      ? sentinelEndpointTrimmed
      : fail('sentinelLogsEndpoint must be an Azure Monitor Logs Ingestion URI (https://<host>.monitor.azure.com), or empty')
var validSentinelDcrImmutableId = sentinelDcrImmutableIdIsValid
  ? sentinelDcrImmutableId
  : fail('sentinelDcrImmutableId must be a Data Collection Rule immutable ID (dcr-<32 lowercase hex characters>), or empty')
var sentinelConfigured = !empty(validSentinelLogsEndpoint) && !empty(validSentinelDcrImmutableId)
var sentinelStreamNameIsValid = startsWith(sentinelStreamName, 'Custom-') && endsWith(sentinelStreamName, '_CL') && length(sentinelStreamName) > 10 && !contains(sentinelStreamName, ' ') && !contains(sentinelStreamName, '/')
var validSentinelStreamName = !sentinelConfigured
  ? sentinelStreamName
  : sentinelStreamNameIsValid
      ? sentinelStreamName
      : fail('sentinelStreamName must match Custom-<name>_CL (for example Custom-QuovyBridgeAudit_CL)')
var sentinelDcrIdSegments = split(toLower(sentinelDcrResourceId), '/')
var sentinelDcrIdIsValid = empty(sentinelDcrResourceId) || (length(sentinelDcrIdSegments) != 9
  ? false
  : empty(sentinelDcrIdSegments[0]) && sentinelDcrIdSegments[1] == 'subscriptions' && !empty(sentinelDcrIdSegments[2]) && sentinelDcrIdSegments[3] == 'resourcegroups' && !empty(sentinelDcrIdSegments[4]) && sentinelDcrIdSegments[5] == 'providers' && sentinelDcrIdSegments[6] == 'microsoft.insights' && sentinelDcrIdSegments[7] == 'datacollectionrules' && !empty(sentinelDcrIdSegments[8]))
var validSentinelDcrResourceId = !empty(sentinelDcrResourceId) && !sentinelConfigured
  ? fail('sentinelDcrResourceId requires both sentinelLogsEndpoint and sentinelDcrImmutableId')
  : sentinelDcrIdIsValid
      ? sentinelDcrResourceId
      : fail('sentinelDcrResourceId must be a Data Collection Rule resource ID (/subscriptions/<id>/resourceGroups/<group>/providers/Microsoft.Insights/dataCollectionRules/<name>), or empty')
var grantSentinelDcrAccess = !empty(validSentinelDcrResourceId)
var sentinelDcrParts = split(validSentinelDcrResourceId, '/')
var sentinelDcrSubscriptionId = grantSentinelDcrAccess ? sentinelDcrParts[2] : subscription().subscriptionId
var sentinelDcrResourceGroup = grantSentinelDcrAccess ? sentinelDcrParts[4] : resourceGroup().name
var sentinelDcrName = grantSentinelDcrAccess ? sentinelDcrParts[8] : ''

var suffix = uniqueString(subscription().subscriptionId, resourceGroup().id, baseName)
var keyVaultName = take('${validBaseName}-${suffix}', 24)
var logWorkspaceName = '${baseName}-logs'
var identityName = '${baseName}-identity'
var environmentName = '${baseName}-environment'
var vnetName = '${baseName}-vnet'
var subnetName = '${baseName}-subnet'
var keyVaultSubnetName = '${baseName}-vault-subnet'
var keyVaultPrivateEndpointName = '${baseName}-vault-pe'
var useCustomCa = !empty(customCaCertificate)
var natGatewayName = '${baseName}-nat'
var egressIpName = '${baseName}-egress-ip'
var bridgeKeySecretName = 'quovy-bridge-key'
var keyGiven = !empty(bridgeKey)
// The bridge starts when its key is in the vault, whether this deployment
// writes it or an earlier one (or bridgectl set-key) did.
var keyAvailable = keyStored || keyGiven
var databaseCredentialsSecretName = 'quovy-bridge-database-credentials'
var datadogApiKeySecretName = 'quovy-bridge-datadog-api-key'

var sourceRegistry = 'quovybridge.azurecr.io'
var pullTokenSecretName = 'quovy-bridge-pull-token'
var importStateSecretName = 'quovy-bridge-import-state'
var importIdentityName = '${baseName}-import-identity'
var importJobName = '${baseName}-import'
var pullTokenGiven = !empty(pullToken)
var importJobEnabled = pullTokenGiven || pullTokenStored
var pullTokenExpiryIsDate = length(pullTokenExpiry) == 10 && substring(pullTokenExpiry, 4, 1) == '-' && substring(pullTokenExpiry, 7, 1) == '-'
// The import copies from Quovy's registry into the customer's, and the job runs from there too.
var importChecked = !importJobEnabled
  ? true
  : !usePrivateRegistry
      ? fail('A pull token imports the release into your registry, so containerRegistryResourceId is required')
      : empty(pullTokenName)
          ? fail('pullTokenName is required with a pull token: the token name Quovy sent with it')
          : (pullTokenGiven && !pullTokenExpiryIsDate)
              ? fail('pullTokenExpiry must be the token expiry date Quovy sent, as YYYY-MM-DD')
              : !contains(containerImage, '@sha256:')
                  ? fail('The release import copies containerImage by digest, so it must be pinned (…/quovy-bridge@sha256:<64 hex>)')
                  : !contains(importJobImage, '@sha256:')
                      ? fail('importJobImage must be pinned by digest (…/quovy-bridge-import@sha256:<64 hex>)')
                      : !startsWith(importJobImage, '${registryLoginServer}/')
                          ? fail('importJobImage must be in the same registry as containerImage')
                          : true
var pinnedImportJobImage = importChecked ? importJobImage : ''
// One line per image the deployment copies from Quovy's registry: repository (any tag in
// the reference dropped), digest, and whether its cosign signature tag must come along (the
// agent is Datadog's, not signed by Quovy). Behind importChecked so a bad reference fails
// with its message rather than an index error, and behind importJobEnabled because importChecked
// is true without a token, when importJobImage may be empty (a redeploy of a pre-0.4.0 install).
var importLines = !importJobEnabled ? [] : !importChecked ? [] : concat([
  '${split(split(split(containerImage, '@')[0], '/')[1], ':')[0]} ${split(containerImage, '@')[1]} signed'
  '${split(split(split(importJobImage, '@')[0], '/')[1], ':')[0]} ${split(importJobImage, '@')[1]} signed'
], runDatadogAgent ? [
  '${split(split(split(datadogAgentImage, '@')[0], '/')[1], ':')[0]} ${split(datadogAgentImage, '@')[1]} unsigned'
] : [])

// Microsoft-defined, tenant-independent built-in role IDs.
var keyVaultSecretsUserRoleDefinitionId = '4633458b-17de-408a-b874-0445c86b69e6'
var acrPullRoleDefinitionId = '7f951dda-4ed3-4680-a7ca-43fe172d538d'
var monitoringMetricsPublisherRoleDefinitionId = '3913510d-42f4-4e42-8a64-420c390055eb'

resource logWorkspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' = if (createLogWorkspace) {
  name: logWorkspaceName
  location: location
  properties: {
    retentionInDays: logRetentionDays
    sku: {
      name: 'PerGB2018'
    }
  }
  tags: union(resourceTags[?logWorkspaceName] ?? {}, tags)
}

var effectiveLogWorkspaceId = createLogWorkspace ? logWorkspace.id : validLogAnalyticsWorkspaceResourceId

resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: keyVaultName
  location: location
  properties: {
    tenantId: tenant().tenantId
    sku: {
      family: 'A'
      name: 'standard'
    }
    enableRbacAuthorization: true
    enableSoftDelete: true
    // Purge protection is off by default. It cannot be switched off once enabled,
    // and combined with this deterministic vault name it makes an
    // uninstall-then-reinstall cycle fail until the retention window expires.
    softDeleteRetentionInDays: 7
    // Azure rejects an explicit false here, so the property is only set when on.
    enablePurgeProtection: enablePurgeProtection ? true : null
    // Without the private endpoint the vault is reachable from the internet but
    // gated by RBAC (see SECURITY.md); with it, only through the endpoint below.
    publicNetworkAccess: keyVaultPrivateEndpoint ? 'Disabled' : 'Enabled'
    networkAcls: {
      bypass: 'AzureServices'
      defaultAction: keyVaultPrivateEndpoint ? 'Deny' : 'Allow'
    }
  }
  tags: union(resourceTags[?keyVaultName] ?? {}, tags)
}

resource bridgeIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: identityName
  location: location
  tags: union(resourceTags[?identityName] ?? {}, tags)
}

resource secretReadAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: keyVault
  name: guid(keyVault.id, bridgeIdentity.id, keyVaultSecretsUserRoleDefinitionId)
  properties: {
    principalId: bridgeIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId(
      'Microsoft.Authorization/roleDefinitions',
      keyVaultSecretsUserRoleDefinitionId
    )
  }
}

// The one place bridgeKey is read: a secure parameter stays out of deployment
// history only while it is assigned to a property that expects a secret.
resource bridgeKeySecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = if (keyGiven) {
  parent: keyVault
  name: bridgeKeySecretName
  properties: {
    value: startsWith(bridgeKey, 'qbr_') ? bridgeKey : fail('bridgeKey must be the key Quovy showed, starting with qbr_')
    contentType: 'Quovy private bridge key'
  }
  tags: union(resourceTags[?bridgeKeySecretName] ?? {}, tags)
}

// Holds the new network, or adds the subnets to the customer's network in its
// own resource group, plus the optional NAT gateway and public IP.
module network 'modules/network.bicep' = {
  name: '${baseName}-network'
  params: {
    location: location
    tags: tags
    resourceTags: resourceTags
    useExistingNetwork: useExistingNetwork
    virtualNetworkResourceId: virtualNetworkResourceId
    vnetName: vnetName
    vnetAddressPrefix: vnetAddressPrefix
    subnetName: subnetName
    bridgeSubnetPrefix: bridgeSubnetPrefix
    networkSecurityGroupId: validNetworkSecurityGroupId
    routeTableId: validRouteTableId
    serviceEndpoints: serviceEndpoints
    staticEgressIp: staticEgressIp
    natGatewayId: validNatGatewayId
    natGatewayName: natGatewayName
    egressIpName: egressIpName
    keyVaultPrivateEndpoint: keyVaultPrivateEndpoint
    keyVaultSubnetName: keyVaultSubnetName
    keyVaultSubnetPrefix: keyVaultSubnetPrefix
    keyVaultSubnetNetworkSecurityGroupId: validKeyVaultSubnetNetworkSecurityGroupId
    keyVaultSubnetRouteTableId: validKeyVaultSubnetRouteTableId
    keyVaultSubnetServiceEndpoints: keyVaultSubnetServiceEndpoints
  }
}

// Built from names here rather than read from the module's outputs, so what-if
// can show them before the network exists.
var bridgeSubnetId = useExistingNetwork
  ? '${virtualNetworkResourceId}/subnets/${subnetName}'
  : resourceId('Microsoft.Network/virtualNetworks/subnets', vnetName, subnetName)
var virtualNetworkId = useExistingNetwork
  ? virtualNetworkResourceId
  : resourceId('Microsoft.Network/virtualNetworks', vnetName)
var keyVaultSubnetId = useExistingNetwork
  ? '${virtualNetworkResourceId}/subnets/${keyVaultSubnetName}'
  : resourceId('Microsoft.Network/virtualNetworks/subnets', vnetName, keyVaultSubnetName)

// The Container Apps platform resolves the secret reference from inside the
// environment's network, so the zone link and the endpoint must exist before
// the app is created (bridgeApp depends on this module).
module vaultEndpoint 'modules/vault-endpoint.bicep' = if (keyVaultPrivateEndpoint) {
  name: '${baseName}-vault-endpoint'
  params: {
    location: location
    tags: tags
    resourceTags: resourceTags
    keyVaultId: keyVault.id
    virtualNetworkId: virtualNetworkId
    subnetId: keyVaultSubnetId
    privateEndpointName: keyVaultPrivateEndpointName
    linkName: '${baseName}-link'
  }
  dependsOn: [
    network
  ]
}

resource managedEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: environmentName
  location: location
  properties: {
    // azure-monitor routes logs through the diagnostic setting below. The
    // log-analytics destination needs the workspace shared key, which would
    // land in the deployment history readable by any Reader.
    appLogsConfiguration: {
      destination: 'azure-monitor'
    }
    vnetConfiguration: {
      infrastructureSubnetId: bridgeSubnetId
      internal: true
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    zoneRedundant: false
  }
  tags: union(resourceTags[?environmentName] ?? {}, tags)
  dependsOn: [
    network
  ]
}

resource environmentLogs 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'quovy-bridge-logs'
  scope: managedEnvironment
  properties: {
    workspaceId: effectiveLogWorkspaceId
    logs: [
      {
        category: 'ContainerAppConsoleLogs'
        enabled: true
      }
      {
        category: 'ContainerAppSystemLogs'
        enabled: true
      }
    ]
  }
}

resource keyVaultLogs 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'quovy-bridge-vault-logs'
  scope: keyVault
  properties: {
    workspaceId: effectiveLogWorkspaceId
    logs: [
      {
        category: 'AuditEvent'
        enabled: true
      }
    ]
  }
}

// Container Apps resolves the image while creating the app, so AcrPull has to
// be in place before the app below is created.
module registryAccess 'modules/registry-access.bicep' = if (usePrivateRegistry) {
  name: 'registry-access-${uniqueString(containerRegistryResourceId)}'
  scope: resourceGroup(registrySubscriptionId, registryResourceGroup)
  params: {
    registryName: registryName
    principalId: bridgeIdentity.properties.principalId
    roleDefinitionId: acrPullRoleDefinitionId
  }
}

// Optional cross-subscription/resource-group role assignment on the customer's
// Sentinel Data Collection Rule so the bridge can upload audit batches at startup.
module sentinelAccess 'modules/sentinel-access.bicep' = if (grantSentinelDcrAccess) {
  name: 'sentinel-access-${uniqueString(validSentinelDcrResourceId)}'
  scope: resourceGroup(sentinelDcrSubscriptionId, sentinelDcrResourceGroup)
  params: {
    dcrName: sentinelDcrName
    principalId: bridgeIdentity.properties.principalId
    roleDefinitionId: monitoringMetricsPublisherRoleDefinitionId
  }
}

// The import identity, the token and state secrets with their grants, and the deployment
// script that imports the release before the app below is created from the customer's registry.
module releaseImport 'modules/release-import.bicep' = if (importJobEnabled) {
  name: '${baseName}-release-import'
  params: {
    location: location
    tags: tags
    resourceTags: resourceTags
    identityName: importIdentityName
    keyVaultName: keyVault.name
    pullTokenSecretName: pullTokenSecretName
    importStateSecretName: importStateSecretName
    pullToken: pullToken
    pullTokenName: pullTokenName
    pullTokenAttributes: {
      exp: pullTokenGiven && pullTokenExpiryIsDate ? dateTimeToEpoch('${pullTokenExpiry}T00:00:00Z') : null
    }
    importScriptName: '${baseName}-import-release'
    sourceRegistry: sourceRegistry
    registrySubscriptionId: registrySubscriptionId
    registryResourceGroup: registryResourceGroup
    registryName: registryName
    imports: join(importLines, '\n')
  }
}

var baseEnv = [
  {
    name: 'QUOVY_API_URL'
    value: quovyApiUrl
  }
  {
    name: 'BRIDGE_ALLOWED_ORIGINS'
    value: join(allowedAddresses, ',')
  }
  {
    name: 'AZURE_CLIENT_ID'
    value: bridgeIdentity.properties.clientId
  }
  {
    // resourceId(), not bridgeApp.id: the app cannot reference itself.
    name: 'BRIDGE_AZURE_RESOURCE_ID'
    value: resourceId('Microsoft.App/containerApps', baseName)
  }
]
// The version rolls a new revision when a redeploy writes a new key, as
// bridgectl set-key does.
var keyVersionEnv = keyGiven ? [
  {
    name: 'BRIDGE_KEY_VERSION'
    value: last(split(bridgeKeySecret!.properties.secretUriWithVersion, '/'))
  }
] : []
var keyEnv = keyAvailable ? concat([
  {
    name: 'QUOVY_BRIDGE_KEY'
    secretRef: 'bridge-key'
  }
], keyVersionEnv) : []
var scopesEnv = empty(azureIdentityScopes) ? [] : [
  {
    name: 'BRIDGE_AZURE_IDENTITY_SCOPES'
    value: azureIdentityScopes
  }
]
var proxyEnv = empty(httpsProxy) ? [] : [
  {
    name: 'HTTPS_PROXY'
    value: httpsProxy
  }
]
// The image sets NODE_USE_ENV_PROXY=1, so without NO_PROXY every allowed
// internal host would also be sent through the proxy.
var smbCredentialsEnv = empty(smbCredentials) ? [] : [
  {
    name: 'BRIDGE_SMB_CREDENTIALS'
    value: smbCredentials
  }
]
var noProxyEnv = empty(noProxy) ? [] : [
  {
    name: 'NO_PROXY'
    value: noProxy
  }
]
// A secret volume is the only file mount Container Apps offers without a
// storage account, so the (public) CA chain travels as a secret named custom-ca.
var customCaFile = useCustomCa ? '/etc/quovy/ca.pem' : ''
var customCaEnv = useCustomCa ? [
  {
    name: 'NODE_EXTRA_CA_CERTS'
    value: customCaFile
  }
] : []
var customCaSecrets = useCustomCa ? [
  {
    name: 'custom-ca'
    value: customCaCertificate
  }
] : []
var customCaVolumes = useCustomCa ? [
  {
    name: 'custom-ca'
    storageType: 'Secret'
    secrets: [
      {
        secretRef: 'custom-ca'
        path: 'ca.pem'
      }
    ]
  }
] : []
var customCaVolumeMounts = useCustomCa ? [
  {
    volumeName: 'custom-ca'
    mountPath: '/etc/quovy'
  }
] : []
// The bridge answers 200 for five minutes after starting or losing Quovy and
// 503 after that, so the probe restarts only a bridge that stayed disconnected.
var healthEnv = healthPort == 0 ? [] : [
  {
    name: 'BRIDGE_HEALTH_PORT'
    value: string(healthPort)
  }
]
// Higher-level Quovy audit log export to Microsoft Sentinel via Azure Monitor Logs Ingestion API.
var sentinelEnv = sentinelConfigured ? [
  {
    name: 'BRIDGE_SENTINEL_ENDPOINT'
    value: validSentinelLogsEndpoint
  }
  {
    name: 'BRIDGE_SENTINEL_DCR_ID'
    value: validSentinelDcrImmutableId
  }
  {
    name: 'BRIDGE_SENTINEL_STREAM'
    value: validSentinelStreamName
  }
] : []
var bridgeKeySecrets = keyAvailable ? [
  {
    name: 'bridge-key'
    keyVaultUrl: '${keyVault.properties.vaultUri}secrets/${bridgeKeySecretName}'
    identity: bridgeIdentity.id
  }
] : []
// Written by bridgectl set-database-credentials, never by a deployment, so a
// redeploy only re-attaches what is already in the vault.
var databaseCredentialsEnv = databaseCredentialsStored ? [
  {
    name: 'BRIDGE_DATABASE_CREDENTIALS'
    secretRef: 'database-credentials'
  }
] : []
var databaseCredentialsSecrets = databaseCredentialsStored ? [
  {
    name: 'database-credentials'
    keyVaultUrl: '${keyVault.properties.vaultUri}secrets/${databaseCredentialsSecretName}'
    identity: bridgeIdentity.id
  }
] : []

// Without a key the bridge exits at once, so an install without bridgeKey is
// parked until bridgectl set-key stores the key, removes the parking and sets
// the replica count from the tag. Parking needs three things together, each proven in a
// rehearsal: Azure rejects maxReplicas 0; a container that exits keeps the
// revision in Activating with one replica, so the parked container sleeps
// instead; with no scale rules (or a cron rule with desiredReplicas 0, which
// is ignored) Container Apps also keeps one replica, so a cron rule asks for
// one replica inside a one-minute yearly window and scales to zero outside it.
var parkedCommand = [
  '/bin/sh'
  '-c'
  'echo "Parked: no bridge key yet. Run bridgectl.py set-key to store it and start the bridge."; exec sleep infinity'
]
// The parked sleep command serves nothing, so only the keyed revision is
// probed; bridgectl set-key adds this same probe when it removes the parking.
var livenessProbe = {
  type: 'Liveness'
  httpGet: {
    path: '/healthz'
    port: healthPort
  }
  initialDelaySeconds: 10
  periodSeconds: 30
  timeoutSeconds: 5
  failureThreshold: 3
}
var livenessProbes = (keyAvailable && healthPort != 0) ? [livenessProbe] : []
var parkedScaleRules = [
  {
    name: 'parked'
    custom: {
      type: 'cron'
      metadata: {
        timezone: 'Etc/UTC'
        start: '0 0 1 1 *'
        end: '1 0 1 1 *'
        desiredReplicas: '1'
      }
    }
  }
]

// Metrics only: the agent runs no log, trace, process, discovery (system-probe),
// orchestrator, remote-config, environment-autodiscovery or cloud-metadata collection, and its only check is the bridge's /healthz, so nothing about the
// customer's systems or the bridge's traffic leaves the network (SECURITY.md).
// The check is a file, so it travels as a secret volume like the custom CA;
// pointing DD_CONFD_PATH at it also drops the agent's default host checks.
// bridgectl set-datadog-key builds the same container (datadog_agent_container).
var datadogHttpCheck = format('init_config: {{}}\ninstances:\n  - name: bridge-healthz\n    url: http://localhost:{0}/healthz\n    timeout: 5\n', healthPort)
// Two literal containers, one per key source, so each compares field by field with
// bridgectl's datadog_agent_container. With Quovy's key the bridge writes api_key, site,
// workspace_tag and bridge_tag into datadogKeysPath (an EmptyDir both containers mount),
// and the agent reads them through its file.text secret backend; it exits without a key
// file, so it waits for one. The image's s6 starts system-probe whatever the config says, and
// system-probe resolves no secrets: it fails on https://process.ENC[site] and restarts every
// 2 s (rehearsal 5), so its service is removed before s6 copies the service directory.
var datadogKeysMount = '/run/quovy-datadog'
var datadogKeysPath = '${datadogKeysMount}/keys'
var datadogAgentContainerKeyVault = {
  name: 'datadog-agent'
  image: pinnedAgentImage
  env: [
    {
      name: 'DD_API_KEY'
      secretRef: 'datadog-api-key'
    }
    {
      name: 'DD_SITE'
      value: datadogSite
    }
    {
      name: 'DD_HOSTNAME'
      value: keyVaultName
    }
    {
      name: 'DD_TAGS'
      value: trim('env:prod deployment-model:bridge component:bridge ${datadogTags}')
    }
    {
      name: 'DD_CONFD_PATH'
      value: '/etc/datadog-agent/quovy.d'
    }
    {
      name: 'DD_LOGS_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_APM_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_PROCESS_AGENT_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_PROCESS_CONFIG_PROCESS_COLLECTION_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_PROCESS_CONFIG_CONTAINER_COLLECTION_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_PROCESS_CONFIG_PROCESS_DISCOVERY_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_REMOTE_CONFIGURATION_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_ENABLE_GOHAI'
      value: 'false'
    }
    {
      name: 'DD_INVENTORIES_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_DISCOVERY_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_ORCHESTRATOR_EXPLORER_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_AGENT_TELEMETRY_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_AUTOCONFIG_FROM_ENVIRONMENT'
      value: 'false'
    }
    {
      name: 'DD_CLOUD_PROVIDER_METADATA'
      value: '[]'
    }
  ]
  // Container Apps requires a size per container; 0.25 + 0.25 CPU and
  // 0.5 + 0.5Gi is a valid Consumption pair.
  resources: {
    cpu: json('0.25')
    memory: '0.5Gi'
  }
  volumeMounts: [
    {
      volumeName: 'datadog-checks'
      mountPath: '/etc/datadog-agent/quovy.d'
    }
  ]
}
var datadogAgentContainerFromQuovy = {
  name: 'datadog-agent'
  image: pinnedAgentImage
  command: [
    '/bin/sh'
    '-c'
    'rm -rf /etc/services.d/sysprobe; until [ -s ${datadogKeysPath}/api_key ]; do sleep 5; done; exec /bin/entrypoint.sh'
  ]
  env: [
    {
      name: 'DD_API_KEY'
      value: 'ENC[api_key]'
    }
    {
      name: 'DD_SITE'
      value: 'ENC[site]'
    }
    {
      name: 'DD_HOSTNAME'
      value: keyVaultName
    }
    {
      name: 'DD_TAGS'
      value: trim('env:prod deployment-model:bridge component:bridge ENC[workspace_tag] ENC[bridge_tag] ${datadogTags}')
    }
    {
      name: 'DD_SECRET_BACKEND_TYPE'
      value: 'file.text'
    }
    {
      name: 'DD_SECRET_BACKEND_CONFIG'
      value: '{"secrets_path":"${datadogKeysPath}"}'
    }
    {
      name: 'DD_SECRET_REFRESH_INTERVAL'
      value: '60'
    }
    {
      name: 'DD_CONFD_PATH'
      value: '/etc/datadog-agent/quovy.d'
    }
    {
      name: 'DD_LOGS_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_APM_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_PROCESS_AGENT_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_PROCESS_CONFIG_PROCESS_COLLECTION_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_PROCESS_CONFIG_CONTAINER_COLLECTION_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_PROCESS_CONFIG_PROCESS_DISCOVERY_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_REMOTE_CONFIGURATION_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_ENABLE_GOHAI'
      value: 'false'
    }
    {
      name: 'DD_INVENTORIES_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_DISCOVERY_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_ORCHESTRATOR_EXPLORER_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_AGENT_TELEMETRY_ENABLED'
      value: 'false'
    }
    {
      name: 'DD_AUTOCONFIG_FROM_ENVIRONMENT'
      value: 'false'
    }
    {
      name: 'DD_CLOUD_PROVIDER_METADATA'
      value: '[]'
    }
  ]
  // Container Apps requires a size per container; 0.25 + 0.25 CPU and
  // 0.5 + 0.5Gi is a valid Consumption pair.
  resources: {
    cpu: json('0.25')
    memory: '0.5Gi'
  }
  volumeMounts: [
    {
      volumeName: 'datadog-checks'
      mountPath: '/etc/datadog-agent/quovy.d'
    }
    {
      volumeName: 'datadog-keys'
      mountPath: datadogKeysMount
    }
  ]
}
var datadogAgentContainer = datadogKeyFromQuovy ? datadogAgentContainerFromQuovy : datadogAgentContainerKeyVault
var datadogKeysVolumeMounts = datadogKeyFromQuovy ? [
  {
    volumeName: 'datadog-keys'
    mountPath: datadogKeysMount
  }
] : []
var datadogAgentContainers = runDatadogAgent ? [datadogAgentContainer] : []
var datadogSecrets = concat(datadogApiKeyStored ? [
  {
    name: 'datadog-api-key'
    keyVaultUrl: '${keyVault.properties.vaultUri}secrets/${datadogApiKeySecretName}'
    identity: bridgeIdentity.id
  }
] : [], runDatadogAgent ? [
  {
    name: 'datadog-checks'
    value: datadogHttpCheck
  }
] : [])
var datadogKeysEnv = datadogKeyFromQuovy ? [
  {
    name: 'BRIDGE_DATADOG_DIR'
    value: datadogKeysPath
  }
] : []
var datadogKeysVolumes = datadogKeyFromQuovy ? [
  {
    name: 'datadog-keys'
    storageType: 'EmptyDir'
  }
] : []
var datadogVolumes = runDatadogAgent ? [
  {
    name: 'datadog-checks'
    storageType: 'Secret'
    secrets: [
      {
        secretRef: 'datadog-checks'
        path: 'http_check.yaml'
      }
    ]
  }
] : []

resource bridgeApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: baseName
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${bridgeIdentity.id}': {}
    }
  }
  properties: {
    environmentId: managedEnvironment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      registries: usePrivateRegistry ? [
        {
          server: registryLoginServer
          identity: bridgeIdentity.id
        }
      ] : []
      secrets: concat(bridgeKeySecrets, customCaSecrets, databaseCredentialsSecrets, datadogSecrets)
    }
    template: {
      containers: concat([
        {
          name: 'quovy-bridge'
          image: pinnedImage
          command: keyAvailable ? null : parkedCommand
          env: concat(baseEnv, keyEnv, scopesEnv, proxyEnv, noProxyEnv, customCaEnv, healthEnv, databaseCredentialsEnv, smbCredentialsEnv, datadogKeysEnv, sentinelEnv)
          probes: livenessProbes
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
          volumeMounts: concat(customCaVolumeMounts, datadogKeysVolumeMounts)
        }
      ], datadogAgentContainers)
      volumes: concat(customCaVolumes, datadogVolumes, datadogKeysVolumes)
      scale: {
        minReplicas: keyAvailable ? replicas : 0
        maxReplicas: keyAvailable ? replicas : 1
        rules: keyAvailable ? [] : parkedScaleRules
      }
    }
  }
  tags: union(resourceTags[?baseName] ?? {}, union(tags, {
    replicas: string(replicas)
    keyStored: keyAvailable ? 'true' : 'false'
    databaseCredentialsStored: databaseCredentialsStored ? 'true' : 'false'
    datadogApiKeyStored: datadogApiKeyStored ? 'true' : 'false'
  }))
  dependsOn: [
    secretReadAssignment
    registryAccess
    sentinelAccess
    vaultEndpoint
    releaseImport
  ]
}

// After the app: the job's CONTAINER_APP_ID and its roll role name the app.
module importJob 'modules/import-job.bicep' = if (importJobEnabled) {
  name: '${baseName}-import-job'
  params: {
    location: location
    tags: tags
    resourceTags: resourceTags
    jobName: importJobName
    identityName: importIdentityName
    environmentId: managedEnvironment.id
    containerAppName: bridgeApp.name
    image: pinnedImportJobImage
    registryLoginServer: registryLoginServer
    containerRegistryResourceId: containerRegistryResourceId
    keyVaultName: keyVault.name
    pullTokenSecretName: pullTokenSecretName
    pullTokenName: pullTokenName
    importStateSecretName: importStateSecretName
    sourceRegistry: sourceRegistry
    releaseRepository: releaseRepository
    releaseTag: releaseTag
    autoUpgrade: autoUpgrade
    httpsProxy: httpsProxy
    noProxy: noProxy
    // The import job's az, curl and cosign go through the same TLS-inspecting proxy as the bridge.
    customCaSecrets: customCaSecrets
    customCaVolumes: customCaVolumes
    customCaVolumeMounts: customCaVolumeMounts
    customCaFile: customCaFile
  }
  dependsOn: [
    registryAccess
    releaseImport
    vaultEndpoint
  ]
}

output containerAppName string = bridgeApp.name
output keyVaultName string = keyVault.name
output identityClientId string = bridgeIdentity.properties.clientId
output identityPrincipalId string = bridgeIdentity.properties.principalId
output egressIp string = network.outputs.egressIp
output importJobName string = importJobEnabled ? importJobName : ''
