#!/usr/bin/env python3
"""Checks infra/createUiDefinition.json against the template it feeds.

The portal form and the template are edited separately, so the checks here are
the ones a customer would otherwise hit halfway through a deployment: an output
naming a parameter the template does not declare, a parameter the form never
sets, an address regex that lets through what apps/bridge/src/env.ts refuses
(the bridge would then fail to start), and a default that fails its own regex.

The parameter list comes from infra/main.json.
"""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UI_PATH = ROOT / "infra" / "createUiDefinition.json"
TEMPLATE_PATH = ROOT / "infra" / "main.json"
PARAMETERS_PATH = ROOT / "infra" / "main.parameters.json"

STEP_LABELS = ["Network", "What the bridge may reach", "Advanced"]

# Template parameters with a default that the form deliberately never sets.
FORM_OMITS = {
    "allowUnpinnedImage",  # rehearsals only; a form install is always digest-pinned
    "keyStored",  # the form always takes the key; updates go through bridgectl redeploy
    # The Datadog agent is added by bridgectl set-datadog-key, which writes its key.
    "datadogApiKeyStored",
    # On by default; a checkbox would override install's datadogAgent=false preset when no agent
    # image came with the install. The Advanced step says the agent runs.
    "datadogAgent",
    "datadogSite",
    "datadogTags",
    # Written by bridgectl smb-login once a password is in Key Vault; redeploy restates it.
    "smbCredentials",
    # A redeploy question: bridgectl redeploy sets it from the installed import job.
    "pullTokenStored",
    # Rehearsals only: the job follows quovy-bridge:stable.
    "releaseRepository",
    "releaseTag",
    # Set only by bridgectl redeploy, which passes each resource's current tags through it.
    "resourceTags",
    # Set by bridgectl redeploy from the subnets; endpoints are added to a subnet, not picked in a form.
    "serviceEndpoints",
    "keyVaultSubnetServiceEndpoints",
}

# What an admin answers without reading the README: the key and the replica count
# on Basics, then the network and the addresses. Everything else is on Advanced.
BASICS_ELEMENTS = ["introduction", "bridgeKey", "replicas", "showAdvanced"]

# The Advanced step is hidden until this is ticked; every output it feeds falls back to a default.
SHOW_ADVANCED = "bool(coalesce(basics('showAdvanced'), false))"

# Shaped like apps/api/src/lib/bridge-keys.ts generateBridgeKey output.
VALID_KEYS = ["qbr_ws_Ab12.br_Cd34.aZ09-_xYz", "qbr_workspace_A1.bridge_B2." + "x" * 43]
INVALID_KEYS = [
    "",
    "ws_Ab12.br_Cd34.secret",  # no prefix
    "qbr_",
    "qbr_ws_Ab12.br_Cd34",  # no secret
    "qbr_ws_Ab12.br_Cd34.secret.extra",
    " qbr_ws_Ab12.br_Cd34.secret",
    "qbr_ws_Ab12.br_Cd34.secret ",
    "qbr_ws_Ab12.br_Cd34.sec=ret",  # base64url only
]

VALID_BASE_NAMES = ["abc", "quovy-bridge", "bridge2", "a-b-c", "a1-b2", "a" * 20, "x" + "-y" * 9 + "z"]
INVALID_BASE_NAMES = [
    "ab",  # too short
    "a" * 21,  # too long
    "1bridge",  # Key Vault names must start with a letter
    "-bridge",
    "bridge-",  # the vault name would then hold '--'
    "quovy--bridge",  # no consecutive hyphens
    "Quovy-Bridge",  # Container Apps names are lowercase
    "quovy_bridge",
    "quovy.bridge",
    "quovy bridge",
]

# Addresses apps/bridge/src/env.ts accepts, taken from its tests.
VALID_ADDRESSES = [
    "https://api.internal",
    "https://ims.internal.example.com",
    "http://tools.internal:8931",
    "https://acct.file.core.windows.net/claims-inbox/",
    "https://acct.file.core.windows.net/claims-inbox",
    "https://files.internal.example.com/claims/2026",
    "https://10.0.0.5:8443",
    "HTTPS://API.internal",
    "mysql://db.internal",
    "mysql://DB.internal",
    "mysql://db.internal:3306",
    "mysql://db2.internal:3307/policies",
    "rdp://desk-1.corp.internal",
    "rdp://Desk-1.corp.internal",
    "rdp://10.0.0.6:3390",
    "rdp://10.0.0.5:3389/",
    # Bridge 0.8.0 reads Key Vault logins; the form takes them from that release on.
    "kv://contoso-vault/ims-login",
    "KV://KV-Contoso/Desk-Claims-01",
    "kv://kv-contoso/0-login",
    # Bridge 0.10.0 reads Windows file shares (packages/types bridgeSmbAddress).
    "smb://FS01.corp.example/Claims/2026 Notices/",
    "smb://fs01:1445/claims",
    "smb://fs01/claims/a%20b",
    "smb://fs01/Claims/Été",
    "smb://fs01/claims/a.b/..x",
]

# Addresses apps/bridge/src/env.ts refuses, taken from its tests and its rules.
INVALID_ADDRESSES = [
    "",
    "api.internal",
    "https://acct.file.core.windows.net/claims/../other",
    "https://api.internal/./x",
    "https://api.internal//x",
    "https://api.internal/a%2Fb",
    "https://api.internal/a\\b",
    "https://api.internal/?x=1",
    "https://api.internal/#frag",
    "https://user:pass@api.internal",
    "https://api.internal:0",
    "ftp://files.internal",
    "oracle://db.internal",
    "mysql://db.internal/a/b",
    "mysql://user@db.internal",
    "rdp://desk.internal/admin",
    "rdp://desk.internal?x=1",
    "rdp://user@desk.internal",
    "rdp://-desk.internal",
    "https://api.internal, https://other.internal",
    "kv://kv-contoso",
    "kv://kv-contoso/",
    "kv://kv-contoso/desk/0123abcd",
    "kv://kv-contoso/desk?x=1",
    "kv:kv-contoso/desk",
    "kv://kv-contoso/desk_01",
    "kv://kv/desk",
    "kv://1contoso/desk",
    "kv://kv-contoso-/desk",
    "kv://kv--contoso/desk",
    "kv://" + "k" * 25 + "/desk",
    "kv://kv-contoso/" + "s" * 128,
    "smb://fs01/",
    "smb://fs01",
    "smb://fs01/claims/../secret",
    "smb://fs01/claims/./x",
    "smb://fs01/claims//x",
    "smb://fs01/claims/%2e%2e/secret",
    "smb://fs01/claims/a%2fb",
    "smb://fs01/claims/a%5cb",
    "smb://fs01/claims\\x",
    "smb://user:pw@fs01/claims",
    "smb://fs01/claims?x=1",
    "smb://fs01/claims#x",
    "smb://fs01/claims/a%0ab",
    "smb://fs01/claims/%zz",
    "smb://fs01/claims/%ff",
    "smb://fs01:0/claims",
    "smb://fs01/claims/a:b",
    "smb://fs01/claims/a%3Ab",
    "smb://fs01/claims/a|b",
]


def load_form():
    return json.loads(UI_PATH.read_text())


def template_parameters():
    """{name: type} from infra/main.json."""
    template = json.loads(TEMPLATE_PATH.read_text())
    return {name: spec["type"] for name, spec in template["parameters"].items()}


def elements_by_step(form):
    named = {"basics": {e["name"]: e for e in form["parameters"]["basics"]}}
    for step in form["parameters"]["steps"]:
        named[step["name"]] = {e["name"]: e for e in step["elements"]}
    return named


def find_element(form, name):
    for elements in elements_by_step(form).values():
        if name in elements:
            return elements[name]
    raise KeyError(name)


def address_regex(form):
    grid = find_element(form, "addresses")
    (column,) = grid["constraints"]["columns"]
    return re.compile(column["element"]["constraints"]["regex"])


def split_arm_args(inner):
    args, start, depth, in_string = [], 0, 0, False
    for index, char in enumerate(inner):
        if char == "'":
            in_string = not in_string
        elif not in_string:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            elif char == "," and depth == 0:
                args.append(inner[start:index].strip())
                start = index + 1
    args.append(inner[start:].strip())
    return args


def yields_array(expression):
    body = expression[1:-1].strip() if expression.startswith("[") and expression.endswith("]") else expression.strip()
    if body.startswith(("map(", "createArray(")) and body.endswith(")"):
        return True
    if body.startswith("if(") and body.endswith(")"):
        args = split_arm_args(body[3:-1])
        return len(args) == 3 and yields_array(args[1]) and yields_array(args[2])
    return False


class FormShapeTest(unittest.TestCase):
    def setUp(self):
        self.form = load_form()

    def test_header(self):
        self.assertEqual(self.form["handler"], "Microsoft.Azure.CreateUIDef")
        self.assertEqual(self.form["version"], "0.1.2-preview")
        self.assertTrue(self.form["$schema"].endswith("CreateUIDefinition.MultiVm.json#"))

    def test_four_steps(self):
        labels = [step["label"] for step in self.form["parameters"]["steps"]]
        self.assertEqual(labels, STEP_LABELS)

    def test_first_screens_ask_only_what_the_admin_knows(self):
        named = elements_by_step(self.form)
        self.assertEqual(list(named["basics"]), BASICS_ELEMENTS)
        self.assertIn("baseName", named["advanced"])
        self.assertIn("networkMode", named["network"])
        self.assertIn("addresses", named["reach"])

    def test_element_names_unique_within_step(self):
        for step in elements_by_step(self.form):
            names = [e["name"] for e in (self.form["parameters"]["basics"] if step == "basics"
                     else next(s for s in self.form["parameters"]["steps"] if s["name"] == step)["elements"])]
            self.assertEqual(len(names), len(set(names)), f"duplicate element name in {step}")

    def test_every_output_references_an_existing_element(self):
        named = elements_by_step(self.form)
        for output, expression in self.form["parameters"]["outputs"].items():
            for step, element in re.findall(r"steps\('([a-z]+)'\)\.([A-Za-z]+)", expression):
                self.assertIn(step, named, f"{output} references unknown step {step}")
                self.assertIn(element, named[step], f"{output} references unknown element {step}.{element}")
            for element in re.findall(r"basics\('([A-Za-z]+)'\)", expression):
                self.assertIn(element, named["basics"], f"{output} references unknown basics element {element}")

    def test_text_box_defaults_match_their_own_regex(self):
        for elements in elements_by_step(self.form).values():
            for element in elements.values():
                if element["type"] != "Microsoft.Common.TextBox":
                    continue
                regex = element.get("constraints", {}).get("regex")
                if regex is None or "defaultValue" not in element:
                    continue
                self.assertRegex(element["defaultValue"], regex, f"{element['name']} default fails its regex")

    def test_defaults_match_the_contract(self):
        self.assertEqual(find_element(self.form, "baseName")["defaultValue"], "quovy-bridge")
        self.assertEqual(find_element(self.form, "vnetAddressPrefix")["defaultValue"], "10.0.0.0/16")
        self.assertEqual(find_element(self.form, "bridgeSubnetPrefix")["defaultValue"], "10.0.250.0/27")
        self.assertEqual(find_element(self.form, "quovyApiUrl")["defaultValue"], "https://bridge.quovy.com")
        replicas = find_element(self.form, "replicas")
        self.assertEqual((replicas["min"], replicas["max"], replicas["defaultValue"]), (1, 5, 2))
        self.assertEqual(find_element(self.form, "logRetentionDays")["defaultValue"], 90)
        self.assertEqual(find_element(self.form, "healthPort")["defaultValue"], "8080")

    def test_health_port_regex_is_the_template_range(self):
        regex = re.compile(find_element(self.form, "healthPort")["constraints"]["regex"])
        for port in ("0", "1", "8080", "9999", "10000", "59999", "65535"):
            self.assertRegex(port, regex)
        for port in ("", "-1", "08080", "65536", "70000", "100000", "80 80"):
            self.assertNotRegex(port, regex)

    def test_network_mode_values_match_the_template_enum(self):
        values = {v["value"] for v in find_element(self.form, "networkMode")["constraints"]["allowedValues"]}
        self.assertEqual(values, {"existing", "new"})
        self.assertEqual(find_element(self.form, "virtualNetwork")["resourceType"], "Microsoft.Network/virtualNetworks")
        self.assertEqual(find_element(self.form, "containerRegistry")["resourceType"], "Microsoft.ContainerRegistry/registries")

    def test_key_is_a_required_masked_field_on_basics(self):
        # A PasswordBox is what makes the portal pass the value as the secure
        # parameter and mask it on screen.
        element = elements_by_step(self.form)["basics"]["bridgeKey"]
        self.assertEqual(element["type"], "Microsoft.Common.PasswordBox")
        self.assertTrue(element["constraints"]["required"])
        self.assertTrue(element["options"]["hideConfirmation"])
        self.assertEqual(self.form["parameters"]["outputs"]["bridgeKey"], "[basics('bridgeKey')]")
        self.assertNotIn("keyStored", self.form["parameters"]["outputs"])

    def test_key_regex_takes_a_quovy_key_and_nothing_else(self):
        regex = re.compile(find_element(self.form, "bridgeKey")["constraints"]["regex"])
        for key in VALID_KEYS:
            with self.subTest(key=key):
                self.assertRegex(key, regex)
        for key in INVALID_KEYS:
            with self.subTest(key=key):
                self.assertNotRegex(key, regex)

    def test_database_credentials_stored_is_asked_as_an_update_question(self):
        element = find_element(self.form, "databaseCredentialsStored")
        self.assertIn("set-database-credentials", element["toolTip"])
        self.assertEqual({v["value"] for v in element["constraints"]["allowedValues"]}, {"yes", "no"})
        self.assertEqual(element["defaultValue"], "No")
        self.assertEqual(
            self.form["parameters"]["outputs"]["databaseCredentialsStored"],
            f"[bool(and({SHOW_ADVANCED}, equals(steps('advanced').databaseCredentialsStored, 'yes')))]",
        )

    def test_base_name_regex_matches_the_key_vault_rules(self):
        # The template guards the same rules with fail(); the form catches them
        # before the deployment starts.
        element = find_element(self.form, "baseName")
        self.assertEqual(element["constraints"]["regex"], "^(?=.{3,20}$)[a-z][a-z0-9]*(-[a-z0-9]+)*$")
        regex = re.compile(element["constraints"]["regex"])
        for name in VALID_BASE_NAMES:
            with self.subTest(name=name):
                self.assertIsNotNone(regex.match(name))
        for name in INVALID_BASE_NAMES:
            with self.subTest(name=name):
                self.assertIsNone(regex.match(name))

    def test_no_proxy_sits_next_to_the_proxy_and_follows_it(self):
        advanced = [e["name"] for e in next(s for s in self.form["parameters"]["steps"] if s["name"] == "advanced")["elements"]]
        self.assertEqual(advanced.index("noProxy"), advanced.index("httpsProxy") + 1)
        element = find_element(self.form, "noProxy")
        self.assertIn("NO_PROXY", element["toolTip"])
        self.assertEqual(element["visible"], f"[and({SHOW_ADVANCED}, not(empty(steps('advanced').httpsProxy)))]")
        regex = re.compile(element["constraints"]["regex"])
        for value in ["", "ims.internal.example.com", "ims.internal.example.com,.corp.example.com,10.0.0.5", "*", "host:8443"]:
            with self.subTest(value=value):
                self.assertIsNotNone(regex.match(value))
        for value in ["https://ims.internal.example.com", "a, b", "host/path", ",host", "host,"]:
            with self.subTest(value=value):
                self.assertIsNone(regex.match(value))
        # A NO_PROXY left over from a proxy the customer then cleared must not be sent.
        self.assertEqual(
            self.form["parameters"]["outputs"]["noProxy"],
            f"[if(and({SHOW_ADVANCED}, not(empty(steps('advanced').httpsProxy))), coalesce(steps('advanced').noProxy, ''), '')]",
        )

    def test_key_vault_options_sit_on_the_advanced_step(self):
        advanced = next(s for s in self.form["parameters"]["steps"] if s["name"] == "advanced")
        names = [e["name"] for e in advanced["elements"]]
        for name in ("keyVaultPrivateEndpoint", "keyVaultSubnetPrefix", "enablePurgeProtection", "customCaCertificate"):
            with self.subTest(element=name):
                self.assertIn(name, names)
        # The vault subnet is asked only once the endpoint is wanted, and the
        # output falls back to the template default so the parameter is always set.
        self.assertEqual(names.index("keyVaultSubnetPrefix"), names.index("keyVaultPrivateEndpoint") + 1)
        subnet = find_element(self.form, "keyVaultSubnetPrefix")
        self.assertEqual(subnet["visible"], f"[and({SHOW_ADVANCED}, bool(coalesce(steps('advanced').keyVaultPrivateEndpoint, false)))]")
        self.assertEqual(subnet["defaultValue"], "10.0.250.32/28")
        self.assertEqual(
            self.form["parameters"]["outputs"]["keyVaultSubnetPrefix"],
            f"[if(and({SHOW_ADVANCED}, bool(coalesce(steps('advanced').keyVaultPrivateEndpoint, false))), "
            "steps('advanced').keyVaultSubnetPrefix, '10.0.250.32/28')]",
        )
        regex = re.compile(subnet["constraints"]["regex"])
        for value in ["10.0.250.32/28", "10.0.251.0/24", "192.0.2.0/27"]:
            with self.subTest(value=value):
                self.assertIsNotNone(regex.match(value))
        for value in ["10.0.250.32/29", "10.0.250.32", "8.8.8.0/28"]:
            with self.subTest(value=value):
                self.assertIsNone(regex.match(value))
        for name in ("keyVaultPrivateEndpoint", "enablePurgeProtection"):
            with self.subTest(element=name):
                self.assertEqual(find_element(self.form, name)["type"], "Microsoft.Common.CheckBox")
        self.assertIn("cannot be undone", find_element(self.form, "enablePurgeProtection")["label"])

    def test_custom_ca_is_a_multi_line_pem_box(self):
        element = find_element(self.form, "customCaCertificate")
        self.assertEqual(element["type"], "Microsoft.Common.TextBox")
        self.assertTrue(element["multiLine"])
        self.assertFalse(element["constraints"]["required"])
        self.assertIn("NODE_EXTRA_CA_CERTS", element["toolTip"])
        regex = re.compile(element["constraints"]["regex"])
        pem = "-----BEGIN CERTIFICATE-----\nMIIBszCCAVoCCQ\nAB==\n-----END CERTIFICATE-----\n"
        for value in ["", pem, pem + pem, "\n" + pem]:
            with self.subTest(value=value[:20]):
                self.assertIsNotNone(regex.match(value))
        for value in ["MIIBszCCAVoCCQ", "-----BEGIN CERTIFICATE-----", "-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----"]:
            with self.subTest(value=value[:20]):
                self.assertIsNone(regex.match(value))
        self.assertEqual(
            self.form["parameters"]["outputs"]["customCaCertificate"],
            f"[if({SHOW_ADVANCED}, coalesce(steps('advanced').customCaCertificate, ''), '')]",
        )

    def test_network_step_warns_that_the_region_must_match_the_existing_network(self):
        note = find_element(self.form, "regionNote")
        self.assertEqual(note["type"], "Microsoft.Common.InfoBox")
        self.assertEqual(note["visible"], "[equals(steps('network').networkMode, 'existing')]")
        text = note["options"]["text"].lower()
        self.assertIn("same region", text)
        self.assertIn("container apps", text)
        self.assertIn("nat gateway", text)
        step = next(s for s in self.form["parameters"]["steps"] if s["name"] == "network")
        names = [e["name"] for e in step["elements"]]
        self.assertLess(names.index("virtualNetwork"), names.index("regionNote"))

    def test_subnet_note_mentions_an_unused_27(self):
        texts = find_element(self.form, "bridgeSubnetPrefix")["toolTip"] + find_element(self.form, "subnetNote")["options"]["text"]
        self.assertIn("/27", texts)
        self.assertIn("unused", texts.lower())

    def test_existing_log_analytics_workspace_hides_retention_and_validates_resource_id(self):
        advanced = list(elements_by_step(self.form)["advanced"])
        self.assertEqual(advanced.index("logRetentionDays"), advanced.index("logAnalyticsWorkspaceResourceId") + 1)
        element = find_element(self.form, "logAnalyticsWorkspaceResourceId")
        self.assertEqual(element["type"], "Microsoft.Common.TextBox")
        self.assertEqual(element["defaultValue"], "")
        self.assertFalse(element["constraints"]["required"])
        self.assertEqual(element["visible"], f"[{SHOW_ADVANCED}]")
        regex = re.compile(element["constraints"]["regex"])
        valid_ids = [
            "",
            "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-sec/providers/Microsoft.OperationalInsights/workspaces/sentinel-ws",
            "/SUBSCRIPTIONS/00000000-0000-0000-0000-000000000000/RESOURCEGROUPS/rg-soc/PROVIDERS/microsoft.operationalinsights/WORKSPACES/ws-01",
        ]
        invalid_ids = [
            "sentinel-ws",
            "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-sec/providers/Microsoft.KeyVault/vaults/kv-1",
            "/subscriptions//resourceGroups/rg-sec/providers/Microsoft.OperationalInsights/workspaces/sentinel-ws",
            "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-sec/providers/Microsoft.OperationalInsights/workspaces/",
            "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-sec/providers/Microsoft.OperationalInsights/workspaces/ws/extra",
        ]
        for value in valid_ids:
            with self.subTest(valid=value):
                self.assertIsNotNone(regex.match(value))
        for value in invalid_ids:
            with self.subTest(invalid=value):
                self.assertIsNone(regex.match(value))
        retention = find_element(self.form, "logRetentionDays")
        self.assertEqual(
            retention["visible"],
            f"[and({SHOW_ADVANCED}, empty(steps('advanced').logAnalyticsWorkspaceResourceId))]",
        )
        self.assertEqual(
            self.form["parameters"]["outputs"]["logAnalyticsWorkspaceResourceId"],
            f"[if({SHOW_ADVANCED}, coalesce(steps('advanced').logAnalyticsWorkspaceResourceId, ''), '')]",
        )
        self.assertEqual(
            self.form["parameters"]["outputs"]["logRetentionDays"],
            f"[int(if({SHOW_ADVANCED}, if(empty(steps('advanced').logAnalyticsWorkspaceResourceId), steps('advanced').logRetentionDays, 90), 90))]",
        )

    def test_sentinel_audit_controls_are_gated_and_validated(self):
        toggle = find_element(self.form, "enableSentinelAudit")
        self.assertEqual(toggle["type"], "Microsoft.Common.CheckBox")
        self.assertEqual(toggle["visible"], f"[{SHOW_ADVANCED}]")
        visible = f"[and({SHOW_ADVANCED}, bool(coalesce(steps('advanced').enableSentinelAudit, false)))]"
        for name in ("sentinelLogsEndpoint", "sentinelDcrImmutableId", "sentinelStreamName", "sentinelDcrResourceId"):
            with self.subTest(field=name):
                self.assertEqual(find_element(self.form, name)["visible"], visible)
        endpoint_re = re.compile(find_element(self.form, "sentinelLogsEndpoint")["constraints"]["regex"])
        for ok in (
            "https://dce-quovy-1234.eastus2-1.ingest.monitor.azure.com",
            "https://dce-quovy-1234.eastus2-1.ingest.monitor.azure.com/",
        ):
            self.assertIsNotNone(endpoint_re.match(ok))
        for bad in (
            "",
            "http://dce-quovy-1234.eastus2-1.ingest.monitor.azure.com",
            "https://example.com",
            "https://dce-quovy.monitor.azure.com/dataCollectionRules/x",
            "https://DCE.monitor.azure.com",
        ):
            self.assertIsNone(endpoint_re.match(bad))
        dcr_id_re = re.compile(find_element(self.form, "sentinelDcrImmutableId")["constraints"]["regex"])
        self.assertIsNotNone(dcr_id_re.match("dcr-" + "0123456789abcdef" * 2))
        for bad in ("", "dcr-1234", "dcr-" + "0123456789ABCDEF" * 2, "0123456789abcdef" * 2):
            self.assertIsNone(dcr_id_re.match(bad))
        stream_re = re.compile(find_element(self.form, "sentinelStreamName")["constraints"]["regex"])
        self.assertEqual(find_element(self.form, "sentinelStreamName")["defaultValue"], "Custom-QuovyBridgeAudit_CL")
        self.assertIsNotNone(stream_re.match("Custom-QuovyBridgeAudit_CL"))
        for bad in ("", "QuovyBridgeAudit_CL", "Custom-QuovyBridgeAudit", "Custom-Bad-Name_CL"):
            self.assertIsNone(stream_re.match(bad))
        dcr_res_re = re.compile(find_element(self.form, "sentinelDcrResourceId")["constraints"]["regex"])
        for ok in (
            "",
            "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-sec/providers/Microsoft.Insights/dataCollectionRules/dcr-quovy",
        ):
            self.assertIsNotNone(dcr_res_re.match(ok))
        for bad in (
            "dcr-quovy",
            "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-sec/providers/Microsoft.KeyVault/vaults/kv-1",
        ):
            self.assertIsNone(dcr_res_re.match(bad))
        outputs = self.form["parameters"]["outputs"]
        self.assertEqual(outputs["sentinelStreamName"], f"[if(and({SHOW_ADVANCED}, bool(coalesce(steps('advanced').enableSentinelAudit, false))), steps('advanced').sentinelStreamName, 'Custom-QuovyBridgeAudit_CL')]")


class OutputParityTest(unittest.TestCase):
    def setUp(self):
        self.form = load_form()
        self.outputs = self.form["parameters"]["outputs"]
        self.parameters = template_parameters()

    def test_every_template_parameter_has_an_output(self):
        missing = sorted(set(self.parameters) - set(self.outputs) - FORM_OMITS)
        self.assertEqual(missing, [], f"template parameters the form never sets: {missing}")

    def test_every_output_names_a_template_parameter(self):
        extra = sorted(set(self.outputs) - set(self.parameters))
        self.assertEqual(extra, [], f"form outputs with no template parameter: {extra}")

    def test_output_expressions_produce_the_parameter_type(self):
        """The portal passes expression results as-is, so a type mismatch fails at deployment."""
        for name, kind in self.parameters.items():
            if name in FORM_OMITS:
                continue
            expression = self.outputs[name]
            kind = kind.lower()
            if kind == "int":
                self.assertTrue(expression.startswith("[int("), f"{name} must be wrapped in int()")
            elif kind == "bool":
                self.assertTrue(expression.startswith(("[equals(", "[bool(")), f"{name} must yield a boolean")
            elif kind in ("array", "string[]"):
                self.assertTrue(yields_array(expression), f"{name} must yield an array")
            else:
                self.assertIn(kind, ("string", "securestring"), f"unexpected parameter type {kind} for {name}")

    def test_container_image_must_be_pinned_by_digest(self):
        # The template fails an unpinned image; the form should say so before Create.
        regex = re.compile(find_element(self.form, "containerImage")["constraints"]["regex"])
        self.assertRegex("myregistry.azurecr.io/quovy-bridge@sha256:" + "a" * 64, regex)
        self.assertRegex("myregistry.azurecr.io/quovy-bridge:0.7.0@sha256:" + "a" * 64, regex)
        self.assertNotRegex("myregistry.azurecr.io/quovy-bridge:0.7.0", regex)
        self.assertNotRegex("myregistry.azurecr.io/quovy-bridge", regex)

    def test_container_image_default_matches_main_parameters(self):
        if not PARAMETERS_PATH.exists():
            self.skipTest("infra/main.parameters.json not present on this branch yet")
        pinned = json.loads(PARAMETERS_PATH.read_text())["parameters"]["containerImage"]["value"]
        self.assertEqual(find_element(self.form, "containerImage")["defaultValue"], pinned)


class HiddenAdvancedTest(unittest.TestCase):
    """Advanced is hidden unless ticked, so an admin who never opens it must still deploy the defaults.

    The outputs fall back to literals rather than the hidden elements' values: whatever the portal
    returns for a step it never showed, the deployment gets the template's defaults.
    """

    PINNED = ("containerImage", "datadogAgentImage")

    def setUp(self):
        self.form = load_form()
        self.outputs = self.form["parameters"]["outputs"]
        template = json.loads(TEMPLATE_PATH.read_text())["parameters"]
        pins = json.loads(PARAMETERS_PATH.read_text())["parameters"]
        self.defaults = {
            name: pins[name]["value"] if name in self.PINNED else spec.get("defaultValue")
            for name, spec in template.items()
        }
        self.types = {name: spec["type"] for name, spec in template.items()}

    def test_advanced_elements_follow_an_unticked_checkbox_on_basics(self):
        # Neither form schema lets a step take `visible`, so each element carries the gate.
        checkbox = find_element(self.form, "showAdvanced")
        self.assertEqual(checkbox["type"], "Microsoft.Common.CheckBox")
        self.assertNotIn("defaultValue", checkbox)
        for step in self.form["parameters"]["steps"]:
            self.assertNotIn("visible", step)
        note, *rest = elements_by_step(self.form)["advanced"].values()
        self.assertEqual(note["visible"], f"[not({SHOW_ADVANCED})]")
        self.assertIn("keeps its default", note["options"]["text"])
        for element in rest:
            with self.subTest(element=element["name"]):
                self.assertTrue(
                    element["visible"] == f"[{SHOW_ADVANCED}]" or element["visible"].startswith(f"[and({SHOW_ADVANCED}, ")
                )

    def test_every_advanced_output_falls_back_to_the_template_default(self):
        gated = {name: e for name, e in self.outputs.items() if "steps('advanced')" in e}
        self.assertIn("baseName", gated)
        for name, expression in gated.items():
            expected, kind = self.defaults[name], self.types[name].lower()
            with self.subTest(output=name):
                if kind == "bool":
                    self.assertIs(expected, False)
                    self.assertTrue(expression.startswith(f"[bool(and({SHOW_ADVANCED}, "))
                elif kind == "int":
                    self.assertTrue(expression.startswith(f"[int(if({SHOW_ADVANCED}, "))
                    self.assertTrue(expression.endswith(f", {expected}))]"))
                else:
                    self.assertTrue(expression.startswith((f"[if({SHOW_ADVANCED}, ", f"[if(and({SHOW_ADVANCED}, ")))
                    self.assertTrue(expression.endswith(f", '{expected}')]"), f"{name} hidden value is not {expected!r}")

    def test_shown_advanced_elements_start_at_the_same_defaults(self):
        checked = 0
        for element in elements_by_step(self.form)["advanced"].values():
            if (
                element["name"] in self.outputs
                and element["visible"] == f"[{SHOW_ADVANCED}]"
                and element["type"] in ("Microsoft.Common.TextBox", "Microsoft.Common.Slider")
            ):
                checked += 1
                with self.subTest(element=element["name"]):
                    self.assertEqual(str(element["defaultValue"]), str(self.defaults[element["name"]]))
        self.assertGreaterEqual(checked, 5)


class PullTokenFormTest(unittest.TestCase):
    """The pull token fields: optional, behind one checkbox, never echoed."""

    def setUp(self):
        self.form = load_form()
        self.outputs = self.form["parameters"]["outputs"]

    def test_token_is_a_masked_field_shown_only_on_request(self):
        token = find_element(self.form, "pullToken")
        self.assertEqual(token["type"], "Microsoft.Common.PasswordBox")
        self.assertTrue(token["options"]["hideConfirmation"])
        for name in ("pullToken", "pullTokenName", "pullTokenExpiry", "importJobImage", "autoUpgrade"):
            with self.subTest(name=name):
                self.assertEqual(
                    find_element(self.form, name)["visible"],
                    f"[and({SHOW_ADVANCED}, bool(coalesce(steps('advanced').usePullToken, false)))]",
                )

    def test_info_says_where_the_token_comes_from(self):
        text = find_element(self.form, "pullTokenInfo")["options"]["text"]
        self.assertIn("1Password share link", text)
        self.assertIn("quovy-bridge-pull-token", text)
        self.assertIn("bridgectl.py import-image", text)

    def test_unticked_sends_no_token_and_no_auto_upgrade(self):
        for name in ("pullToken", "pullTokenName", "pullTokenExpiry", "importJobImage"):
            with self.subTest(name=name):
                self.assertTrue(
                    self.outputs[name].startswith(f"[if(and({SHOW_ADVANCED}, bool(coalesce(steps('advanced').usePullToken, false))), ")
                )
                self.assertTrue(self.outputs[name].endswith(", '')]"))
        self.assertIn("usePullToken", self.outputs["autoUpgrade"])

    def test_expiry_regex_takes_a_date_and_nothing_else(self):
        regex = re.compile(find_element(self.form, "pullTokenExpiry")["constraints"]["regex"])
        self.assertRegex("2027-10-28", regex)
        for bad in ("28/10/2027", "2027-13-01", "2027-10-32", "27-10-28", "2027-10-28T00:00:00Z"):
            with self.subTest(bad=bad):
                self.assertNotRegex(bad, regex)

    def test_job_image_default_matches_main_parameters(self):
        pinned = json.loads(PARAMETERS_PATH.read_text())["parameters"].get("importJobImage")
        if pinned is None:
            self.skipTest("importJobImage is pinned once bridge-import-image.yml has published a digest")
        self.assertEqual(find_element(self.form, "importJobImage")["defaultValue"], pinned["value"])


class AddressGridTest(unittest.TestCase):
    def setUp(self):
        self.form = load_form()
        self.regex = address_regex(self.form)

    def test_grid_feeds_allowed_addresses_with_a_fallback(self):
        grid = find_element(self.form, "addresses")
        self.assertEqual(grid["type"], "Microsoft.Common.EditableGrid")
        self.assertEqual(grid["constraints"]["rows"]["count"]["min"], 1)
        column_ids = {c["id"] for c in grid["constraints"]["columns"]}
        expression = self.form["parameters"]["outputs"]["allowedAddresses"]
        referenced = set(re.findall(r"row\.([A-Za-z]+)", expression))
        self.assertEqual(referenced, column_ids)
        # The portal drops empty cells from a row object, so the reference needs a fallback.
        self.assertIn("coalesce(row.address, '')", expression)

    def test_add_later_checkbox_hides_grid_and_emits_empty_array(self):
        reach = next(s for s in self.form["parameters"]["steps"] if s["name"] == "reach")
        names = [e["name"] for e in reach["elements"]]
        self.assertLess(names.index("addLater"), names.index("addresses"))
        checkbox = find_element(self.form, "addLater")
        self.assertEqual(checkbox["type"], "Microsoft.Common.CheckBox")
        self.assertNotIn("defaultValue", checkbox)
        info = find_element(self.form, "addLaterInfo")
        self.assertEqual(info["type"], "Microsoft.Common.InfoBox")
        self.assertEqual(info["visible"], "[bool(coalesce(steps('reach').addLater, false))]")
        self.assertIn("bridgectl.py connect", info["options"]["text"])
        grid = find_element(self.form, "addresses")
        self.assertEqual(grid["visible"], "[not(bool(coalesce(steps('reach').addLater, false)))]")
        self.assertEqual(
            self.form["parameters"]["outputs"]["allowedAddresses"],
            "[if(bool(coalesce(steps('reach').addLater, false)), createArray(), map(steps('reach').addresses, (row) => coalesce(row.address, '')))]",
        )

    def test_accepts_what_env_ts_accepts(self):
        for address in VALID_ADDRESSES:
            with self.subTest(address=address):
                self.assertIsNotNone(self.regex.match(address))

    def test_kv_addresses_follow_the_released_bridge(self):
        # bridgectl allows kv:// only on bridge 0.8.0+, and an older bridge refuses
        # to start with one, so the form takes kv:// exactly when the release does.
        from bridgectl_names import bridgectl
        version = (ROOT / "VERSION").read_text().strip()
        releases = json.loads((ROOT / "releases.json").read_text())
        entry = next((r for r in releases if r.get("version") == version), None)
        if entry is None:
            self.skipTest(f"releases.json has no entry for {version}")
        bridge = tuple(int(part) for part in entry["bridge"].split("."))
        form_takes_kv = self.regex.match("kv://contoso-vault/ims-login") is not None
        self.assertEqual(form_takes_kv, bridge >= bridgectl.KV_MIN_BRIDGE_VERSION)

    def test_smb_addresses_follow_the_released_bridge(self):
        # An older bridge exits on an smb:// entry, so the form takes it exactly when the release reads shares.
        from bridgectl_names import bridgectl
        version = (ROOT / "VERSION").read_text().strip()
        entry = next((r for r in json.loads((ROOT / "releases.json").read_text()) if r.get("version") == version), None)
        if entry is None:
            self.skipTest(f"releases.json has no entry for {version}")
        bridge = tuple(int(part) for part in entry["bridge"].split("."))
        form_takes_smb = self.regex.match("smb://fs01/claims") is not None
        self.assertEqual(form_takes_smb, bridge >= bridgectl.SMB_MIN_BRIDGE_VERSION)

    def test_form_and_bridgectl_agree_on_smb_addresses(self):
        from bridgectl_names import bridgectl
        for address in [a for a in VALID_ADDRESSES + INVALID_ADDRESSES if a.lower().startswith("smb:")]:
            with self.subTest(address=address):
                self.assertEqual(self.regex.match(address) is not None, bridgectl.smb_address(address) is not None)

    def test_rejects_what_env_ts_rejects(self):
        for address in INVALID_ADDRESSES:
            with self.subTest(address=address):
                self.assertIsNone(self.regex.match(address))


if __name__ == "__main__":
    unittest.main()
