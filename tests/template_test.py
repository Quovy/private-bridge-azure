#!/usr/bin/env python3
"""Structural checks on the compiled ARM template. No Azure access required.

The checks read infra/main.json, the file the portal deploys. Where a value
depends on a parameter, they assert on the ARM expression text rather than
evaluating it, so a change to the condition fails the test even though the
test cannot run ARM.
"""

import hashlib
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = json.loads((ROOT / "infra" / "main.json").read_text())
PARAMETERS = json.loads((ROOT / "infra" / "main.parameters.json").read_text())
MONITORS_SHA256 = "6a04a45383a206363309571b2701e132bf929298baf177c6adaebbb00d148a4a"
TEMPLATE_TEXT = json.dumps(TEMPLATE)

from bridgectl_names import bridgectl

CONTRACT_PARAMETERS = {
    "baseName": "string",
    "location": "string",
    "networkMode": "string",
    "virtualNetworkResourceId": "string",
    "vnetAddressPrefix": "string",
    "bridgeSubnetPrefix": "string",
    "networkSecurityGroupId": "string",
    "routeTableId": "string",
    "serviceEndpoints": "array",
    "containerImage": "string",
    "allowUnpinnedImage": "bool",
    "containerRegistryResourceId": "string",
    "quovyApiUrl": "string",
    "allowedAddresses": "array",
    "replicas": "int",
    "bridgeKey": "securestring",
    "keyStored": "bool",
    "databaseCredentialsStored": "bool",
    "azureIdentityScopes": "string",
    "httpsProxy": "string",
    "noProxy": "string",
    "smbCredentials": "string",
    "staticEgressIp": "bool",
    "natGatewayId": "string",
    "logAnalyticsWorkspaceResourceId": "string",
    "logRetentionDays": "int",
    "sentinelLogsEndpoint": "string",
    "sentinelDcrImmutableId": "string",
    "sentinelStreamName": "string",
    "sentinelDcrResourceId": "string",
    "keyVaultPrivateEndpoint": "bool",
    "keyVaultSubnetPrefix": "string",
    "keyVaultSubnetNetworkSecurityGroupId": "string",
    "keyVaultSubnetRouteTableId": "string",
    "keyVaultSubnetServiceEndpoints": "array",
    "enablePurgeProtection": "bool",
    "customCaCertificate": "string",
    "healthPort": "int",
    "datadogApiKeyStored": "bool",
    "datadogAgent": "bool",
    "datadogSite": "string",
    "datadogAgentImage": "string",
    "datadogTags": "string",
    "pullTokenName": "string",
    "pullToken": "securestring",
    "pullTokenExpiry": "string",
    "pullTokenStored": "bool",
    "importJobImage": "string",
    "autoUpgrade": "bool",
    "releaseRepository": "string",
    "releaseTag": "string",
    "resourceTags": "object",
}

# Each taggable resource's tags are union(the customer's tags for its name, the resource's own
# tags), so a redeploy keeps a customer tag and union() still has the template's own tag win.
KEPT_TAGS_RE = re.compile(
    r"^\[union\(coalesce\(tryGet\(parameters\('resourceTags'\), (?P<key>.+?)\), createObject\(\)\), (?P<base>.+)\)\]$"
)


def kept_tags_base(expression):
    """The base-tags argument of a union(customer tags, base) tags expression, or None if it is not one."""
    match = KEPT_TAGS_RE.fullmatch(expression)
    return match.group("base") if match else None

CONTRACT_OUTPUTS = {
    "containerAppName",
    "keyVaultName",
    "identityClientId",
    "identityPrincipalId",
    "egressIp",
    "importJobName",
}

KEY_VAULT_SECRETS_USER = "4633458b-17de-408a-b874-0445c86b69e6"
ACR_PULL = "7f951dda-4ed3-4680-a7ca-43fe172d538d"
CONTAINER_REGISTRY_DATA_IMPORTER = "577a9874-89fd-4f24-9dbd-b5034d0ad23a"
MONITORING_METRICS_PUBLISHER = "3913510d-42f4-4e42-8a64-420c390055eb"
WORKLOAD_TAG = "quovy-private-bridge"


def secret_named(variable):
    (secret,) = [
        r for r in resources_of("Microsoft.KeyVault/vaults/secrets") if f"variables('{variable}')" in r["name"]
    ]
    return secret


def resources_of(resource_type):
    return [r for r in TEMPLATE["resources"] if r.get("type") == resource_type]


def single(resource_type):
    found = resources_of(resource_type)
    assert len(found) == 1, f"expected one {resource_type}, found {len(found)}"
    return found[0]


def split_arguments(text):
    """Top-level comma-separated arguments of an ARM function call's argument text."""
    parts, depth, quoted, start = [], 0, False, 0
    for index, char in enumerate(text):
        if char == "'":
            quoted = not quoted
        elif not quoted and char == "(":
            depth += 1
        elif not quoted and char == ")":
            depth -= 1
        elif not quoted and depth == 0 and char == ",":
            parts.append(text[start:index].strip())
            start = index + 1
    parts.append(text[start:].strip())
    return parts


def arm_value(expression):
    """An ARM expression as the literal JSON a template would hold: createObject
    becomes a dict, a quoted string its text, anything else "[expression]"."""
    if expression.startswith("createObject(") and expression.endswith(")"):
        items = split_arguments(expression[len("createObject("):-1])
        return {arm_value(items[i]): arm_value(items[i + 1]) for i in range(0, len(items), 2)}
    if expression.startswith("'") and expression.endswith("'") and "'" not in expression[1:-1]:
        return expression[1:-1]
    return f"[{expression}]"


def app_containers(app):
    """The container app's containers: the bridge as a literal and the agent list.

    The template appends the optional Datadog agent with concat(), so ARM holds the
    whole list as one expression; this reads the bridge's object back out of it.
    """
    match = re.fullmatch(r"\[concat\(createArray\((createObject\(.*\))\), (variables\('\w+'\))\)\]", app["properties"]["template"]["containers"])
    assert match, app["properties"]["template"]["containers"]
    return arm_value(match.group(1)), match.group(2)


def nested_resources():
    """Resources inside the module deployments, keyed by deployment name expression."""
    out = {}
    for deployment in resources_of("Microsoft.Resources/deployments"):
        out[deployment["name"]] = deployment["properties"]["template"]["resources"]
    return out


def module(name_fragment, template=TEMPLATE):
    """The one module deployment in template whose name expression holds name_fragment."""
    (found,) = [
        r for r in template["resources"]
        if r.get("type") == "Microsoft.Resources/deployments" and name_fragment in r["name"]
    ]
    return found


def module_template(name_fragment, template=TEMPLATE):
    return module(name_fragment, template)["properties"]["template"]


def single_in(template, resource_type):
    found = [r for r in template["resources"] if r.get("type") == resource_type]
    assert len(found) == 1, f"expected one {resource_type}, found {len(found)}"
    return found[0]


def all_templates(template=TEMPLATE, label="main"):
    """The template and every module template inside it, depth first."""
    yield label, template
    for resource in template["resources"]:
        if resource.get("type") == "Microsoft.Resources/deployments":
            yield from all_templates(resource["properties"]["template"], resource["name"])


NETWORK = module_template("-network'")
VAULT_ENDPOINT = module_template("-vault-endpoint'")
RELEASE_IMPORT = module_template("-release-import'")
IMPORT_JOB = module_template("-import-job'")


class ParametersAndOutputs(unittest.TestCase):
    def test_contract_parameters_exist_with_types(self):
        for name, kind in CONTRACT_PARAMETERS.items():
            with self.subTest(parameter=name):
                self.assertIn(name, TEMPLATE["parameters"])
                self.assertEqual(TEMPLATE["parameters"][name]["type"], kind)

    def test_no_parameters_outside_the_contract(self):
        self.assertEqual(set(TEMPLATE["parameters"]), set(CONTRACT_PARAMETERS))

    def test_defaults(self):
        params = TEMPLATE["parameters"]
        self.assertEqual(params["baseName"]["defaultValue"], "quovy-bridge")
        self.assertEqual(params["networkMode"]["defaultValue"], "existing")
        self.assertEqual(set(params["networkMode"]["allowedValues"]), {"existing", "new"})
        self.assertEqual(params["vnetAddressPrefix"]["defaultValue"], "10.0.0.0/16")
        self.assertEqual(params["bridgeSubnetPrefix"]["defaultValue"], "10.0.250.0/27")
        self.assertEqual(params["quovyApiUrl"]["defaultValue"], "https://bridge.quovy.com")
        self.assertEqual(params["allowedAddresses"]["defaultValue"], [])
        self.assertFalse(params["allowUnpinnedImage"]["defaultValue"])
        self.assertEqual(params["noProxy"]["defaultValue"], "")
        self.assertEqual(params["replicas"]["defaultValue"], 2)
        self.assertEqual(params["replicas"]["minValue"], 1)
        self.assertEqual(params["replicas"]["maxValue"], 5)
        self.assertFalse(params["keyStored"]["defaultValue"])
        # Empty means "no key in this deployment": a redeploy never replays one.
        self.assertEqual(params["bridgeKey"]["defaultValue"], "")
        self.assertFalse(params["staticEgressIp"]["defaultValue"])
        self.assertEqual(params["logRetentionDays"]["defaultValue"], 90)
        self.assertNotIn("defaultValue", params["containerImage"])
        # Off by default so the rehearsal parameters keep deploying unchanged.
        self.assertFalse(params["keyVaultPrivateEndpoint"]["defaultValue"])
        self.assertEqual(params["keyVaultSubnetPrefix"]["defaultValue"], "10.0.250.32/28")
        self.assertFalse(params["enablePurgeProtection"]["defaultValue"])
        self.assertEqual(params["customCaCertificate"]["defaultValue"], "")
        # The bridge has no default port; 0 is the way out for a pre-0.7.0 image.
        self.assertEqual(params["healthPort"]["defaultValue"], 8080)
        self.assertEqual((params["healthPort"]["minValue"], params["healthPort"]["maxValue"]), (0, 65535))

    def test_base_name_length_fits_every_derived_name(self):
        self.assertEqual(TEMPLATE["parameters"]["baseName"]["minLength"], 3)
        self.assertEqual(TEMPLATE["parameters"]["baseName"]["maxLength"], 20)

    def test_base_name_guard_covers_the_key_vault_rules(self):
        # Key Vault names must start with a letter, end with a letter or digit
        # and hold no consecutive hyphens. The guard fails the deployment on the
        # vault name, which is evaluated before the subnet is created, so a bad
        # baseName no longer leaves a delegated subnet behind.
        variables = TEMPLATE["variables"]
        self.assertEqual(
            variables["baseNameStartsWithLetter"],
            "[contains('abcdefghijklmnopqrstuvwxyz', first(parameters('baseName')))]",
        )
        valid = variables["baseNameIsValid"]
        self.assertIn("variables('baseNameStartsWithLetter')", valid)
        self.assertIn("equals(toLower(parameters('baseName')), parameters('baseName'))", valid)
        self.assertIn("not(contains(parameters('baseName'), '--'))", valid)
        self.assertIn("not(equals(last(parameters('baseName')), '-'))", valid)
        self.assertRegex(
            variables["validBaseName"],
            r"^\[if\(variables\('baseNameIsValid'\), parameters\('baseName'\), fail\('.*consecutive hyphens.*'\)\)\]$",
        )
        self.assertIn("variables('validBaseName')", variables["keyVaultName"])

    def test_allowed_addresses_may_be_empty(self):
        # Bridge 0.11.6+ connects idle with an empty allowlist, so the template defaults
        # allowedAddresses to [] and imposes no minLength.
        param = TEMPLATE["parameters"]["allowedAddresses"]
        self.assertEqual(param["defaultValue"], [])
        self.assertNotIn("minLength", param)

    def test_image_must_be_pinned_unless_overridden(self):
        variables = TEMPLATE["variables"]
        self.assertEqual(variables["imageIsPinned"], "[contains(parameters('containerImage'), '@sha256:')]")
        self.assertRegex(
            variables["pinnedImage"],
            r"^\[if\(not\(or\(variables\('imageIsPinned'\), parameters\('allowUnpinnedImage'\)\)\), "
            r"fail\('.*allowUnpinnedImage.*'\), if\(not\(variables\('imageInRegistry'\)\), "
            r"fail\('.*containerRegistryResourceId.*'\), parameters\('containerImage'\)\)\)\]$",
        )

    def test_image_must_be_in_the_registry_the_bridge_may_pull_from(self):
        # The bridge identity holds AcrPull on containerRegistryResourceId only.
        self.assertEqual(
            TEMPLATE["variables"]["imageInRegistry"],
            "[or(not(variables('usePrivateRegistry')), equals(toLower(variables('registryLoginServer')), "
            "format('{0}{1}', toLower(variables('registryName')), environment().suffixes.acrLoginServer)))]",
        )

    def test_smb_logins_are_an_optional_env_var(self):
        # smb-login writes BRIDGE_SMB_CREDENTIALS after deployment; redeploy passes it back here.
        self.assertEqual(TEMPLATE["parameters"]["smbCredentials"]["defaultValue"], "")
        self.assertEqual(
            TEMPLATE["variables"]["smbCredentialsEnv"],
            "[if(empty(parameters('smbCredentials')), createArray(), createArray(createObject("
            "'name', 'BRIDGE_SMB_CREDENTIALS', 'value', parameters('smbCredentials'))))]",
        )

    def test_outputs(self):
        self.assertEqual(set(TEMPLATE["outputs"]), CONTRACT_OUTPUTS)
        self.assertRegex(
            TEMPLATE["outputs"]["egressIp"]["value"],
            r"^\[reference\(resourceId\('Microsoft\.Resources/deployments', format\('\{0\}-network', .*\)\.outputs\.egressIp\.value\]$",
        )
        # The public IP exists only when staticEgressIp is true; ARM evaluates
        # just the chosen branch of if(), so the reference must sit inside it.
        self.assertRegex(
            NETWORK["outputs"]["egressIp"]["value"], r"^\[if\(parameters\('staticEgressIp'\), reference\(.*\)\.ipAddress, ''\)\]$"
        )

    def test_default_image_serves_healthz_while_the_probe_is_on_by_default(self):
        # A fresh deploy with the shipped defaults must not crash-loop once keyed.
        if TEMPLATE["parameters"]["healthPort"]["defaultValue"] == 0:
            return
        image = PARAMETERS["parameters"]["containerImage"]["value"]
        match = re.search(r":(\d+)\.(\d+)\.(\d+)(?:@|$)", image)
        if match is None:
            self.skipTest("digest-only image; test_released_bridge_serves_healthz checks its bridge version")
        self.assertGreaterEqual(tuple(int(part) for part in match.groups()), bridgectl.HEALTH_SINCE_BRIDGE, image)

    def test_released_bridge_serves_healthz(self):
        # healthPort defaults on, and a pre-0.7.0 bridge fails every probe.
        version = (ROOT / "VERSION").read_text().strip()
        releases = json.loads((ROOT / "releases.json").read_text())
        entry = next((r for r in releases if r.get("version") == version), None)
        if entry is None:
            self.skipTest(f"releases.json has no entry for {version} yet")
        bridge = tuple(int(part) for part in entry["bridge"].split("."))
        self.assertGreaterEqual(bridge, bridgectl.HEALTH_SINCE_BRIDGE)

    def test_parameters_file_image_matches_contract(self):
        image = PARAMETERS["parameters"]["containerImage"]["value"]
        self.assertTrue(image.startswith("quovybridge.azurecr.io/quovy-bridge"), image)


class KeyVaultAndKey(unittest.TestCase):
    def test_template_writes_only_the_given_key(self):
        # A redeploy without bridgeKey must not touch the stored key: Quovy shows
        # a key once, so overwriting it would strand the admin.
        secret = secret_named("bridgeKeySecretName")
        self.assertEqual(secret["condition"], "[variables('keyGiven')]")
        self.assertEqual(TEMPLATE["variables"]["keyGiven"], "[not(empty(parameters('bridgeKey')))]")
        self.assertIn("variables('bridgeKeySecretName')", secret["name"])
        self.assertEqual(secret["properties"]["contentType"], bridgectl.store_secret_body("x")["properties"]["contentType"])
        self.assertEqual(kept_tags_base(secret["tags"]), "variables('tags')")
        self.assertRegex(
            secret["properties"]["value"],
            r"^\[if\(startsWith\(parameters\('bridgeKey'\), 'qbr_'\), parameters\('bridgeKey'\), fail\('[^']*qbr_[^']*'\)\)\]$",
        )
        # The only secrets a module writes are the pull token and the import state.
        for name, nested in nested_resources().items():
            with self.subTest(module=name):
                self.assertNotIn("bridgeKey", json.dumps(nested))
                secrets = [r["name"] for r in nested if r.get("type") == "Microsoft.KeyVault/vaults/secrets"]
                if "-release-import'" not in name:
                    self.assertEqual(secrets, [])
        self.assertEqual(
            [r["name"] for r in RELEASE_IMPORT["resources"] if r["type"] == "Microsoft.KeyVault/vaults/secrets"],
            [
                "[format('{0}/{1}', parameters('keyVaultName'), parameters('pullTokenSecretName'))]",
                "[format('{0}/{1}', parameters('keyVaultName'), parameters('importStateSecretName'))]",
            ],
        )

    def test_key_is_read_only_into_the_vault_secret(self):
        # A secure parameter stays out of deployment history only while it is
        # assigned to a property that expects a secret; a tag, output or env
        # value would store it in plain text.
        self.assertEqual(TEMPLATE["parameters"]["bridgeKey"]["type"], "securestring")
        secret = secret_named("bridgeKeySecretName")
        without_secret = dict(TEMPLATE, resources=[r for r in TEMPLATE["resources"] if r is not secret])
        without_secret["variables"] = {k: v for k, v in TEMPLATE["variables"].items() if k != "keyGiven"}
        self.assertNotIn("bridgeKey')", json.dumps(without_secret))
        self.assertNotIn("bridgeKey", json.dumps(TEMPLATE["outputs"]))
        self.assertNotIn("bridgeKey')", secret["name"] + json.dumps(secret.get("tags")))

    def test_bridge_starts_when_the_key_is_stored_or_given(self):
        self.assertEqual(TEMPLATE["variables"]["keyAvailable"], "[or(parameters('keyStored'), variables('keyGiven'))]")

    def test_key_vault_settings(self):
        vault = single("Microsoft.KeyVault/vaults")
        props = vault["properties"]
        self.assertTrue(props["enableRbacAuthorization"])
        self.assertTrue(props["enableSoftDelete"])
        self.assertEqual(props["softDeleteRetentionInDays"], 7)
        # Azure rejects enablePurgeProtection: false, so off must be emitted as null.
        self.assertEqual(props["enablePurgeProtection"], "[if(parameters('enablePurgeProtection'), true(), null())]")
        self.assertEqual(props["publicNetworkAccess"], "[if(parameters('keyVaultPrivateEndpoint'), 'Disabled', 'Enabled')]")
        self.assertEqual(props["networkAcls"]["bypass"], "AzureServices")
        self.assertEqual(props["networkAcls"]["defaultAction"], "[if(parameters('keyVaultPrivateEndpoint'), 'Deny', 'Allow')]")
        self.assertEqual(
            TEMPLATE["variables"]["keyVaultName"],
            "[take(format('{0}-{1}', variables('validBaseName'), variables('suffix')), 24)]",
        )

    def test_key_vault_name_fits_azure_rule_for_every_base_name(self):
        # uniqueString() is always 13 characters; the longest allowed baseName
        # is 20, so the vault name is cut at 24 and never ends on the hyphen.
        for length in (3, 20):
            with self.subTest(base_name_length=length):
                name = ("a" * length + "-" + "x" * 13)[:24]
                self.assertGreaterEqual(len(name), 3)
                self.assertLessEqual(len(name), 24)
                self.assertFalse(name.endswith("-"))

    def test_identity_gets_secrets_user_on_the_vault(self):
        (assignment,) = [
            r
            for r in resources_of("Microsoft.Authorization/roleAssignments")
            if r["scope"] == "[resourceId('Microsoft.KeyVault/vaults', variables('keyVaultName'))]"
        ]
        self.assertEqual(assignment["properties"]["principalType"], "ServicePrincipal")
        self.assertIn("variables('keyVaultSecretsUserRoleDefinitionId')", assignment["properties"]["roleDefinitionId"])
        self.assertEqual(TEMPLATE["variables"]["keyVaultSecretsUserRoleDefinitionId"], KEY_VAULT_SECRETS_USER)
        self.assertIn("userAssignedIdentities", assignment["properties"]["principalId"])

    def test_registry_grant_only_for_a_private_registry(self):
        # Without the condition every install would leave an empty nested
        # deployment in the registry resource group's history.
        access = module("registry-access-")
        self.assertEqual(access["condition"], "[variables('usePrivateRegistry')]")
        self.assertEqual(
            TEMPLATE["variables"]["usePrivateRegistry"],
            "[not(empty(parameters('containerRegistryResourceId')))]",
        )
        params = access["properties"]["parameters"]
        self.assertEqual(set(params), {"registryName", "principalId", "roleDefinitionId"})
        self.assertIn("variables('identityName')", params["principalId"]["value"])
        self.assertEqual(params["roleDefinitionId"], {"value": "[variables('acrPullRoleDefinitionId')]"})
        self.assertEqual(TEMPLATE["variables"]["acrPullRoleDefinitionId"], ACR_PULL)
        (assignment,) = access["properties"]["template"]["resources"]
        self.assertNotIn("condition", assignment)
        self.assertEqual(assignment["scope"], "[resourceId('Microsoft.ContainerRegistry/registries', parameters('registryName'))]")

    def test_app_waits_for_the_grants(self):
        app = single("Microsoft.App/containerApps")
        depends = " ".join(app["dependsOn"])
        self.assertIn("Microsoft.Authorization/roleAssignments", depends)
        self.assertIn("registry-access-", depends)


class KeyVaultPrivateEndpoint(unittest.TestCase):
    """Every private-link resource exists only when keyVaultPrivateEndpoint is true."""

    CONDITION = "[parameters('keyVaultPrivateEndpoint')]"

    def test_private_link_resources_are_conditional(self):
        self.assertEqual(module("-vault-endpoint'")["condition"], self.CONDITION)
        for resource_type in (
            "Microsoft.Network/privateDnsZones",
            "Microsoft.Network/privateDnsZones/virtualNetworkLinks",
            "Microsoft.Network/privateEndpoints",
            "Microsoft.Network/privateEndpoints/privateDnsZoneGroups",
        ):
            with self.subTest(type=resource_type):
                self.assertNotIn("condition", single_in(VAULT_ENDPOINT, resource_type))
                self.assertEqual(resources_of(resource_type), [])

    def test_zone_is_the_key_vault_private_link_zone_linked_to_the_network(self):
        self.assertEqual(VAULT_ENDPOINT["variables"]["keyVaultPrivateDnsZoneName"], "privatelink.vaultcore.azure.net")
        zone = single_in(VAULT_ENDPOINT, "Microsoft.Network/privateDnsZones")
        self.assertEqual(zone["location"], "global")
        link = single_in(VAULT_ENDPOINT, "Microsoft.Network/privateDnsZones/virtualNetworkLinks")
        self.assertFalse(link["properties"]["registrationEnabled"])
        self.assertEqual(link["properties"]["virtualNetwork"]["id"], "[parameters('virtualNetworkId')]")
        params = module("-vault-endpoint'")["properties"]["parameters"]
        self.assertEqual(params["virtualNetworkId"], {"value": "[variables('virtualNetworkId')]"})
        self.assertEqual(params["linkName"], {"value": "[format('{0}-link', parameters('baseName'))]"})
        self.assertEqual(
            TEMPLATE["variables"]["virtualNetworkId"],
            "[if(variables('useExistingNetwork'), parameters('virtualNetworkResourceId'), "
            "resourceId('Microsoft.Network/virtualNetworks', variables('vnetName')))]",
        )

    def test_endpoint_targets_the_vault_from_its_own_subnet(self):
        # A subnet delegated to Microsoft.App/environments cannot hold a private
        # endpoint NIC, so the endpoint sits in a second, undelegated subnet.
        endpoint = single_in(VAULT_ENDPOINT, "Microsoft.Network/privateEndpoints")
        self.assertEqual(endpoint["properties"]["subnet"]["id"], "[parameters('subnetId')]")
        deployment = module("-vault-endpoint'")
        params = deployment["properties"]["parameters"]
        self.assertEqual(params["subnetId"], {"value": "[variables('keyVaultSubnetId')]"})
        self.assertEqual(
            TEMPLATE["variables"]["keyVaultSubnetId"],
            "[if(variables('useExistingNetwork'), format('{0}/subnets/{1}', "
            "parameters('virtualNetworkResourceId'), variables('keyVaultSubnetName')), "
            "resourceId('Microsoft.Network/virtualNetworks/subnets', variables('vnetName'), variables('keyVaultSubnetName')))]",
        )
        self.assertNotEqual(TEMPLATE["variables"]["keyVaultSubnetName"], TEMPLATE["variables"]["subnetName"])
        (connection,) = endpoint["properties"]["privateLinkServiceConnections"]
        self.assertEqual(connection["properties"]["groupIds"], ["vault"])
        self.assertEqual(connection["properties"]["privateLinkServiceId"], "[parameters('keyVaultId')]")
        self.assertEqual(params["keyVaultId"], {"value": "[resourceId('Microsoft.KeyVault/vaults', variables('keyVaultName'))]"})
        # The subnet the endpoint sits in comes from the network module, in either network mode.
        self.assertIn("format('{0}-network'", " ".join(deployment["dependsOn"]))

    def test_zone_group_wires_the_zone_and_waits_for_the_link(self):
        group = single_in(VAULT_ENDPOINT, "Microsoft.Network/privateEndpoints/privateDnsZoneGroups")
        (config,) = group["properties"]["privateDnsZoneConfigs"]
        self.assertEqual(
            config["properties"]["privateDnsZoneId"],
            "[resourceId('Microsoft.Network/privateDnsZones', variables('keyVaultPrivateDnsZoneName'))]",
        )
        self.assertIn("Microsoft.Network/privateDnsZones/virtualNetworkLinks", " ".join(group["dependsOn"]))

    def test_app_waits_for_private_dns_so_the_secret_reference_resolves(self):
        app = single("Microsoft.App/containerApps")
        self.assertIn("format('{0}-vault-endpoint'", " ".join(app["dependsOn"]))

    def test_both_network_modes_write_the_subnets_as_children_after_the_network(self):
        subnet_module = module("bridge-subnet-", NETWORK)
        self.assertNotIn("condition", subnet_module)
        self.assertEqual(
            subnet_module["properties"]["parameters"]["virtualNetworkName"],
            {"value": "[variables('subnetVnetName')]"},
        )
        # A new network must exist before its subnets; an existing one already does.
        self.assertIn("Microsoft.Network/virtualNetworks', parameters('vnetName')", " ".join(subnet_module["dependsOn"]))
        params = module("-network'")["properties"]["parameters"]
        self.assertEqual(params["keyVaultPrivateEndpoint"], {"value": self.CONDITION})
        self.assertEqual(params["keyVaultSubnetName"], {"value": "[variables('keyVaultSubnetName')]"})
        self.assertEqual(params["keyVaultSubnetPrefix"], {"value": "[parameters('keyVaultSubnetPrefix')]"})

    def test_subnet_module_adds_the_vault_subnet_after_the_bridge_subnet(self):
        params = module("bridge-subnet-", NETWORK)["properties"]["parameters"]
        self.assertEqual(
            params["keyVaultSubnetName"],
            "[if(parameters('keyVaultPrivateEndpoint'), createObject('value', parameters('keyVaultSubnetName')), "
            "createObject('value', ''))]",
        )
        self.assertEqual(
            params["keyVaultSubnetPrefix"],
            "[if(parameters('keyVaultPrivateEndpoint'), createObject('value', parameters('keyVaultSubnetPrefix')), "
            "createObject('value', ''))]",
        )
        subnets = [
            r for r in module_template("bridge-subnet-", NETWORK)["resources"]
            if r["type"] == "Microsoft.Network/virtualNetworks/subnets"
        ]
        self.assertEqual(len(subnets), 2)
        bridge, vault = subnets
        self.assertNotIn("condition", bridge)
        self.assertEqual(vault["condition"], "[not(empty(parameters('keyVaultSubnetName')))]")
        self.assertNotIn("delegations", vault["properties"])
        self.assertEqual(vault["properties"]["privateEndpointNetworkPolicies"], "Disabled")
        # Two subnet writes on one network at once fail with AnotherOperationInProgress.
        self.assertIn("Microsoft.Network/virtualNetworks/subnets", " ".join(vault["dependsOn"]))


class ContainerApp(unittest.TestCase):
    def setUp(self):
        self.app = single("Microsoft.App/containerApps")
        self.config = self.app["properties"]["configuration"]
        self.container, self.extra_containers = app_containers(self.app)

    def test_no_ingress(self):
        self.assertNotIn("ingress", self.config)

    def test_container_name_is_fixed_for_bridgectl(self):
        # bridgectl addresses the container by this name whatever baseName is.
        self.assertEqual(self.container["name"], "quovy-bridge")

    def test_single_revision_mode_and_resources(self):
        self.assertEqual(self.config["activeRevisionsMode"], "Single")
        self.assertEqual(self.container["resources"], {"cpu": "[json('0.25')]", "memory": "0.5Gi"})
        self.assertEqual(self.container["image"], "[variables('pinnedImage')]")

    def test_uses_the_bridge_identity(self):
        identity = self.app["identity"]
        self.assertEqual(identity["type"], "UserAssigned")
        (key,) = identity["userAssignedIdentities"]
        self.assertIn("variables('identityName')", key)

    def test_secret_only_when_key_stored(self):
        self.assertRegex(
            self.config["secrets"],
            r"^\[concat\(if\(variables\('keyAvailable'\), createArray\(createObject\('name', 'bridge-key', "
            r"'keyVaultUrl', format\('\{0\}secrets/\{1\}', reference\(.*\)\.vaultUri, "
            r"variables\('bridgeKeySecretName'\)\), 'identity', resourceId\(.*\)\)\), createArray\(\)\), "
            r"variables\('customCaSecrets'\), if\(parameters\('databaseCredentialsStored'\), .*\)\]$",
        )
        self.assertEqual(TEMPLATE["variables"]["bridgeKeySecretName"], "quovy-bridge-key")

    def test_custom_ca_is_a_secret_mounted_as_a_file_only_when_given(self):
        # A secret volume is the only file mount Container Apps offers without a
        # storage account; the chain is public, the secret is just the carrier.
        variables = TEMPLATE["variables"]
        self.assertEqual(variables["useCustomCa"], "[not(empty(parameters('customCaCertificate')))]")
        self.assertEqual(
            variables["customCaSecrets"],
            "[if(variables('useCustomCa'), createArray(createObject('name', 'custom-ca', 'value', "
            "parameters('customCaCertificate'))), createArray())]",
        )
        self.assertEqual(
            variables["customCaVolumes"],
            "[if(variables('useCustomCa'), createArray(createObject('name', 'custom-ca', 'storageType', 'Secret', "
            "'secrets', createArray(createObject('secretRef', 'custom-ca', 'path', 'ca.pem')))), createArray())]",
        )
        self.assertEqual(
            variables["customCaVolumeMounts"],
            "[if(variables('useCustomCa'), createArray(createObject('volumeName', 'custom-ca', "
            "'mountPath', '/etc/quovy')), createArray())]",
        )
        self.assertEqual(
            variables["customCaEnv"],
            "[if(variables('useCustomCa'), createArray(createObject('name', 'NODE_EXTRA_CA_CERTS', 'value', "
            "variables('customCaFile'))), createArray())]",
        )
        self.assertEqual(variables["customCaFile"], "[if(variables('useCustomCa'), '/etc/quovy/ca.pem', '')]")
        self.assertEqual(
            self.app["properties"]["template"]["volumes"],
            "[concat(variables('customCaVolumes'), variables('datadogVolumes'), variables('datadogKeysVolumes'))]",
        )
        self.assertEqual(
            self.container["volumeMounts"], "[concat(variables('customCaVolumeMounts'), variables('datadogKeysVolumeMounts'))]"
        )
        self.assertIn("variables('customCaEnv')", self.container["env"])

    def test_database_credentials_only_when_stored(self):
        # One Key Vault reference, independent of keyStored, so a redeploy keeps
        # what set-database-credentials attached whether or not the bridge is parked.
        self.assertFalse(TEMPLATE["parameters"]["databaseCredentialsStored"]["defaultValue"])
        self.assertEqual(TEMPLATE["variables"]["databaseCredentialsSecretName"], "quovy-bridge-database-credentials")
        self.assertEqual(
            TEMPLATE["variables"]["databaseCredentialsEnv"],
            "[if(parameters('databaseCredentialsStored'), createArray(createObject('name', 'BRIDGE_DATABASE_CREDENTIALS', "
            "'secretRef', 'database-credentials')), createArray())]",
        )
        self.assertIn("variables('databaseCredentialsEnv')", self.container["env"])
        self.assertRegex(
            self.config["secrets"],
            r"if\(parameters\('databaseCredentialsStored'\), createArray\(createObject\('name', 'database-credentials', "
            r"'keyVaultUrl', format\('\{0\}secrets/\{1\}', reference\(.*\)\.vaultUri, "
            r"variables\('databaseCredentialsSecretName'\)\), 'identity', resourceId\(.*userAssignedIdentities.*\)\)\), createArray\(\)\)",
        )
        self.assertEqual(TEMPLATE_TEXT.count("BRIDGE_DATABASE_CREDENTIALS"), 1)
        self.assertEqual(bridgectl.DATABASE_VAULT_SECRET_NAME, "quovy-bridge-database-credentials")
        self.assertEqual(bridgectl.DATABASE_APP_SECRET_NAME, "database-credentials")

    def test_bridge_key_env_only_when_key_available(self):
        self.assertIn(
            "if(variables('keyAvailable'), concat(createArray(createObject('name', 'QUOVY_BRIDGE_KEY', "
            "'secretRef', 'bridge-key')), ",
            self.container["env"],
        )
        self.assertEqual(TEMPLATE_TEXT.count("QUOVY_BRIDGE_KEY"), 1)

    def test_written_key_rolls_a_revision_like_set_key(self):
        # set-key sets BRIDGE_KEY_VERSION; a deployment that writes a new key must
        # too, or replicas keep running on the key they started with.
        self.assertEqual(bridgectl.KEY_VERSION_ENV_NAME, "BRIDGE_KEY_VERSION")
        self.assertRegex(
            self.container["env"],
            r"if\(variables\('keyGiven'\), createArray\(createObject\('name', 'BRIDGE_KEY_VERSION', 'value', "
            r"last\(split\(reference\(resourceId\('Microsoft\.KeyVault/vaults/secrets', variables\('keyVaultName'\), "
            r"variables\('bridgeKeySecretName'\)\), '[0-9-]+'\)\.secretUriWithVersion, '/'\)\)\)\), createArray\(\)\)",
        )
        self.assertEqual(TEMPLATE_TEXT.count("BRIDGE_KEY_VERSION"), 1)

    def test_app_waits_for_the_written_key(self):
        # The platform resolves the Key Vault reference while creating the revision.
        self.assertIn(
            "[resourceId('Microsoft.KeyVault/vaults/secrets', variables('keyVaultName'), variables('bridgeKeySecretName'))]",
            self.app["dependsOn"],
        )

    def test_parked_until_key_available(self):
        # Azure rejects maxReplicas 0 and keeps one replica for a container that
        # exits, so parking is a sleep command plus a cron rule that asks for a
        # replica only inside a one-minute yearly window.
        scale = self.app["properties"]["template"]["scale"]
        self.assertEqual(scale["minReplicas"], "[if(variables('keyAvailable'), parameters('replicas'), 0)]")
        self.assertEqual(scale["maxReplicas"], "[if(variables('keyAvailable'), parameters('replicas'), 1)]")
        self.assertEqual(scale["rules"], "[if(variables('keyAvailable'), createArray(), variables('parkedScaleRules'))]")
        self.assertEqual(
            self.container["command"],
            "[if(variables('keyAvailable'), null(), variables('parkedCommand'))]",
        )
        command = TEMPLATE["variables"]["parkedCommand"]
        self.assertEqual(command[:2], ["/bin/sh", "-c"])
        self.assertIn("exec sleep infinity", command[2])
        self.assertIn("bridgectl.py set-key", command[2])
        (rule,) = TEMPLATE["variables"]["parkedScaleRules"]
        self.assertEqual(rule["name"], "parked")
        self.assertEqual(rule["custom"]["type"], "cron")
        self.assertEqual(
            rule["custom"]["metadata"],
            {"timezone": "Etc/UTC", "start": "0 0 1 1 *", "end": "1 0 1 1 *", "desiredReplicas": "1"},
        )

    def test_health_port_env_whenever_the_port_is_set(self):
        # Set while parked too, so set-key reads the port from the app to add the probe.
        self.assertIn("variables('healthEnv')", self.container["env"])
        self.assertEqual(
            TEMPLATE["variables"]["healthEnv"],
            "[if(equals(parameters('healthPort'), 0), createArray(), createArray(createObject("
            "'name', 'BRIDGE_HEALTH_PORT', 'value', string(parameters('healthPort')))))]",
        )

    def test_liveness_probe_only_on_the_keyed_revision(self):
        # The parked sleep command serves nothing and would fail every probe.
        self.assertEqual(self.container["probes"], "[variables('livenessProbes')]")
        self.assertEqual(
            TEMPLATE["variables"]["livenessProbes"],
            "[if(and(variables('keyAvailable'), not(equals(parameters('healthPort'), 0))), "
            "createArray(variables('livenessProbe')), createArray())]",
        )

    def test_set_key_adds_the_same_probe_the_template_deploys(self):
        # A set-key'd bridge and a keyStored=true redeploy must not flip-flop the probe.
        self.assertEqual(TEMPLATE["variables"]["livenessProbe"], bridgectl.liveness_probe("[parameters('healthPort')]"))

    def test_probe_tolerates_the_bridges_reconnect_window(self):
        # The bridge itself waits five minutes before answering 503; the probe
        # only adds its threshold on top.
        probe = TEMPLATE["variables"]["livenessProbe"]
        self.assertEqual(probe["httpGet"]["path"], "/healthz")
        self.assertLessEqual(probe["periodSeconds"] * probe["failureThreshold"], 120)
        self.assertGreaterEqual(probe["failureThreshold"], 2)

    def test_every_contract_env_var_is_wired(self):
        env = self.container["env"]
        self.assertIn("createObject('name', 'QUOVY_API_URL', 'value', parameters('quovyApiUrl'))", env)
        self.assertIn(
            "createObject('name', 'BRIDGE_ALLOWED_ORIGINS', 'value', join(parameters('allowedAddresses'), ','))",
            env,
        )
        self.assertIn("createObject('name', 'AZURE_CLIENT_ID', 'value', reference(", env)
        self.assertIn(".clientId)", env)
        # The bridge sends it in hello as azureResourceId so Quovy can link the bridge to its portal page.
        self.assertIn(
            "createObject('name', 'BRIDGE_AZURE_RESOURCE_ID', 'value', resourceId('Microsoft.App/containerApps', parameters('baseName')))",
            env,
        )
        self.assertEqual(single("Microsoft.App/containerApps")["name"], "[parameters('baseName')]")
        self.assertIn("variables('scopesEnv')", env)
        self.assertIn("variables('proxyEnv')", env)
        self.assertIn("variables('noProxyEnv')", env)
        self.assertIn("variables('smbCredentialsEnv')", env)
        self.assertEqual(
            TEMPLATE["variables"]["scopesEnv"],
            "[if(empty(parameters('azureIdentityScopes')), createArray(), createArray(createObject("
            "'name', 'BRIDGE_AZURE_IDENTITY_SCOPES', 'value', parameters('azureIdentityScopes'))))]",
        )
        self.assertEqual(
            TEMPLATE["variables"]["proxyEnv"],
            "[if(empty(parameters('httpsProxy')), createArray(), createArray(createObject("
            "'name', 'HTTPS_PROXY', 'value', parameters('httpsProxy'))))]",
        )
        self.assertEqual(
            TEMPLATE["variables"]["noProxyEnv"],
            "[if(empty(parameters('noProxy')), createArray(), createArray(createObject("
            "'name', 'NO_PROXY', 'value', parameters('noProxy'))))]",
        )

    def test_private_registry_uses_the_identity(self):
        self.assertRegex(
            self.config["registries"],
            r"^\[if\(variables\('usePrivateRegistry'\), createArray\(createObject\('server', "
            r"variables\('registryLoginServer'\), 'identity', resourceId\(.*userAssignedIdentities.*\)\)\), "
            r"createArray\(\)\)\]$",
        )

    def test_tags(self):
        # Customer tags for the app's name wrap the template's own tags; union() keeps the
        # template's replicas/keyStored/etc. winning on a key clash.
        self.assertEqual(
            self.app["tags"],
            "[union(coalesce(tryGet(parameters('resourceTags'), parameters('baseName')), createObject()), "
            "union(variables('tags'), createObject('replicas', string(parameters('replicas')), "
            "'keyStored', if(variables('keyAvailable'), 'true', 'false'), "
            "'databaseCredentialsStored', if(parameters('databaseCredentialsStored'), 'true', 'false'), "
            "'datadogApiKeyStored', if(parameters('datadogApiKeyStored'), 'true', 'false'))))]",
        )


class DatadogAgent(unittest.TestCase):
    def setUp(self):
        self.app = single("Microsoft.App/containerApps")
        self.variables = TEMPLATE["variables"]
        _, self.extra_containers = app_containers(self.app)

    def containers(self):
        return {
            "key vault": self.variables["datadogAgentContainerKeyVault"],
            "from quovy": self.variables["datadogAgentContainerFromQuovy"],
        }

    def test_runs_on_quovys_key_unless_a_key_is_stored(self):
        params = TEMPLATE["parameters"]
        self.assertTrue(params["datadogAgent"]["defaultValue"])
        self.assertFalse(params["datadogApiKeyStored"]["defaultValue"])
        self.assertEqual(params["datadogSite"]["defaultValue"], "datadoghq.com")
        self.assertEqual(params["datadogSite"]["allowedValues"], list(bridgectl.DATADOG_SITES))
        self.assertEqual(params["datadogAgentImage"]["defaultValue"], "")
        self.assertEqual(params["datadogTags"]["defaultValue"], "")
        # A stored key wins; a parked bridge gets no key from Quovy, so it runs no agent.
        self.assertEqual(
            self.variables["datadogKeyFromQuovy"],
            "[and(and(parameters('datadogAgent'), not(parameters('datadogApiKeyStored'))), variables('keyAvailable'))]",
        )
        self.assertEqual(
            self.variables["runDatadogAgent"], "[or(parameters('datadogApiKeyStored'), variables('datadogKeyFromQuovy'))]"
        )
        self.assertEqual(self.extra_containers, "variables('datadogAgentContainers')")
        self.assertEqual(
            self.variables["datadogAgentContainers"],
            "[if(variables('runDatadogAgent'), createArray(variables('datadogAgentContainer')), createArray())]",
        )
        self.assertEqual(
            self.variables["datadogAgentContainer"],
            "[if(variables('datadogKeyFromQuovy'), variables('datadogAgentContainerFromQuovy'), "
            "variables('datadogAgentContainerKeyVault'))]",
        )
        self.assertTrue(self.variables["datadogVolumes"].startswith("[if(variables('runDatadogAgent'), "))
        self.assertIn(
            "if(parameters('datadogApiKeyStored'), createArray(createObject('name', 'datadog-api-key'",
            self.app["properties"]["configuration"]["secrets"],
        )

    def test_set_datadog_key_builds_the_container_the_template_deploys(self):
        # A set-datadog-key'd agent and a redeploy must not differ, or every redeploy reconfigures it.
        container = json.loads(json.dumps(self.variables["datadogAgentContainerKeyVault"]))
        tags = next(item for item in container["env"] if item["name"] == "DD_TAGS")
        self.assertEqual(
            tags["value"],
            "[trim(format('env:prod deployment-model:bridge component:bridge {0}', parameters('datadogTags')))]",
        )
        self.assertEqual(bridgectl.DATADOG_BASE_TAGS, "env:prod deployment-model:bridge component:bridge")
        expected = bridgectl.datadog_agent_container(
            "[variables('pinnedAgentImage')]", "[parameters('datadogSite')]", "[variables('keyVaultName')]", tags["value"]
        )
        expected["resources"]["cpu"] = "[json('0.25')]"
        # ARM reads a string starting with [ as an expression; [[ is its escape for a literal [.
        cloud = next(item for item in expected["env"] if item["name"] == "DD_CLOUD_PROVIDER_METADATA")
        cloud["value"] = "[" + cloud["value"]
        self.assertEqual(container, expected)
        self.assertFalse(bridgectl.agent_reads_quovy_key(container))

    def test_quovys_key_reaches_the_agent_through_a_shared_directory(self):
        # The bridge (uid node) writes the files 0600 in a 0700 subdirectory of an EmptyDir
        # (world-writable at its root) and the agent, as root, reads them (rehearsal 5 probe).
        agent = self.variables["datadogAgentContainerFromQuovy"]
        self.assertTrue(bridgectl.agent_reads_quovy_key(agent))
        self.assertEqual(self.variables["datadogKeysMount"], bridgectl.DATADOG_KEYS_MOUNT)
        self.assertEqual(self.variables["datadogKeysPath"], "[format('{0}/keys', variables('datadogKeysMount'))]")
        self.assertEqual(bridgectl.DATADOG_KEYS_PATH, bridgectl.DATADOG_KEYS_MOUNT + "/keys")
        env = {item["name"]: item.get("value") for item in agent["env"]}
        self.assertEqual(env["DD_API_KEY"], "ENC[api_key]")
        self.assertEqual(env["DD_SITE"], "ENC[site]")
        self.assertIn("ENC[workspace_tag] ENC[bridge_tag]", env["DD_TAGS"])
        self.assertIn(bridgectl.DATADOG_QUOVY_TAG_HANDLES, env["DD_TAGS"])
        self.assertEqual(env["DD_SECRET_BACKEND_TYPE"], "file.text")
        self.assertEqual(env["DD_SECRET_BACKEND_CONFIG"], "[format('{{\"secrets_path\":\"{0}\"}}', variables('datadogKeysPath'))]")
        self.assertEqual(env["DD_SECRET_REFRESH_INTERVAL"], "60")
        # The agent exits without a key, and a bridge in a workspace Quovy hasn't listed never writes one.
        # system-probe resolves no ENC[] handles, so on ENC[site] it crash-loops every 2 s (rehearsal 5):
        # its s6 service goes before the entrypoint copies the service directory.
        self.assertEqual(agent["command"][:2], ["/bin/sh", "-c"])
        self.assertEqual(
            agent["command"][2],
            "[format('rm -rf /etc/services.d/sysprobe; until [ -s {0}/api_key ]; do sleep 5; done; "
            "exec /bin/entrypoint.sh', variables('datadogKeysPath'))]",
        )
        self.assertIn({"volumeName": "datadog-keys", "mountPath": "[variables('datadogKeysMount')]"}, agent["volumeMounts"])
        self.assertEqual(
            self.variables["datadogKeysEnv"],
            "[if(variables('datadogKeyFromQuovy'), createArray(createObject('name', 'BRIDGE_DATADOG_DIR', "
            "'value', variables('datadogKeysPath'))), createArray())]",
        )
        self.assertEqual(
            self.variables["datadogKeysVolumes"],
            "[if(variables('datadogKeyFromQuovy'), createArray(createObject('name', 'datadog-keys', "
            "'storageType', 'EmptyDir')), createArray())]",
        )
        bridge, _ = app_containers(self.app)
        self.assertIn("variables('datadogKeysEnv')", bridge["env"])

    def test_metrics_only(self):
        for source, container in self.containers().items():
            env = {item["name"]: item.get("value") for item in container["env"]}
            disabled = [name for name, value in env.items() if value == "false"]
            with self.subTest(source=source):
                self.assertEqual(disabled, list(bridgectl.DATADOG_DISABLED))
            for name in (
                "DD_LOGS_ENABLED",
                "DD_APM_ENABLED",
                "DD_PROCESS_AGENT_ENABLED",
                "DD_PROCESS_CONFIG_PROCESS_COLLECTION_ENABLED",
                "DD_PROCESS_CONFIG_CONTAINER_COLLECTION_ENABLED",
                # Posts a process list to the process intake even with collection off (seen on rehearsal 2).
                "DD_PROCESS_CONFIG_PROCESS_DISCOVERY_ENABLED",
                "DD_REMOTE_CONFIGURATION_ENABLED",
                # 7.78+ starts system-probe for service discovery unless told not to (byoc-azure).
                "DD_DISCOVERY_ENABLED",
                "DD_ORCHESTRATOR_EXPLORER_ENABLED",
                "DD_AGENT_TELEMETRY_ENABLED",
                # Detected kubernetes and kubelet from the environment and started their listeners (rehearsal 2).
                "DD_AUTOCONFIG_FROM_ENVIRONMENT",
            ):
                with self.subTest(source=source, variable=name):
                    self.assertEqual(env[name], "false")
            # Deploys as [] (ARM's [[ escape): an empty list queries no cloud metadata endpoint, while an
            # empty value keeps the agent's default of all six providers.
            with self.subTest(source=source, variable="DD_CLOUD_PROVIDER_METADATA"):
                self.assertEqual(env["DD_CLOUD_PROVIDER_METADATA"], "[[]")
                self.assertEqual(bridgectl.DATADOG_CLOUD_PROVIDER_METADATA, "[]")
            # Its own conf.d holds only the /healthz check, so no default host check runs.
            self.assertEqual(env["DD_CONFD_PATH"], "/etc/datadog-agent/quovy.d")
            self.assertEqual(
                container["volumeMounts"][0], {"volumeName": "datadog-checks", "mountPath": "/etc/datadog-agent/quovy.d"}
            )

    def test_api_key_is_a_key_vault_reference(self):
        self.assertEqual(self.variables["datadogApiKeySecretName"], bridgectl.DATADOG_VAULT_SECRET_NAME)
        self.assertRegex(
            self.app["properties"]["configuration"]["secrets"],
            r"if\(parameters\('datadogApiKeyStored'\), createArray\(createObject\('name', 'datadog-api-key', 'keyVaultUrl', "
            r"format\('\{0\}secrets/\{1\}', reference\(.*\)\.vaultUri, variables\('datadogApiKeySecretName'\)\), "
            r"'identity', resourceId\(.*userAssignedIdentities.*\)\)\), createArray\(\)\), if\(variables\('runDatadogAgent'\), "
            r"createArray\(createObject\('name', 'datadog-checks', 'value', variables\('datadogHttpCheck'\)\)\)",
        )
        env = {item["name"]: item for item in self.variables["datadogAgentContainerKeyVault"]["env"]}
        self.assertEqual(env["DD_API_KEY"], {"name": "DD_API_KEY", "secretRef": "datadog-api-key"})

    def test_http_check_matches_bridgectl(self):
        match = re.fullmatch(r"\[format\('(.*)', parameters\('healthPort'\)\)\]", self.variables["datadogHttpCheck"], re.DOTALL)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1).replace("{{}}", "{}").replace("{0}", "8080"), bridgectl.datadog_http_check(8080))
        self.assertIn("url: http://localhost:8080/healthz", bridgectl.datadog_http_check(8080))

    def test_agent_image_guards(self):
        guard = self.variables["pinnedAgentImage"]
        self.assertTrue(guard.startswith("[if(not(variables('runDatadogAgent')), '', "))
        for needle in (
            "empty(parameters('datadogAgentImage'))",
            "or(variables('agentImageIsPinned'), parameters('allowUnpinnedImage'))",
            "variables('agentImageInBridgeRegistry')",
            "equals(parameters('healthPort'), 0)",
        ):
            with self.subTest(guard=needle):
                self.assertIn(needle, guard)
        self.assertEqual(
            self.variables["agentImageInBridgeRegistry"],
            "[or(not(variables('usePrivateRegistry')), startsWith(parameters('datadogAgentImage'), format('{0}/', variables('registryLoginServer'))))]",
        )

    def test_parameters_file_pins_the_agent(self):
        image = PARAMETERS["parameters"]["datadogAgentImage"]["value"]
        self.assertRegex(image, r"^quovybridge\.azurecr\.io/datadog-agent@sha256:[a-f0-9]{64}$")

    def test_shipped_monitors_read_what_the_agent_sends(self):
        # Datadog turns the check's instance name bridge-healthz into the tag instance:bridge_healthz.
        monitors = json.loads((ROOT / "monitoring" / "bridge-agent-monitors.json").read_text())
        queries = {m["name"]: m["query"] for m in monitors}
        self.assertEqual(len(queries), 3)
        self.assertIn("- name: bridge-healthz", bridgectl.datadog_http_check(8080))
        for name, query in queries.items():
            with self.subTest(monitor=name):
                self.assertIn("deployment-model:bridge", query)
                self.assertIn("by {workspace,bridge}", query)
        self.assertEqual(
            sorted(re.search(r":([a-z._]+)\{", q).group(1) for q in queries.values()),
            ["datadog.agent.running", "datadog.agent.started", "network.http.can_connect"],
        )
        self.assertTrue(any("instance:bridge_healthz" in q for q in queries.values()))
        silent = next(m for m in monitors if "datadog.agent.running" in m["query"])
        self.assertTrue(silent["options"]["notify_no_data"])

    def test_shipped_monitors_match_the_ones_quovy_runs(self):
        # Quovy renders this file into the org its bridges report to from a verbatim copy in its
        # own Terraform module (bridge-health-monitors), which pins the same hash.
        digest = hashlib.sha256((ROOT / "monitoring" / "bridge-agent-monitors.json").read_bytes()).hexdigest()
        self.assertEqual(
            digest,
            MONITORS_SHA256,
            "copy monitoring/bridge-agent-monitors.json to the monorepo module and set both pins to its sha256",
        )

    def test_released_agent_matches_the_parameters_file(self):
        version = (ROOT / "VERSION").read_text().strip()
        releases = json.loads((ROOT / "releases.json").read_text())
        entry = next((r for r in releases if r.get("version") == version), None)
        if entry is None:
            self.skipTest(f"releases.json has no entry for {version} yet")
        # The agent ships from 0.2.0; v0.1.0 was tagged before it existed.
        if tuple(int(part) for part in version.split(".")) < (0, 2, 0):
            self.skipTest(f"release {version} predates the agent")
        self.assertEqual(entry.get("agentImage"), PARAMETERS["parameters"]["datadogAgentImage"]["value"])
        self.assertTrue(entry.get("agent"), "a release entry names the agent version it pins")
        # az acr import keeps the digest, so the mirror and Datadog's linux/amd64 manifest share one.
        self.assertEqual(entry.get("agentSource"), "gcr.io/datadoghq/agent@" + entry["agentImage"].split("@", 1)[1])


    def test_released_import_job_matches_the_parameters_file(self):
        # bridgectl install presets the wizard's importJobImage from releases.json importImage.
        version = (ROOT / "VERSION").read_text().strip()
        entry = next((r for r in json.loads((ROOT / "releases.json").read_text()) if r.get("version") == version), None)
        if entry is None:
            self.skipTest(f"releases.json has no entry for {version} yet")
        if tuple(int(part) for part in version.split(".")) < (0, 4, 0):
            self.skipTest(f"release {version} predates the import job")
        self.assertEqual(entry.get("importImage"), PARAMETERS["parameters"]["importJobImage"]["value"])


class Network(unittest.TestCase):
    def test_environment_is_internal_on_the_bridge_subnet(self):
        env = single("Microsoft.App/managedEnvironments")
        vnet = env["properties"]["vnetConfiguration"]
        self.assertTrue(vnet["internal"])
        self.assertEqual(vnet["infrastructureSubnetId"], "[variables('bridgeSubnetId')]")
        self.assertEqual(env["properties"]["workloadProfiles"][0]["workloadProfileType"], "Consumption")
        # The network module holds the new network and the existing network's subnet module.
        self.assertEqual(env["dependsOn"], ["[resourceId('Microsoft.Resources/deployments', format('{0}-network', parameters('baseName')))]"])

    def test_subnet_id_follows_network_mode(self):
        self.assertEqual(
            TEMPLATE["variables"]["bridgeSubnetId"],
            "[if(variables('useExistingNetwork'), format('{0}/subnets/{1}', "
            "parameters('virtualNetworkResourceId'), variables('subnetName')), "
            "resourceId('Microsoft.Network/virtualNetworks/subnets', variables('vnetName'), variables('subnetName')))]",
        )
        # The ids above name what the module creates.
        params = module("-network'")["properties"]["parameters"]
        for name in ("vnetName", "subnetName"):
            with self.subTest(parameter=name):
                self.assertEqual(params[name], {"value": f"[variables('{name}')]"})
        self.assertEqual(params["useExistingNetwork"], {"value": "[variables('useExistingNetwork')]"})
        self.assertEqual(params["virtualNetworkResourceId"], {"value": "[parameters('virtualNetworkResourceId')]"})

    def test_new_network_only_when_requested(self):
        self.assertNotIn("condition", module("-network'"))
        vnet = single_in(NETWORK, "Microsoft.Network/virtualNetworks")
        self.assertEqual(vnet["condition"], "[not(parameters('useExistingNetwork'))]")
        self.assertEqual(vnet["name"], "[parameters('vnetName')]")
        # No inline subnets: a vnet PUT carrying them replaces the whole list, so a redeploy would
        # delete a subnet the customer added (empty) or fail SubnetInUse (holding a NIC). Without
        # the property Azure keeps the subnets it has (measured 2026-11-03).
        self.assertEqual(vnet["properties"], {"addressSpace": {"addressPrefixes": ["[parameters('vnetAddressPrefix')]"]}})

    def test_subnet_module_runs_in_the_vnet_resource_group(self):
        subnet_module = module("bridge-subnet-", NETWORK)
        # Unchanged for networkMode=existing, so its deployment-history entry keeps its name.
        self.assertEqual(
            subnet_module["name"],
            "[format('bridge-subnet-{0}', uniqueString(parameters('virtualNetworkResourceId'), parameters('subnetName')))]",
        )
        self.assertEqual(subnet_module["resourceGroup"], "[variables('vnetResourceGroup')]")
        self.assertEqual(subnet_module["subscriptionId"], "[variables('vnetSubscriptionId')]")
        self.assertEqual(
            NETWORK["variables"]["vnetResourceGroup"],
            "[if(parameters('useExistingNetwork'), variables('vnetIdSegments')[4], resourceGroup().name)]",
        )
        (subnet,) = [
            r
            for r in subnet_module["properties"]["template"]["resources"]
            if r["type"] == "Microsoft.Network/virtualNetworks/subnets" and "condition" not in r
        ]
        self.assertEqual(
            subnet["properties"]["delegations"][0]["properties"]["serviceName"],
            "Microsoft.App/environments",
        )
        self.assertIn("natGatewayId", subnet_module["properties"]["parameters"])
        # Azure's default, written out: without it what-if shows the bridge subnet going to
        # Enabled on every redeploy, although Azure sets Disabled (measured 2026-11-03).
        self.assertEqual(subnet["properties"]["privateEndpointNetworkPolicies"], "Disabled")

    def test_bridge_subnet_put_carries_the_network_security_group(self):
        # A subnet PUT without networkSecurityGroup detaches the subnet's group, so a customer's
        # group survives a redeploy only if the template names it on every write.
        self.assertEqual(TEMPLATE["parameters"]["networkSecurityGroupId"]["defaultValue"], "")
        self.assertEqual(
            module("-network'")["properties"]["parameters"]["networkSecurityGroupId"],
            {"value": "[variables('validNetworkSecurityGroupId')]"},
        )
        subnet_module = module("bridge-subnet-", NETWORK)
        self.assertEqual(
            subnet_module["properties"]["parameters"]["networkSecurityGroupId"],
            {"value": "[parameters('networkSecurityGroupId')]"},
        )
        (subnet,) = [
            r
            for r in subnet_module["properties"]["template"]["resources"]
            if r["type"] == "Microsoft.Network/virtualNetworks/subnets" and "condition" not in r
        ]
        self.assertEqual(
            subnet["properties"]["networkSecurityGroup"],
            "[if(empty(parameters('networkSecurityGroupId')), null(), createObject('id', parameters('networkSecurityGroupId')))]",
        )

    def subnet_writes(self):
        """The bridge subnet module's (bridge subnet, vault subnet) resources."""
        resources = module("bridge-subnet-", NETWORK)["properties"]["template"]["resources"]
        subnets = [r for r in resources if r["type"] == "Microsoft.Network/virtualNetworks/subnets"]
        (bridge,) = [r for r in subnets if "condition" not in r]
        (vault,) = [r for r in subnets if "condition" in r]
        return bridge, vault

    def test_bridge_subnet_put_carries_the_route_table_and_service_endpoints(self):
        # A subnet PUT without routeTable detaches the customer's route table (and with it, say, egress
        # through their firewall) and one without serviceEndpoints clears them, so both ride every write.
        self.assertEqual(TEMPLATE["parameters"]["routeTableId"]["defaultValue"], "")
        self.assertEqual(TEMPLATE["parameters"]["serviceEndpoints"]["defaultValue"], [])
        network_parameters = module("-network'")["properties"]["parameters"]
        self.assertEqual(network_parameters["routeTableId"], {"value": "[variables('validRouteTableId')]"})
        self.assertEqual(network_parameters["serviceEndpoints"], {"value": "[parameters('serviceEndpoints')]"})
        subnet_parameters = module("bridge-subnet-", NETWORK)["properties"]["parameters"]
        for name in ("routeTableId", "serviceEndpoints"):
            with self.subTest(parameter=name):
                self.assertEqual(subnet_parameters[name], {"value": f"[parameters('{name}')]"})
        bridge, _ = self.subnet_writes()
        self.assertEqual(
            bridge["properties"]["routeTable"],
            "[if(empty(parameters('routeTableId')), null(), createObject('id', parameters('routeTableId')))]",
        )
        # null when empty, so a fresh install sends the same PUT as before the parameter existed.
        self.assertEqual(
            bridge["properties"]["serviceEndpoints"],
            "[if(empty(parameters('serviceEndpoints')), null(), parameters('serviceEndpoints'))]",
        )

    def test_vault_subnet_put_carries_the_network_security_group(self):
        self.assertEqual(TEMPLATE["parameters"]["keyVaultSubnetNetworkSecurityGroupId"]["defaultValue"], "")
        self.assertEqual(
            module("-network'")["properties"]["parameters"]["keyVaultSubnetNetworkSecurityGroupId"],
            {"value": "[variables('validKeyVaultSubnetNetworkSecurityGroupId')]"},
        )
        # Passed only with the endpoint, like the subnet's name and range.
        self.assertEqual(
            module("bridge-subnet-", NETWORK)["properties"]["parameters"]["keyVaultSubnetNetworkSecurityGroupId"],
            "[if(parameters('keyVaultPrivateEndpoint'), createObject('value', parameters('keyVaultSubnetNetworkSecurityGroupId')), "
            "createObject('value', ''))]",
        )
        _, vault = self.subnet_writes()
        self.assertEqual(
            vault["properties"]["networkSecurityGroup"],
            "[if(empty(parameters('keyVaultSubnetNetworkSecurityGroupId')), null(), "
            "createObject('id', parameters('keyVaultSubnetNetworkSecurityGroupId')))]",
        )

    def test_route_table_and_vault_group_ids_are_checked_before_the_subnets_are_written(self):
        for parameter, prefix, valid_name, resource_type in (
            ("routeTableId", "routeTableId", "validRouteTableId", "routetables"),
            ("keyVaultSubnetNetworkSecurityGroupId", "vaultNsgId", "validKeyVaultSubnetNetworkSecurityGroupId", "networksecuritygroups"),
            ("keyVaultSubnetRouteTableId", "vaultRouteTableId", "validKeyVaultSubnetRouteTableId", "routetables"),
            ("natGatewayId", "natGatewayId", "validNatGatewayId", "natgateways"),
        ):
            with self.subTest(parameter=parameter):
                variables = TEMPLATE["variables"]
                self.assertEqual(variables[f"{prefix}Segments"], f"[split(toLower(parameters('{parameter}')), '/')]")
                valid = variables[f"{prefix}IsValid"]
                self.assertTrue(valid.startswith(
                    f"[or(empty(parameters('{parameter}')), if(not(equals(length(variables('{prefix}Segments')), 9)), false(), "
                ))
                for index, segment in ((1, "subscriptions"), (3, "resourcegroups"), (5, "providers"), (6, "microsoft.network"), (7, resource_type)):
                    self.assertIn(f"equals(variables('{prefix}Segments')[{index}], '{segment}')", valid)
                # natGatewayId's check sits inside the staticEgressIp one, so only its tail is anchored.
                start = "" if parameter == "natGatewayId" else "^\\["
                self.assertRegex(
                    variables[valid_name],
                    rf"{start}if\(variables\('{prefix}IsValid'\), parameters\('{parameter}'\), fail\('{parameter} must be [^']*'\)\)\)?\]$",
                )

    def test_a_customer_nat_gateway_is_refused_beside_static_egress(self):
        # staticEgressIp attaches the template's own gateway; a subnet takes one.
        self.assertTrue(TEMPLATE["variables"]["validNatGatewayId"].startswith(
            "[if(and(parameters('staticEgressIp'), not(empty(parameters('natGatewayId')))), fail('Set staticEgressIp or natGatewayId, not both"
        ))

    def test_bridge_subnet_put_carries_the_customer_nat_gateway_without_static_egress(self):
        # A subnet PUT with natGateway null detaches the customer's gateway, and with it their egress path.
        self.assertEqual(TEMPLATE["parameters"]["natGatewayId"]["defaultValue"], "")
        self.assertEqual(module("-network'")["properties"]["parameters"]["natGatewayId"], {"value": "[variables('validNatGatewayId')]"})
        self.assertEqual(
            NETWORK["variables"]["subnetNatGatewayId"],
            "[if(parameters('staticEgressIp'), resourceId('Microsoft.Network/natGateways', parameters('natGatewayName')), parameters('natGatewayId'))]",
        )
        self.assertEqual(
            module("bridge-subnet-", NETWORK)["properties"]["parameters"]["natGatewayId"], {"value": "[variables('subnetNatGatewayId')]"}
        )

    def test_vault_subnet_put_carries_the_route_table_and_service_endpoints(self):
        self.assertEqual(TEMPLATE["parameters"]["keyVaultSubnetRouteTableId"]["defaultValue"], "")
        self.assertEqual(TEMPLATE["parameters"]["keyVaultSubnetServiceEndpoints"]["defaultValue"], [])
        network_parameters = module("-network'")["properties"]["parameters"]
        self.assertEqual(network_parameters["keyVaultSubnetRouteTableId"], {"value": "[variables('validKeyVaultSubnetRouteTableId')]"})
        self.assertEqual(network_parameters["keyVaultSubnetServiceEndpoints"], {"value": "[parameters('keyVaultSubnetServiceEndpoints')]"})
        subnet_parameters = module("bridge-subnet-", NETWORK)["properties"]["parameters"]
        for name, empty in (("keyVaultSubnetRouteTableId", "''"), ("keyVaultSubnetServiceEndpoints", "createArray()")):
            with self.subTest(parameter=name):
                self.assertEqual(
                    subnet_parameters[name],
                    f"[if(parameters('keyVaultPrivateEndpoint'), createObject('value', parameters('{name}')), createObject('value', {empty}))]",
                )
        _, vault = self.subnet_writes()
        self.assertEqual(
            vault["properties"]["routeTable"],
            "[if(empty(parameters('keyVaultSubnetRouteTableId')), null(), createObject('id', parameters('keyVaultSubnetRouteTableId')))]",
        )
        self.assertEqual(
            vault["properties"]["serviceEndpoints"],
            "[if(empty(parameters('keyVaultSubnetServiceEndpoints')), null(), parameters('keyVaultSubnetServiceEndpoints'))]",
        )

    def test_network_security_group_id_is_checked_before_the_subnet_is_written(self):
        variables = TEMPLATE["variables"]
        self.assertEqual(variables["nsgIdSegments"], "[split(toLower(parameters('networkSecurityGroupId')), '/')]")
        valid = variables["nsgIdIsValid"]
        self.assertTrue(valid.startswith("[or(empty(parameters('networkSecurityGroupId')), if(not(equals(length(variables('nsgIdSegments')), 9)), false(), "))
        # Each segment by position, so an id with its parts out of order is refused here, not by the subnet PUT.
        for index, segment in ((1, "subscriptions"), (3, "resourcegroups"), (5, "providers"), (6, "microsoft.network"), (7, "networksecuritygroups")):
            with self.subTest(segment=segment):
                self.assertIn(f"equals(variables('nsgIdSegments')[{index}], '{segment}')", valid)
        self.assertRegex(
            variables["validNetworkSecurityGroupId"],
            r"^\[if\(variables\('nsgIdIsValid'\), parameters\('networkSecurityGroupId'\), fail\('networkSecurityGroupId must be .*'\)\)\]$",
        )

    def test_static_egress_resources_are_conditional(self):
        for resource_type in ("Microsoft.Network/publicIPAddresses", "Microsoft.Network/natGateways"):
            with self.subTest(type=resource_type):
                self.assertEqual(single_in(NETWORK, resource_type)["condition"], "[parameters('staticEgressIp')]")
        self.assertEqual(single_in(NETWORK, "Microsoft.Network/publicIPAddresses")["sku"]["name"], "Standard")
        params = module("-network'")["properties"]["parameters"]
        self.assertEqual(params["natGatewayName"], {"value": "[variables('natGatewayName')]"})
        self.assertEqual(params["egressIpName"], {"value": "[variables('egressIpName')]"})


class Logs(unittest.TestCase):
    def diagnostic_setting(self, name):
        settings = [r for r in resources_of("Microsoft.Insights/diagnosticSettings") if r["name"] == name]
        self.assertEqual(len(settings), 1, f"expected one diagnostic setting named {name}")
        return settings[0]

    def test_environment_logs_go_through_azure_monitor(self):
        # The log-analytics destination needs listKeys().primarySharedKey, which
        # lands in the deployment history readable by any Reader on the group.
        env = single("Microsoft.App/managedEnvironments")
        self.assertEqual(env["properties"]["appLogsConfiguration"], {"destination": "azure-monitor"})
        self.assertNotIn("listKeys", TEMPLATE_TEXT)
        self.assertNotIn("sharedKey", TEMPLATE_TEXT)

    def test_diagnostic_setting_sends_console_and_system_logs_to_the_workspace(self):
        setting = self.diagnostic_setting("quovy-bridge-logs")
        self.assertEqual(setting["scope"], "[resourceId('Microsoft.App/managedEnvironments', variables('environmentName'))]")
        self.assertEqual(setting["properties"]["workspaceId"], "[variables('effectiveLogWorkspaceId')]")
        categories = {log["category"]: log["enabled"] for log in setting["properties"]["logs"]}
        self.assertEqual(categories, {"ContainerAppConsoleLogs": True, "ContainerAppSystemLogs": True})
        depends = " ".join(setting["dependsOn"])
        self.assertIn("Microsoft.App/managedEnvironments", depends)
        self.assertIn("Microsoft.OperationalInsights/workspaces", depends)

    def test_key_vault_diagnostic_setting_sends_audit_events_to_the_workspace(self):
        setting = self.diagnostic_setting("quovy-bridge-vault-logs")
        self.assertEqual(setting["scope"], "[resourceId('Microsoft.KeyVault/vaults', variables('keyVaultName'))]")
        self.assertEqual(setting["properties"]["workspaceId"], "[variables('effectiveLogWorkspaceId')]")
        categories = {log["category"]: log["enabled"] for log in setting["properties"]["logs"]}
        self.assertEqual(categories, {"AuditEvent": True})
        depends = " ".join(setting["dependsOn"])
        self.assertIn("Microsoft.KeyVault/vaults", depends)
        self.assertIn("Microsoft.OperationalInsights/workspaces", depends)

    def test_log_workspace_is_conditional_on_external_workspace_id(self):
        self.assertEqual(TEMPLATE["parameters"]["logAnalyticsWorkspaceResourceId"]["defaultValue"], "")
        variables = TEMPLATE["variables"]
        self.assertEqual(variables["logWorkspaceIdSegments"], "[split(toLower(parameters('logAnalyticsWorkspaceResourceId')), '/')]")
        valid = variables["logWorkspaceIdIsValid"]
        self.assertTrue(valid.startswith("[or(empty(parameters('logAnalyticsWorkspaceResourceId')), if(not(equals(length(variables('logWorkspaceIdSegments')), 9)), false(), "))
        for index, segment in ((1, "subscriptions"), (3, "resourcegroups"), (5, "providers"), (6, "microsoft.operationalinsights"), (7, "workspaces")):
            with self.subTest(segment=segment):
                self.assertIn(f"equals(variables('logWorkspaceIdSegments')[{index}], '{segment}')", valid)
        self.assertRegex(
            variables["validLogAnalyticsWorkspaceResourceId"],
            r"^\[if\(variables\('logWorkspaceIdIsValid'\), parameters\('logAnalyticsWorkspaceResourceId'\), fail\('logAnalyticsWorkspaceResourceId must be [^']*'\)\)\]$",
        )
        self.assertEqual(variables["createLogWorkspace"], "[empty(variables('validLogAnalyticsWorkspaceResourceId'))]")
        self.assertEqual(
            variables["effectiveLogWorkspaceId"],
            "[if(variables('createLogWorkspace'), resourceId('Microsoft.OperationalInsights/workspaces', variables('logWorkspaceName')), variables('validLogAnalyticsWorkspaceResourceId'))]",
        )
        workspace = single("Microsoft.OperationalInsights/workspaces")
        self.assertEqual(workspace["condition"], "[variables('createLogWorkspace')]")

    def test_sentinel_env_vars_and_validations(self):
        params = TEMPLATE["parameters"]
        self.assertEqual(params["sentinelLogsEndpoint"]["defaultValue"], "")
        self.assertEqual(params["sentinelDcrImmutableId"]["defaultValue"], "")
        self.assertEqual(params["sentinelStreamName"]["defaultValue"], "Custom-QuovyBridgeAudit_CL")
        self.assertEqual(params["sentinelDcrResourceId"]["defaultValue"], "")
        variables = TEMPLATE["variables"]
        self.assertIn("fail('Set both sentinelLogsEndpoint and sentinelDcrImmutableId, or leave both empty')", variables["validSentinelLogsEndpoint"])
        self.assertIn("fail('sentinelLogsEndpoint must be an Azure Monitor Logs Ingestion URI", variables["validSentinelLogsEndpoint"])
        self.assertIn("fail('sentinelDcrImmutableId must be a Data Collection Rule immutable ID", variables["validSentinelDcrImmutableId"])
        self.assertIn("fail('sentinelStreamName must match Custom-<name>_CL", variables["validSentinelStreamName"])
        self.assertIn("fail('sentinelDcrResourceId requires both sentinelLogsEndpoint and sentinelDcrImmutableId')", variables["validSentinelDcrResourceId"])
        self.assertIn("fail('sentinelDcrResourceId must be a Data Collection Rule resource ID", variables["validSentinelDcrResourceId"])
        for index, segment in ((1, "subscriptions"), (3, "resourcegroups"), (5, "providers"), (6, "microsoft.insights"), (7, "datacollectionrules")):
            with self.subTest(segment=segment):
                self.assertIn(f"equals(variables('sentinelDcrIdSegments')[{index}], '{segment}')", variables["sentinelDcrIdIsValid"])
        self.assertEqual(
            variables["sentinelConfigured"],
            "[and(not(empty(variables('validSentinelLogsEndpoint'))), not(empty(variables('validSentinelDcrImmutableId'))))]",
        )
        sentinel_env = variables["sentinelEnv"]
        self.assertTrue(sentinel_env.startswith("[if(variables('sentinelConfigured'), createArray("))
        for env_name in ("BRIDGE_SENTINEL_ENDPOINT", "BRIDGE_SENTINEL_DCR_ID", "BRIDGE_SENTINEL_STREAM"):
            self.assertIn(env_name, sentinel_env)
        bridge, _ = app_containers(single("Microsoft.App/containerApps"))
        self.assertIn("variables('sentinelEnv')", bridge["env"])

    def test_sentinel_dcr_role_assignment_module(self):
        sentinel_mod = module("sentinel-access-")
        self.assertEqual(sentinel_mod["condition"], "[variables('grantSentinelDcrAccess')]")
        self.assertEqual(sentinel_mod["subscriptionId"], "[variables('sentinelDcrSubscriptionId')]")
        self.assertEqual(sentinel_mod["resourceGroup"], "[variables('sentinelDcrResourceGroup')]")
        self.assertEqual(
            sentinel_mod["properties"]["parameters"]["roleDefinitionId"],
            {"value": "[variables('monitoringMetricsPublisherRoleDefinitionId')]"},
        )
        self.assertEqual(TEMPLATE["variables"]["monitoringMetricsPublisherRoleDefinitionId"], MONITORING_METRICS_PUBLISHER)
        nested = sentinel_mod["properties"]["template"]
        self.assertEqual(len(nested["resources"]), 1)
        role = nested["resources"][0]
        self.assertEqual(role["type"], "Microsoft.Authorization/roleAssignments")
        self.assertEqual(role["properties"]["principalType"], "ServicePrincipal")
        self.assertIn("Microsoft.Insights/dataCollectionRules", role["scope"])
        app = single("Microsoft.App/containerApps")
        self.assertTrue(any("sentinel-access-" in dep for dep in app["dependsOn"]))


# Diagnostic settings, role assignments and DNS zone groups do not accept tags;
# deployments carry their own.
UNTAGGABLE = (
    "Microsoft.Authorization/roleAssignments",
    "Microsoft.Insights/diagnosticSettings",
    "Microsoft.Network/privateEndpoints/privateDnsZoneGroups",
    # Subnets are child resources Azure does not tag.
    "Microsoft.Network/virtualNetworks/subnets",
    "Microsoft.Resources/deployments",
)


class ResourceTags(unittest.TestCase):
    """resourceTags carries a customer's tags through a redeploy."""

    def test_parameter_defaults_to_an_empty_object(self):
        self.assertEqual(TEMPLATE["parameters"]["resourceTags"]["type"], "object")
        self.assertEqual(TEMPLATE["parameters"]["resourceTags"]["defaultValue"], {})

    def test_every_taggable_resource_keeps_its_customer_tags_keyed_by_name(self):
        # Each resource unions the customer's tags for its own name under its template tags, in
        # main and every module. union() keeps the template tag winning a clash (ARM: last arg wins).
        seen = 0
        for label, template in all_templates():
            for resource in template["resources"]:
                if resource["type"] in UNTAGGABLE:
                    continue
                seen += 1
                with self.subTest(template=label, type=resource["type"], name=resource["name"]):
                    expression = resource["tags"]
                    base = kept_tags_base(expression)
                    self.assertIsNotNone(base, expression)
                    if resource["type"] == "Microsoft.App/containerApps":
                        self.assertTrue(base.startswith("union(variables('tags'), createObject("), base)
                    else:
                        self.assertEqual(base, "variables('tags')" if label == "main" else "parameters('tags')")
                    # Keyed by the resource's own name wherever the name is a plain variable or parameter,
                    # so redeploy (which keys resourceTags by az-resource-list name) lines up with it.
                    name = resource["name"]
                    name_expr = name[1:-1] if name.startswith("[") and name.endswith("]") else None
                    if name_expr and re.fullmatch(r"(variables|parameters)\('\w+'\)", name_expr):
                        self.assertEqual(KEPT_TAGS_RE.fullmatch(expression).group("key"), name_expr)
        self.assertGreater(seen, 10)


class Hygiene(unittest.TestCase):
    def test_every_top_level_resource_is_tagged(self):
        for resource in TEMPLATE["resources"]:
            if resource["type"] in UNTAGGABLE:
                continue
            with self.subTest(type=resource["type"]):
                self.assertIn(WORKLOAD_TAG, json.dumps(resource.get("tags")) + json.dumps(TEMPLATE["variables"]["tags"]))
        self.assertEqual(TEMPLATE["variables"]["tags"], {"workload": WORKLOAD_TAG})

    def test_every_module_resource_is_tagged(self):
        for fragment, template in (
            ("-network'", NETWORK),
            ("-vault-endpoint'", VAULT_ENDPOINT),
            ("-release-import'", RELEASE_IMPORT),
            ("-import-job'", IMPORT_JOB),
        ):
            self.assertEqual(module(fragment)["properties"]["parameters"]["tags"], {"value": "[variables('tags')]"})
            # Every module takes resourceTags and unions each resource's own tags under parameters('tags').
            self.assertEqual(module(fragment)["properties"]["parameters"]["resourceTags"], {"value": "[parameters('resourceTags')]"})
            for resource in template["resources"]:
                if resource["type"] in UNTAGGABLE:
                    continue
                with self.subTest(module=fragment, type=resource["type"]):
                    self.assertEqual(kept_tags_base(resource["tags"]), "parameters('tags')")

    def test_depends_on_entries_are_plain(self):
        # ARM rejects dependsOn entries built with if() or starting with concat().
        for label, template in all_templates():
            for resource in template["resources"]:
                for entry in resource.get("dependsOn") or []:
                    with self.subTest(template=label, type=resource["type"], entry=entry):
                        self.assertFalse(entry.startswith("[if("))
                        self.assertFalse(entry.startswith("[concat("))

    def test_conditional_resources_are_referenced_only_inside_if(self):
        # reference() on a resource whose condition is false fails the deployment
        # unless the call sits in the branch of an if() that the condition selects.
        for label, template in all_templates():
            own = dict(template, resources=[r for r in template["resources"] if r["type"] != "Microsoft.Resources/deployments"])
            text = json.dumps(own)
            conditional_names = [r["name"] for r in own["resources"] if "condition" in r]
            for name in conditional_names:
                fragment = re.sub(r"^\[|\]$", "", name)
                pattern = re.escape("reference(resourceId('") + r"[^']+', " + re.escape(fragment)
                for match in re.finditer(pattern, text):
                    with self.subTest(template=label, resource=name):
                        self.assertIn("[if(", text[max(0, match.start() - 80) : match.start()])

    def test_log_workspace_uses_retention_parameter(self):
        workspace = single("Microsoft.OperationalInsights/workspaces")
        self.assertEqual(workspace["properties"]["retentionInDays"], "[parameters('logRetentionDays')]")


KEY_VAULT_SECRETS_OFFICER = "b86a8fe4-44ce-4948-aee5-eccb2c155cd7"
CONTAINER_APPS_CONTRIBUTOR = "358470bc-b998-42bd-ab17-a7e34c199c0f"
IMPORT_JOB_ENV = {
    "AZURE_CLIENT_ID",
    "VAULT_NAME",
    "PULL_TOKEN_SECRET",
    "PULL_TOKEN_NAME",
    "STATE_SECRET",
    "SOURCE_REGISTRY",
    "RELEASE_REPOSITORY",
    "RELEASE_TAG",
    "TARGET_REGISTRY_ID",
    "CONTAINER_APP_ID",
    "CONTAINER_NAME",
    "AUTO_UPGRADE",
    "MAX_FAILURES",
    "TOKEN_WARN_DAYS",
}


def assignment_scoped(template, scope):
    (assignment,) = [
        r for r in template["resources"] if r.get("type") == "Microsoft.Authorization/roleAssignments" and r["scope"] == scope
    ]
    return assignment


def import_secret(parameter):
    (secret,) = [
        r for r in RELEASE_IMPORT["resources"]
        if r["type"] == "Microsoft.KeyVault/vaults/secrets" and f"parameters('{parameter}')" in r["name"]
    ]
    return secret


class ReleaseImport(unittest.TestCase):
    """The pull token, the import at deployment and the scheduled import job."""

    def test_modules_run_only_with_a_token(self):
        for fragment in ("-release-import'", "-import-job'"):
            with self.subTest(module=fragment):
                self.assertEqual(module(fragment)["condition"], "[variables('importJobEnabled')]")
        params = module("-release-import'")["properties"]["parameters"]
        self.assertEqual(params["pullTokenSecretName"], {"value": "[variables('pullTokenSecretName')]"})
        self.assertEqual(params["importStateSecretName"], {"value": "[variables('importStateSecretName')]"})
        self.assertEqual(params["identityName"], {"value": "[variables('importIdentityName')]"})
        self.assertEqual(module("-import-job'")["properties"]["parameters"]["identityName"], params["identityName"])

    def test_token_reaches_only_its_secret_and_the_script_secure_value(self):
        # Anywhere else (a tag, an output, a plain env value, a name) stores it in plain text.
        # A module parameter keeps it out of deployment history only while the module declares it secure.
        self.assertEqual(TEMPLATE["parameters"]["pullToken"]["type"], "securestring")
        self.assertEqual(RELEASE_IMPORT["parameters"]["pullToken"]["type"], "securestring")
        deployment = module("-release-import'")
        self.assertEqual(deployment["properties"]["parameters"]["pullToken"], {"value": "[parameters('pullToken')]"})
        rest = dict(TEMPLATE, resources=[r for r in TEMPLATE["resources"] if r is not deployment])
        rest["variables"] = {k: v for k, v in TEMPLATE["variables"].items() if k != "pullTokenGiven"}
        self.assertNotIn("parameters('pullToken')", json.dumps(rest))
        self.assertNotIn("parameters('pullToken')", json.dumps(dict(deployment["properties"]["parameters"], pullToken=None)))
        secret = import_secret("pullTokenSecretName")
        self.assertEqual(secret["properties"]["value"], "[parameters('pullToken')]")
        script = single_in(RELEASE_IMPORT, "Microsoft.Resources/deploymentScripts")
        (token_env,) = [e for e in script["properties"]["environmentVariables"] if e["name"] == "PULL_TOKEN"]
        self.assertEqual(token_env, {"name": "PULL_TOKEN", "secureValue": "[parameters('pullToken')]"})
        inner = dict(RELEASE_IMPORT, resources=[r for r in RELEASE_IMPORT["resources"] if r is not secret and r is not script])
        inner["variables"] = {k: v for k, v in RELEASE_IMPORT["variables"].items() if k != "pullTokenGiven"}
        inner["parameters"] = {}
        self.assertNotIn("parameters('pullToken')", json.dumps(inner))
        self.assertEqual(RELEASE_IMPORT["variables"]["pullTokenGiven"], "[not(empty(parameters('pullToken')))]")
        script_rest = dict(script, properties=dict(script["properties"], environmentVariables=[
            e for e in script["properties"]["environmentVariables"] if e["name"] != "PULL_TOKEN"
        ]))
        self.assertNotIn("parameters('pullToken')", json.dumps(script_rest))
        self.assertNotIn("parameters('pullToken')", secret["name"] + json.dumps(secret.get("tags")))
        self.assertNotIn("pullToken'", json.dumps(TEMPLATE["outputs"]))
        self.assertNotIn("outputs", RELEASE_IMPORT)

    def test_token_secret_carries_its_expiry(self):
        secret = import_secret("pullTokenSecretName")
        self.assertEqual(secret["condition"], "[variables('pullTokenGiven')]")
        self.assertEqual(TEMPLATE["variables"]["pullTokenSecretName"], "quovy-bridge-pull-token")
        self.assertEqual(secret["properties"]["attributes"], "[parameters('pullTokenAttributes')]")
        attributes = module("-release-import'")["properties"]["parameters"]["pullTokenAttributes"]["value"]
        self.assertIn("dateTimeToEpoch(format('{0}T00:00:00Z', parameters('pullTokenExpiry')))", attributes["exp"])

    def test_state_secret_is_reset_only_with_a_new_token(self):
        # A redeploy with pullTokenStored keeps the job's failure count.
        secret = import_secret("importStateSecretName")
        self.assertEqual(secret["condition"], "[variables('pullTokenGiven')]")
        self.assertEqual(TEMPLATE["variables"]["importStateSecretName"], "quovy-bridge-import-state")
        self.assertEqual(secret["properties"]["value"], "{}")

    def test_job_reads_one_secret_and_writes_one_other(self):
        read = assignment_scoped(
            RELEASE_IMPORT,
            "[resourceId('Microsoft.KeyVault/vaults/secrets', parameters('keyVaultName'), parameters('pullTokenSecretName'))]",
        )
        write = assignment_scoped(
            RELEASE_IMPORT,
            "[resourceId('Microsoft.KeyVault/vaults/secrets', parameters('keyVaultName'), parameters('importStateSecretName'))]",
        )
        for assignment, role in ((read, "keyVaultSecretsUserRoleDefinitionId"), (write, "keyVaultSecretsOfficerRoleDefinitionId")):
            with self.subTest(role=role):
                self.assertNotIn("condition", assignment)
                self.assertIn(f"variables('{role}')", assignment["properties"]["roleDefinitionId"])
                self.assertIn("parameters('identityName')", assignment["properties"]["principalId"])
        self.assertEqual(RELEASE_IMPORT["variables"]["keyVaultSecretsUserRoleDefinitionId"], KEY_VAULT_SECRETS_USER)
        self.assertEqual(RELEASE_IMPORT["variables"]["keyVaultSecretsOfficerRoleDefinitionId"], KEY_VAULT_SECRETS_OFFICER)
        vault_wide = [
            r for r in RELEASE_IMPORT["resources"]
            if r["type"] == "Microsoft.Authorization/roleAssignments" and "Microsoft.KeyVault/vaults'" in r["scope"]
        ]
        self.assertEqual(vault_wide, [])

    def test_import_identity_imports_into_the_registry(self):
        access = module("registry-import-access-", RELEASE_IMPORT)
        self.assertNotIn("condition", access)
        self.assertEqual(access["subscriptionId"], "[parameters('registrySubscriptionId')]")
        self.assertEqual(access["resourceGroup"], "[parameters('registryResourceGroup')]")
        params = access["properties"]["parameters"]
        self.assertIn("parameters('identityName')", params["principalId"]["value"])
        self.assertEqual(params["roleDefinitionId"], {"value": "[variables('importerRoleDefinitionId')]"})
        self.assertEqual(RELEASE_IMPORT["variables"]["importerRoleDefinitionId"], CONTAINER_REGISTRY_DATA_IMPORTER)
        # The same module as the bridge's AcrPull grant.
        self.assertEqual(access["properties"]["template"], module_template("registry-access-"))

    def test_roll_role_only_with_auto_upgrade_and_only_on_the_app(self):
        roll = assignment_scoped(IMPORT_JOB, "[resourceId('Microsoft.App/containerApps', parameters('containerAppName'))]")
        self.assertEqual(roll["condition"], "[parameters('autoUpgrade')]")
        self.assertIn("containerAppsContributorRoleDefinitionId", roll["properties"]["roleDefinitionId"])
        self.assertIn("parameters('identityName')", roll["properties"]["principalId"])
        self.assertEqual(IMPORT_JOB["variables"]["containerAppsContributorRoleDefinitionId"], CONTAINER_APPS_CONTRIBUTOR)
        params = module("-import-job'")["properties"]["parameters"]
        self.assertEqual(params["containerAppName"], {"value": "[parameters('baseName')]"})
        self.assertEqual(params["autoUpgrade"], {"value": "[parameters('autoUpgrade')]"})
        self.assertFalse(TEMPLATE["parameters"]["autoUpgrade"]["defaultValue"])

    def test_import_identity_is_not_the_bridge_identity(self):
        identity = single_in(RELEASE_IMPORT, "Microsoft.ManagedIdentity/userAssignedIdentities")
        self.assertEqual(identity["name"], "[parameters('identityName')]")
        self.assertNotEqual(TEMPLATE["variables"]["importIdentityName"], TEMPLATE["variables"]["identityName"])
        for template, resource_type in ((RELEASE_IMPORT, "Microsoft.Resources/deploymentScripts"), (IMPORT_JOB, "Microsoft.App/jobs")):
            with self.subTest(type=resource_type):
                (identity_id,) = single_in(template, resource_type)["identity"]["userAssignedIdentities"]
                self.assertIn("parameters('identityName')", identity_id)

    def test_deployment_script_imports_before_the_app_is_created(self):
        script = single_in(RELEASE_IMPORT, "Microsoft.Resources/deploymentScripts")
        self.assertEqual(script["condition"], "[variables('pullTokenGiven')]")
        self.assertEqual(script["kind"], "AzureCLI")
        self.assertEqual(script["properties"]["cleanupPreference"], "OnSuccess")
        content = re.fullmatch(r"\[variables\('(.+)'\)\]", script["properties"]["scriptContent"]).group(1)
        self.assertEqual(RELEASE_IMPORT["variables"][content], (ROOT / "infra" / "scripts" / "import-release.sh").read_text())
        names = {e["name"] for e in script["properties"]["environmentVariables"]}
        self.assertEqual(names, {"PULL_TOKEN", "PULL_TOKEN_NAME", "SOURCE_REGISTRY", "TARGET_REGISTRY", "TARGET_SUBSCRIPTION", "IMPORTS"})
        self.assertIn("registry-import-access-", " ".join(script["dependsOn"]))
        params = module("-release-import'")["properties"]["parameters"]
        self.assertEqual(params["imports"], {"value": "[join(variables('importLines'), '\n')]"})
        self.assertEqual(params["importScriptName"], {"value": "[format('{0}-import-release', parameters('baseName'))]"})
        app = single("Microsoft.App/containerApps")
        self.assertIn("format('{0}-release-import'", " ".join(app["dependsOn"]))
        self.assertEqual(TEMPLATE["variables"]["sourceRegistry"], bridgectl.SOURCE_REGISTRY)

    def test_imports_follow_the_images_the_template_deploys(self):
        lines = TEMPLATE["variables"]["importLines"]
        self.assertIn("parameters('containerImage')", lines)
        self.assertIn("parameters('importJobImage')", lines)
        self.assertIn("if(variables('runDatadogAgent')", lines)
        self.assertIn("parameters('datadogAgentImage')", lines)
        # Quovy signs the bridge and the job image; the agent is Datadog's.
        self.assertEqual(lines.count(" signed"), 2)
        self.assertEqual(lines.count(" unsigned"), 1)

    def test_imports_are_not_built_without_a_token(self):
        # importChecked is true without a token, and ARM evaluates every variable: a redeploy of a
        # pre-0.4.0 install has no importJobImage, and splitting it failed the whole deployment.
        self.assertTrue(TEMPLATE["variables"]["importLines"].startswith("[if(not(variables('importJobEnabled')), createArray(), "))

    def test_job_runs_hourly_in_the_bridge_environment(self):
        job = single_in(IMPORT_JOB, "Microsoft.App/jobs")
        self.assertNotIn("condition", job)
        self.assertEqual(TEMPLATE["variables"]["importJobEnabled"], "[or(variables('pullTokenGiven'), parameters('pullTokenStored'))]")
        config = job["properties"]["configuration"]
        self.assertEqual(config["triggerType"], "Schedule")
        self.assertEqual(config["replicaRetryLimit"], 0)
        self.assertEqual(config["scheduleTriggerConfig"]["parallelism"], 1)
        self.assertEqual(job["properties"]["environmentId"], "[parameters('environmentId')]")
        params = module("-import-job'")["properties"]["parameters"]
        self.assertEqual(params["environmentId"], {"value": "[resourceId('Microsoft.App/managedEnvironments', variables('environmentName'))]"})
        self.assertEqual(params["image"], {"value": "[variables('pinnedImportJobImage')]"})
        self.assertEqual(params["jobName"], {"value": "[variables('importJobName')]"})
        self.assertEqual(params["httpsProxy"], {"value": "[parameters('httpsProxy')]"})
        (registry,) = config["registries"]
        self.assertIn("parameters('identityName')", registry["identity"])
        self.assertEqual(config["secrets"], "[parameters('customCaSecrets')]")
        (container,) = job["properties"]["template"]["containers"]
        self.assertEqual(container["image"], "[parameters('image')]")
        env = {e["name"]: e for e in container["env"]}
        self.assertEqual(set(env), IMPORT_JOB_ENV | {"HTTPS_PROXY", "NO_PROXY", "CUSTOM_CA_FILE"})
        self.assertEqual(env["HTTPS_PROXY"]["value"], "[parameters('httpsProxy')]")
        self.assertTrue(all("value" in e and "secretRef" not in e for e in env.values()))
        self.assertEqual(env["AUTO_UPGRADE"]["value"], "[if(parameters('autoUpgrade'), 'true', 'false')]")
        self.assertEqual(env["CONTAINER_NAME"]["value"], bridgectl.CONTAINER_NAME)
        self.assertEqual(env["CONTAINER_APP_ID"]["value"], "[resourceId('Microsoft.App/containerApps', parameters('containerAppName'))]")
        self.assertEqual(env["PULL_TOKEN_SECRET"]["value"], "[parameters('pullTokenSecretName')]")
        self.assertEqual(env["MAX_FAILURES"]["value"], "3")
        self.assertEqual(env["TOKEN_WARN_DAYS"]["value"], "7")
        # The secrets, their grants and the script are in the release-import module; the app waits for the rest.
        depends = " ".join(module("-import-job'")["dependsOn"])
        for needed in ("format('{0}-release-import'", "Microsoft.App/containerApps", "registry-access-", "format('{0}-vault-endpoint'"):
            with self.subTest(needed=needed):
                self.assertIn(needed, depends)

    def test_job_trusts_the_bridges_custom_ca(self):
        # Behind a TLS-inspecting proxy the job's registry, Sigstore and Azure calls fail without it.
        params = module("-import-job'")["properties"]["parameters"]
        for name in ("customCaSecrets", "customCaVolumes", "customCaVolumeMounts", "customCaFile"):
            with self.subTest(name=name):
                self.assertEqual(params[name], {"value": f"[variables('{name}')]"})
        job = single_in(IMPORT_JOB, "Microsoft.App/jobs")
        self.assertEqual(job["properties"]["configuration"]["secrets"], "[parameters('customCaSecrets')]")
        self.assertEqual(job["properties"]["template"]["volumes"], "[parameters('customCaVolumes')]")
        (container,) = job["properties"]["template"]["containers"]
        self.assertEqual(container["volumeMounts"], "[parameters('customCaVolumeMounts')]")
        # Empty means none: the job's image reads the variable only when it is set, and 0.1.2 ignores it.
        env = {e["name"]: e["value"] for e in container["env"]}
        self.assertEqual(env["CUSTOM_CA_FILE"], "[parameters('customCaFile')]")

    def test_import_needs_a_registry_a_name_an_expiry_and_pinned_images(self):
        checks = TEMPLATE["variables"]["importChecked"]
        for message in (
            "containerRegistryResourceId is required",
            "pullTokenName is required",
            "pullTokenExpiry must be",
            "copies containerImage by digest, so it must be pinned",
            "importJobImage must be pinned",
            "importJobImage must be in the same registry",
        ):
            with self.subTest(message=message):
                self.assertIn(message, checks)

    def test_job_image_is_pinned_next_to_the_bridge_image(self):
        # Absent until Quovy CI first publishes the job image; package-release.sh refuses a release without it.
        if "importJobImage" not in PARAMETERS["parameters"]:
            self.skipTest("importJobImage is pinned once bridge-import-image.yml has published a digest")
        image = PARAMETERS["parameters"]["importJobImage"]["value"]
        self.assertRegex(image, r"^quovybridge\.azurecr\.io/quovy-bridge-import@sha256:[a-f0-9]{64}$")

    def test_release_pointer_defaults(self):
        self.assertEqual(TEMPLATE["parameters"]["releaseRepository"]["defaultValue"], bridgectl.IMAGE_REPOSITORY)
        self.assertEqual(TEMPLATE["parameters"]["releaseTag"]["defaultValue"], "stable")


if __name__ == "__main__":
    unittest.main()
