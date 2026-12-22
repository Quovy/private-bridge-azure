#!/usr/bin/env python3
"""Checks that the lists in README.md and SECURITY.md match what the code writes.

Each test reads the code side mechanically (infra/main.json with its module templates,
infra/createUiDefinition.json, bridgectl_lib) and the doc side from one anchor:

- README.md: the section under the heading "## What gets created".
- SECURITY.md: the table under "## Every write this package makes to your tenant", and in
  that section the paragraph starting "Every resource is tagged" and the `set-key` row.
- docs/design/contract.md: the table under "## Parameters" and, in that section, the
  paragraph starting "Outputs:".

Moving or renaming an anchor fails these tests; update the anchor here with it.
"""

import json
import re
import sys
import unittest
from pathlib import Path

from bridgectl_names import CONSTANTS, bridgectl
from template_test import (
    TEMPLATE,
    TEMPLATE_TEXT,
    all_templates,
    app_containers,
    arm_value,
    single,
    split_arguments,
)
from uidefinition_test import address_regex, load_form

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "docs" / "customer-guide"))
import build

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text()
SECURITY = (ROOT / "SECURITY.md").read_text()
CONTRACT = (ROOT / "docs" / "design" / "contract.md").read_text()

# Every created type is documented; nothing is excluded.
NOT_DOCUMENTED = set()
# Sentinel README/SECURITY documentation ships in the release PR; keep contract parity strict meanwhile.
DEFERRED_SECURITY_ROLES = {"3913510d-42f4-4e42-8a64-420c390055eb"}
DEFERRED_README_COMMANDS = {"sentinel"}
DEFERRED_README_ENV_VARS = {"BRIDGE_SENTINEL_ENDPOINT", "BRIDGE_SENTINEL_DCR_ID", "BRIDGE_SENTINEL_STREAM"}

# How the Operation or Target cell of an ARM-template row in SECURITY.md's writes table names each type.
SECURITY_PHRASES = {
    "Microsoft.App/containerApps": "one container app",
    "Microsoft.App/jobs": "Container Apps job",
    "Microsoft.App/managedEnvironments": "a Container Apps environment",
    "Microsoft.Authorization/roleAssignments": "Assign `",
    "Microsoft.Insights/diagnosticSettings": "diagnostic setting `quovy-bridge-logs`",
    "Microsoft.KeyVault/vaults": "a Key Vault",
    "Microsoft.KeyVault/vaults/secrets": "Write one secret",
    "Microsoft.ManagedIdentity/userAssignedIdentities": "managed identity",
    "Microsoft.Network/natGateways": "NAT gateway",
    "Microsoft.Network/privateDnsZones": "private DNS zone",
    "Microsoft.Network/privateDnsZones/virtualNetworkLinks": "link `<baseName>-link`",
    "Microsoft.Network/privateEndpoints": "private endpoint `<baseName>-vault-pe`",
    "Microsoft.Network/privateEndpoints/privateDnsZoneGroups": "zone group `default`",
    "Microsoft.Network/publicIPAddresses": "a public IP",
    "Microsoft.Network/virtualNetworks": "a new virtual network",
    "Microsoft.Network/virtualNetworks/subnets": "Create the bridge subnet",
    "Microsoft.OperationalInsights/workspaces": "Log Analytics workspace",
    "Microsoft.Resources/deployments": "deployment-history entry",
    "Microsoft.Resources/deploymentScripts": "deployment script `<baseName>-import-release`",
}

NUMBER_WORDS = {3: "three", 4: "four", 5: "five", 6: "six", 7: "seven"}
ROLE_ID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def section(text, heading):
    """The text under a markdown heading, up to the next heading of the same level or higher."""
    level = heading.split(" ", 1)[0]
    start = text.index(f"\n{heading}\n") + len(heading) + 2
    end = re.search(rf"^#{{1,{len(level)}}} ", text[start:], re.MULTILINE)
    return text[start:start + end.start()] if end else text[start:]


def table(text, first_header):
    """Body rows, as cell lists, of the one markdown table in text whose header starts with first_header."""
    tables, rows = [], []
    for line in text.splitlines() + [""]:
        if line.startswith("|"):
            rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
        elif rows:
            tables.append(rows)
            rows = []
    (found,) = [t for t in tables if t[0][0] == first_header]
    return found[2:]


WHAT_GETS_CREATED = section(README, "## What gets created")
WRITES = section(SECURITY, "## Every write this package makes to your tenant")
WRITE_ROWS = table(WRITES, "When")
TEMPLATE_WRITES = "\n".join(f"{row[1]} | {row[2]}" for row in WRITE_ROWS if row[-1] == "ARM template").lower()
TAG_KEYS = list(bridgectl.app_tags(2, True, False, False))


def readme_resource_types():
    """Backticked types in the resource table's "Azure type" column and the "Role assignments" line.

    `.../child` extends the last full type in the same cell. Other cells name types too (a
    subnet's delegation), so only these two places count.
    """
    cells = [row[1] for row in table(WHAT_GETS_CREATED, "Resource")]
    cells += [line for line in WHAT_GETS_CREATED.splitlines() if line.startswith("Role assignments")]
    found = set()
    for cell in cells:
        parent = None
        for name in re.findall(r"`((?:Microsoft\.\w+|\.\.\.)/[\w/]+)`", cell):
            if name.startswith(".../"):
                name = f"{parent}/{name[4:]}"
            else:
                parent = name
            found.add(name)
    return found


TEMPLATE_TYPES = {resource["type"] for _, template in all_templates() for resource in template["resources"]}
README_TYPES = readme_resource_types()
# "`Name` (role id `<id>`)" or "`Name` (`<id>`)" in the writes table.
SECURITY_ROLE_PAIRS = set(re.findall(rf"`([^`]+)` \((?:role id )?`({ROLE_ID})`\)", WRITES))


def resolve(expression, template, parent):
    """A literal, variables('x') or parameters('x') (through the module's caller) as its string value."""
    if expression.startswith("[") and expression.endswith("]"):
        expression = expression[1:-1]
    if expression.startswith("'") and expression.endswith("'"):
        return expression[1:-1]
    kind, name = re.fullmatch(r"(variables|parameters)\('(\w+)'\)", expression).groups()
    if kind == "variables":
        value = template["variables"][name]
        return value if not value.startswith("[") else resolve(value, template, parent)
    caller_template, caller_parent, deployment = parent
    return resolve(deployment["properties"]["parameters"][name]["value"], caller_template, caller_parent)


def vault_secret_resource_names(template=TEMPLATE, parent=None):
    """The secret part of each Microsoft.KeyVault/vaults/secrets name, in every module."""
    names = set()
    for resource in template["resources"]:
        if resource["type"] == "Microsoft.KeyVault/vaults/secrets":
            match = re.fullmatch(r"\[format\('\{0\}/\{1\}', (.*)\)\]", resource["name"])
            assert match, resource["name"]
            names.add(resolve(split_arguments(match.group(1))[1], template, parent))
        elif resource["type"] == "Microsoft.Resources/deployments":
            names |= vault_secret_resource_names(resource["properties"]["template"], (template, parent, resource))
    return names


def secret_names():
    """Vault secrets the template writes or names (variables ending SecretName) and bridgectl's *_SECRET_NAME."""
    from_template = vault_secret_resource_names() | {
        value
        for _, template in all_templates()
        for name, value in template.get("variables", {}).items()
        if name.endswith("SecretName") and isinstance(value, str)
    }
    from_bridgectl = {
        value
        for name, value in vars(CONSTANTS).items()
        if name.endswith("_SECRET_NAME") and isinstance(value, str) and value.startswith("quovy-bridge-")
    }
    return from_template | from_bridgectl


def paragraph(text, prefix):
    """The one blank-line-separated paragraph of text that starts with prefix."""
    (found,) = [p for p in text.split("\n\n") if p.startswith(prefix)]
    return found


def backticked(text):
    return set(re.findall(r"`([^`]+)`", text))


class ResourceTypesTest(unittest.TestCase):
    def test_every_created_type_is_in_the_readme(self):
        missing = TEMPLATE_TYPES - NOT_DOCUMENTED - README_TYPES
        self.assertEqual(missing, set(), "add these types to README 'What gets created'")

    def test_the_readme_lists_no_type_the_template_does_not_create(self):
        self.assertEqual(README_TYPES - TEMPLATE_TYPES, set())

    def test_every_created_type_has_a_security_phrase(self):
        self.assertEqual(
            TEMPLATE_TYPES - NOT_DOCUMENTED,
            set(SECURITY_PHRASES),
            "map each new type to how SECURITY.md's writes table names it, and add that row",
        )

    def test_every_security_phrase_is_in_a_template_row(self):
        for resource_type, phrase in SECURITY_PHRASES.items():
            with self.subTest(resource_type):
                self.assertIn(phrase.lower(), TEMPLATE_WRITES)


class RolesAndSecretsTest(unittest.TestCase):
    def test_security_names_each_role_id_once(self):
        ids = [role_id for _, role_id in SECURITY_ROLE_PAIRS]
        self.assertEqual(len(ids), len(set(ids)), SECURITY_ROLE_PAIRS)

    def test_every_template_role_is_named_in_security(self):
        template_ids = set(re.findall(ROLE_ID, TEMPLATE_TEXT))
        self.assertTrue(template_ids)
        self.assertEqual(template_ids - DEFERRED_SECURITY_ROLES, {role_id for _, role_id in SECURITY_ROLE_PAIRS})

    def test_security_roles_are_the_readme_role_table(self):
        readme_roles = {row[0] for row in table(WHAT_GETS_CREATED, "Role")}
        self.assertEqual({name for name, _ in SECURITY_ROLE_PAIRS}, readme_roles)

    def test_every_quovy_bridge_secret_is_named_in_both_docs(self):
        names = secret_names()
        self.assertLessEqual({"quovy-bridge-key", "quovy-bridge-pull-token", "quovy-bridge-import-state"}, names)
        in_writes, in_readme = backticked(WRITES), backticked(WHAT_GETS_CREATED)
        for name in sorted(names):
            with self.subTest(name):
                self.assertIn(name, in_writes)
                self.assertIn(name, in_readme)


class TagsTest(unittest.TestCase):
    def test_app_tags_are_the_security_tag_paragraph(self):
        tagged = paragraph(WRITES, "Every resource is tagged")
        self.assertEqual(re.findall(r"`(\w+)=", tagged), TAG_KEYS)
        self.assertIn(f"all {NUMBER_WORDS[len(TAG_KEYS)]} together", tagged)

    def test_app_tags_are_the_template_app_tags(self):
        # The app's tags wrap the template's own tags in a customer-tag union (resourceTags);
        # the template's own set, under it, is still variables('tags') plus the createObject keys.
        expression = single("Microsoft.App/containerApps")["tags"]
        own = split_arguments(expression[len("[union("):-len(")]")])[1]
        match = re.fullmatch(r"union\(variables\('tags'\), (createObject\(.*\))\)", own)
        self.assertIsNotNone(match, expression)
        self.assertEqual([*TEMPLATE["variables"]["tags"], *arm_value(match.group(1))], TAG_KEYS)

    def test_every_tag_count_in_the_writes_table_is_app_tags(self):
        counts = re.findall(r"the (\w+) tags\b", WRITES)
        self.assertTrue(counts)
        self.assertEqual(set(counts), {NUMBER_WORDS[len(TAG_KEYS)]})

    def test_app_tags_are_every_listed_tag_set_in_the_writes_table(self):
        listed = re.findall(r"the (\w+) tags \(([^)]*)\)", WRITES)
        self.assertTrue(listed)
        for _, keys in listed:
            with self.subTest(keys):
                self.assertEqual(re.findall(r"`(\w+)", keys), TAG_KEYS)


class AllowlistSchemesTest(unittest.TestCase):
    def test_form_regex_schemes_are_the_template_description_schemes(self):
        """Reads schemes off the regex source, written as [xX] letter classes with an optional [sS]?."""
        pattern = address_regex(load_form()).pattern
        form_schemes = set()
        for letters, optional_s in re.findall(r"((?:\[[a-zA-Z]{2}\])+)(\[sS\]\?)?://", pattern):
            scheme = "".join(re.findall(r"\[([a-z])[A-Z]\]", letters))
            form_schemes.add(scheme)
            if optional_s:
                form_schemes.add(scheme + "s")
        description = TEMPLATE["parameters"]["allowedAddresses"]["metadata"]["description"]
        self.assertEqual(form_schemes, set(re.findall(r"\b([a-z]+)://", description)))
        self.assertIn("kv", form_schemes)


CONTRACT_PARAMETERS_SECTION = section(CONTRACT, "## Parameters")


def contract_default(parameter):
    """How the contract's Default cell writes a parameter's defaultValue."""
    if "defaultValue" not in parameter:
        return "required"
    value = parameter["defaultValue"]
    if value == "":
        return "`''`"
    if isinstance(value, str):
        return f"`{value[1:-1] if value.startswith('[') else value}`"
    return f"`{json.dumps(value)}`"


class ContractTest(unittest.TestCase):
    def test_parameter_table_is_the_template_parameters_in_order(self):
        rows = table(CONTRACT_PARAMETERS_SECTION, "Parameter")
        documented = [(row[0].strip("`"), row[1], row[2]) for row in rows]
        expected = [(name, p["type"].lower(), contract_default(p)) for name, p in TEMPLATE["parameters"].items()]
        self.assertEqual(documented, expected, "update the table in docs/design/contract.md")

    def test_outputs_line_is_the_template_outputs(self):
        outputs = paragraph(CONTRACT_PARAMETERS_SECTION, "Outputs:")
        self.assertEqual(re.findall(r"`(\w+)`", outputs), list(TEMPLATE["outputs"]))


# The two files a customer's platform team reads beside the customer guide.
CUSTOMER_DOCS = {"README.md": README, "CHECKLIST.md": (ROOT / "CHECKLIST.md").read_text()}
SUBCOMMANDS = bridgectl.build_parser()._subparsers._group_actions[0].choices
# Each bridgectl subcommand's option strings, from the parser bridgectl.py runs.
SUBCOMMAND_OPTIONS = {
    name: {option for action in sub._actions for option in action.option_strings}
    for name, sub in SUBCOMMANDS.items()
}
# The choices of a subcommand's first positional (`allow add`, `connect azure-files`), where it has them.
SUBCOMMAND_ACTIONS = {
    name: set(positional[0].choices)
    for name, sub in SUBCOMMANDS.items()
    if (positional := [action for action in sub._actions if not action.option_strings]) and positional[0].choices
}


# Every document that names bridgectl commands, the customer guide as its markdown twin.
ALL_DOCS = {
    **CUSTOMER_DOCS,
    "SECURITY.md": SECURITY,
    "RELEASING.md": (ROOT / "RELEASING.md").read_text(),
    "docs/design/contract.md": CONTRACT,
    "docs/design/one-wizard-install.md": (ROOT / "docs" / "design" / "one-wizard-install.md").read_text(),
    "docs/customer-guide/guide.html": build.markdown_twin(build.SOURCE.read_text()),
}


def heading_anchors(text):
    """GitHub's anchors for a markdown file: heading slugs (-1, -2 for repeats) and <a id> targets."""
    anchors, seen = set(re.findall(r'<a id="([^"]+)">', text)), {}
    prose = re.sub(r"^```.*?^```", "", text, flags=re.MULTILINE | re.DOTALL)
    for heading in re.findall(r"^#+ (.+)$", prose, re.MULTILINE):
        slug = re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        anchors.add(f"{slug}-{seen[slug]}" if slug in seen else slug)
        seen[slug] = seen.get(slug, 0) + 1
    return anchors


def code_spans(text):
    """Each code span, and each code-block line that runs bridgectl.py."""
    return re.findall(r"`([^`\n]+)`", text) + re.findall(r"^\s*(?:python3 |\./)bridgectl\.py .*$", text, re.MULTILINE)


def named_commands(text):
    """(subcommand, the word after it or None) for each `bridgectl[.py] <word>` in a code span or block line."""
    return [
        match.groups()
        for span in code_spans(text)
        for match in re.finditer(r"bridgectl(?:\.py)? ([a-z][\w-]*)(?: ([a-z][\w-]*))?", span)
    ]


def documented_commands(text):
    """(subcommand, options) for each code span or code-block line that runs bridgectl.py or starts with a subcommand."""
    found = []
    for span in code_spans(text):
        match = re.search(r"bridgectl(?:\.py)? ([a-z-]+)", span) or re.match(r"([a-z-]+)\b", span)
        if match and match.group(1) in SUBCOMMAND_OPTIONS:
            found.append((match.group(1), set(re.findall(r"(?<![\w<>-])--?[a-z][a-z-]*", span[match.end():]))))
    return found


def template_env_names(expression):
    """Every env var name an ARM env expression sets, following the variables it concatenates."""
    names = set(re.findall(r"createObject\('name', '([A-Z_]+)'", expression))
    for variable in re.findall(r"variables\('(\w+Env)'\)", expression):
        names |= template_env_names(json.dumps(TEMPLATE["variables"][variable]))
    return names


class CustomerDocsTest(unittest.TestCase):
    def test_every_relative_link_resolves_to_a_file_and_heading(self):
        anchors = {}
        for name, text in CUSTOMER_DOCS.items():
            for target in re.findall(r"\]\((?!https?:)([^)\s]+)\)", text):
                path, _, anchor = target.partition("#")
                linked = ROOT / (path or name)
                with self.subTest(doc=name, link=target):
                    self.assertTrue(linked.is_file(), f"{name} links to a missing file")
                    if anchor:
                        if linked not in anchors:
                            anchors[linked] = heading_anchors(linked.read_text())
                        self.assertIn(anchor, anchors[linked])

    def test_every_documented_option_is_one_bridgectl_defines(self):
        for name, text in ALL_DOCS.items():
            commands = documented_commands(text)
            self.assertGreater(len(commands), 20 if name in CUSTOMER_DOCS else 5, f"{name}: the command scan found too little to check")
            for command, flags in commands:
                with self.subTest(doc=name, command=command):
                    self.assertEqual(flags - SUBCOMMAND_OPTIONS[command], set(), f"{name}: bridgectl.py {command} has no such option")

    def test_every_command_any_doc_names_is_one_bridgectl_defines(self):
        for name, text in ALL_DOCS.items():
            for command, action in named_commands(text):
                with self.subTest(doc=name, command=command, action=action):
                    self.assertIn(command, SUBCOMMANDS, f"{name}: bridgectl.py has no command {command}")
                    if action and command in SUBCOMMAND_ACTIONS:
                        self.assertIn(action, SUBCOMMAND_ACTIONS[command], f"{name}: bridgectl.py {command} takes no {action}")

    def test_readme_names_every_command_bridgectl_defines(self):
        self.assertEqual(SUBCOMMANDS.keys() - {command for command, _ in named_commands(README)} - DEFERRED_README_COMMANDS, set())

    def test_every_contract_command_entry_is_a_bridgectl_command(self):
        heads = re.findall(r"^- \*\*`([a-z][\w-]*)", section(CONTRACT, "### Commands"), re.MULTILINE)
        self.assertGreater(len(heads), 10, "the contract's command list scan found too little")
        self.assertEqual(set(heads) - SUBCOMMANDS.keys(), set())

    def test_readme_names_every_env_var_the_template_sets_on_the_bridge(self):
        bridge, _ = app_containers(single("Microsoft.App/containerApps"))
        names = template_env_names(bridge["env"])
        self.assertLessEqual({"BRIDGE_AZURE_RESOURCE_ID", "BRIDGE_HEALTH_PORT", "NO_PROXY"}, names)
        self.assertEqual(names - backticked(paragraph(README, "The container app's environment:")) - DEFERRED_README_ENV_VARS, set())

    def test_checklist_address_forms_cover_every_scheme_the_template_allows(self):
        description = TEMPLATE["parameters"]["allowedAddresses"]["metadata"]["description"]
        (forms,) = re.findall(r"An address is\s(.*?)\(a login", CUSTOMER_DOCS["CHECKLIST.md"], re.DOTALL)
        self.assertEqual(set(re.findall(r"\b([a-z]+)://", forms)), set(re.findall(r"\b([a-z]+)://", description)))

if __name__ == "__main__":
    unittest.main()
