"""Structural checks on the standalone Microsoft Sentinel DCR Bicep template.

Compiles infra/sentinel/sentinel-dcr.bicep with the installed Bicep CLI and
asserts on the resulting ARM JSON without needing Azure access.
"""

import json
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = ROOT / "infra" / "sentinel" / "sentinel-dcr.bicep"
README_PATH = ROOT / "infra" / "sentinel" / "README.md"

EXPECTED_COLUMNS = [
    {"name": "TimeGenerated", "type": "datetime"},
    {"name": "EventId", "type": "string"},
    {"name": "WorkspaceId", "type": "string"},
    {"name": "BridgeId", "type": "string"},
    {"name": "ActorType", "type": "string"},
    {"name": "ActorId", "type": "string"},
    {"name": "ActorEmail", "type": "string"},
    {"name": "OnBehalfOfEmail", "type": "string"},
    {"name": "ClientIp", "type": "string"},
    {"name": "AgentRunId", "type": "string"},
    {"name": "Action", "type": "string"},
    {"name": "Status", "type": "string"},
    {"name": "IntegrationKind", "type": "string"},
    {"name": "StorageAccount", "type": "string"},
    {"name": "FileShare", "type": "string"},
    {"name": "FilePath", "type": "string"},
    {"name": "DestFilePath", "type": "string"},
    {"name": "Bytes", "type": "long"},
    {"name": "DurationMs", "type": "int"},
    {"name": "CorrelationId", "type": "string"},
    {"name": "Metadata", "type": "dynamic"},
]

EXPECTED_COLUMN_NAMES = {col["name"] for col in EXPECTED_COLUMNS}

KQL_KEYWORDS = frozenset(
    {
        "and",
        "asc",
        "by",
        "contains",
        "desc",
        "expand",
        "extend",
        "has",
        "in",
        "inner",
        "join",
        "kind",
        "leftouter",
        "let",
        "mv",
        "not",
        "on",
        "or",
        "order",
        "project",
        "sort",
        "summarize",
        "to",
        "typeof",
        "where",
    }
)

MONITORING_METRICS_PUBLISHER = "roleDefinitions/3913510d-42f4-4e42-8a64-420c390055eb"

EXPECTED_OUTPUTS = {
    "workspaceResourceId",
    "sentinelLogsEndpoint",
    "sentinelDcrImmutableId",
    "sentinelDcrResourceId",
    "sentinelStreamName",
}


class SentinelTemplateTest(unittest.TestCase):
    template: dict
    template_text: str
    bicep_stderr: str

    @classmethod
    def setUpClass(cls) -> None:
        result = subprocess.run(
            ["az", "bicep", "build", "--file", str(TEMPLATE_PATH), "--stdout"],
            capture_output=True,
            text=True,
            check=True,
        )
        cls.bicep_stderr = result.stderr
        cls.template = json.loads(result.stdout)
        cls.template_text = json.dumps(cls.template)

    def _single(self, resource_type: str) -> dict:
        matches = [r for r in self.template["resources"] if r.get("type") == resource_type]
        self.assertEqual(len(matches), 1, f"expected one {resource_type}, found {len(matches)}")
        return matches[0]

    def test_compiles_without_bicep_diagnostics(self) -> None:
        self.assertNotIn("Warning BCP", self.bicep_stderr)
        self.assertNotIn("Error BCP", self.bicep_stderr)
        self.assertNotEqual(self.template.get("languageVersion"), "2.0")

    def test_zero_list_keys_or_shared_keys(self) -> None:
        self.assertNotIn("listkeys", self.template_text.lower())

    def test_exact_21_column_schema_and_order(self) -> None:
        columns = self.template["variables"]["auditColumns"]
        self.assertEqual(len(columns), 21)
        self.assertEqual(columns, EXPECTED_COLUMNS)

        table = self._single("Microsoft.OperationalInsights/workspaces/tables")
        self.assertEqual(table["apiVersion"], "2022-10-01")
        self.assertEqual(table["properties"]["plan"], "Analytics")
        self.assertEqual(table["properties"]["schema"]["columns"], "[variables('auditColumns')]")
        self.assertEqual(table["properties"]["schema"]["name"], "[variables('tableName')]")

    def test_stream_name_default_and_validation(self) -> None:
        stream_param = self.template["parameters"]["streamName"]
        self.assertEqual(stream_param["type"], "string")
        self.assertEqual(stream_param["defaultValue"], "Custom-QuovyBridgeAudit_CL")

        check_expr = self.template["variables"]["streamNameIsValid"]
        self.assertIn("startsWith(parameters('streamName'), 'Custom-')", check_expr)
        self.assertIn("endsWith(parameters('streamName'), '_CL')", check_expr)
        self.assertIn("fail(", self.template["variables"]["validStreamName"])
        self.assertEqual(
            self.template["variables"]["tableName"],
            "[substring(variables('validStreamName'), 7)]",
        )

    def test_direct_dcr_configuration_and_stream_parity(self) -> None:
        dcr = self._single("Microsoft.Insights/dataCollectionRules")
        self.assertEqual(dcr["apiVersion"], "2023-03-11")
        # Direct when using the DCR's managed endpoint; omitted when bound to an AMPLS DCE.
        self.assertEqual(
            dcr["kind"],
            "[if(empty(variables('validDataCollectionEndpointId')), 'Direct', null())]",
        )

        props = dcr["properties"]
        stream_decls = props["streamDeclarations"]
        self.assertEqual(len(stream_decls), 1)
        (stream_key, stream_spec) = next(iter(stream_decls.items()))
        self.assertIn("variables('validStreamName')", stream_key)
        self.assertEqual(stream_spec["columns"], "[variables('auditColumns')]")

        table = self._single("Microsoft.OperationalInsights/workspaces/tables")
        self.assertEqual(stream_spec["columns"], table["properties"]["schema"]["columns"])

        (flow,) = props["dataFlows"]
        self.assertEqual(flow["streams"], ["[variables('validStreamName')]"])
        self.assertEqual(flow["outputStream"], "[variables('validStreamName')]")
        self.assertEqual(
            flow["transformKql"],
            "source | extend TimeGenerated = todatetime(TimeGenerated)",
        )
        self.assertEqual(flow["destinations"], ["sentinel-workspace"])

        (dest,) = props["destinations"]["logAnalytics"]
        self.assertEqual(dest["name"], "sentinel-workspace")
        self.assertIn("Microsoft.OperationalInsights/workspaces", dest["workspaceResourceId"])

        self.assertTrue(
            any("Microsoft.OperationalInsights/workspaces/tables" in dep for dep in dcr["dependsOn"]),
            "DCR must depend on the custom table so outputStream validation succeeds",
        )

    def test_optional_ampls_data_collection_endpoint(self) -> None:
        dce_param = self.template["parameters"]["dataCollectionEndpointId"]
        self.assertEqual(dce_param["type"], "string")
        self.assertEqual(dce_param["defaultValue"], "")

        # Guard segment indexing behind lazy if() so empty/short IDs never throw out-of-bounds in ARM.
        dce_valid = self.template["variables"]["dceIdIsValid"]
        self.assertTrue(
            dce_valid.startswith(
                "[if(empty(parameters('dataCollectionEndpointId')), true(), if(not(equals(length(variables('dceSegments')), 9)), false(),"
            ),
            f"dceIdIsValid must guard segment indexing with lazy if(): {dce_valid}",
        )
        self.assertIn("fail(", self.template["variables"]["validDataCollectionEndpointId"])

        dcr = self._single("Microsoft.Insights/dataCollectionRules")
        self.assertEqual(
            dcr["properties"]["dataCollectionEndpointId"],
            "[if(empty(variables('validDataCollectionEndpointId')), null(), variables('validDataCollectionEndpointId'))]",
        )

        endpoint_out = self.template["outputs"]["sentinelLogsEndpoint"]["value"]
        self.assertIn("empty(variables('validDataCollectionEndpointId'))", endpoint_out)
        self.assertIn(".endpoints.logsIngestion", endpoint_out)
        self.assertIn("reference(variables('validDataCollectionEndpointId'), '2023-03-11').logsIngestion.endpoint", endpoint_out)

    def test_optional_monitoring_metrics_publisher_role_assignment(self) -> None:
        principal_param = self.template["parameters"]["bridgeIdentityPrincipalId"]
        self.assertEqual(principal_param["type"], "string")
        self.assertEqual(principal_param["defaultValue"], "")

        role_var = self.template["variables"]["monitoringMetricsPublisherRoleDefinitionId"]
        self.assertTrue(role_var.endswith(MONITORING_METRICS_PUBLISHER))

        assignment = self._single("Microsoft.Authorization/roleAssignments")
        self.assertEqual(assignment["apiVersion"], "2022-04-01")
        self.assertEqual(
            assignment["condition"],
            "[not(empty(parameters('bridgeIdentityPrincipalId')))]",
        )
        self.assertIn("Microsoft.Insights/dataCollectionRules", assignment["scope"])
        self.assertEqual(assignment["properties"]["principalId"], "[parameters('bridgeIdentityPrincipalId')]")
        self.assertEqual(assignment["properties"]["principalType"], "ServicePrincipal")
        self.assertIn(
            "variables('monitoringMetricsPublisherRoleDefinitionId')",
            assignment["properties"]["roleDefinitionId"],
        )

    def test_optional_table_retention(self) -> None:
        self.assertEqual(self.template["parameters"]["retentionInDays"]["defaultValue"], 0)
        self.assertEqual(self.template["parameters"]["totalRetentionInDays"]["defaultValue"], 0)
        self.assertIn("fail(", self.template["variables"]["validRetentionInDays"])
        self.assertIn("fail(", self.template["variables"]["validTotalRetentionInDays"])

        table = self._single("Microsoft.OperationalInsights/workspaces/tables")
        self.assertEqual(
            table["properties"]["retentionInDays"],
            "[if(greater(variables('validRetentionInDays'), 0), variables('validRetentionInDays'), null())]",
        )
        self.assertEqual(
            table["properties"]["totalRetentionInDays"],
            "[if(greater(variables('validTotalRetentionInDays'), 0), variables('validTotalRetentionInDays'), null())]",
        )

    def test_outputs_present(self) -> None:
        outputs = self.template["outputs"]
        self.assertEqual(set(outputs.keys()), EXPECTED_OUTPUTS)
        self.assertIn(".immutableId", outputs["sentinelDcrImmutableId"]["value"])
        self.assertIn("Microsoft.Insights/dataCollectionRules", outputs["sentinelDcrResourceId"]["value"])
        self.assertIn("Microsoft.OperationalInsights/workspaces", outputs["workspaceResourceId"]["value"])
        self.assertEqual(outputs["sentinelStreamName"]["value"], "[variables('validStreamName')]")


class SentinelReadmeKqlTest(unittest.TestCase):
    readme: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.readme = README_PATH.read_text(encoding="utf-8")

    def _section(self, heading_prefix: str, level: int = 3) -> str:
        hashes = "#" * level
        pattern = rf"^{hashes} {re.escape(heading_prefix)}[^\n]*\n(.*?)(?=^#{{1,{level}}} |\Z)"
        match = re.search(pattern, self.readme, flags=re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(match, f"expected section {hashes} {heading_prefix}")
        assert match is not None
        return match.group(1)

    def _kql_blocks(self, heading_prefix: str) -> list[str]:
        section = self._section(heading_prefix, level=3)
        blocks = re.findall(r"^```kql\n(.*?)^```", section, flags=re.MULTILINE | re.DOTALL)
        self.assertTrue(blocks, f"expected at least one ```kql block under ### {heading_prefix}")
        return blocks

    def _kql_block(self, heading_prefix: str) -> str:
        blocks = self._kql_blocks(heading_prefix)
        self.assertEqual(len(blocks), 1, f"expected exactly one ```kql block under ### {heading_prefix}")
        return blocks[0]

    @staticmethod
    def _kql_column_refs(kql: str, extra_allowed: set[str] | frozenset[str] = frozenset()) -> set[str]:
        cleaned = re.sub(r"//[^\n]*", "", kql)
        cleaned = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', "", cleaned)
        assigned = set(re.findall(r"(?<![=!<>~])\b([A-Za-z_][A-Za-z0-9_]*)\s*=(?![=~])", cleaned))
        functions = set(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(", cleaned))
        identifiers = set(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\b", cleaned))
        return identifiers - KQL_KEYWORDS - functions - assigned - set(extra_allowed)

    def _projected_columns(self, kql_statement: str) -> set[str]:
        cleaned = re.sub(r"//[^\n]*", "", kql_statement)
        matches = list(re.finditer(r"\|\s*project\b([^|]*)", cleaned))
        self.assertTrue(matches, "expected a | project clause")
        clause = matches[-1].group(1)
        columns: set[str] = set()
        for item in clause.split(","):
            entry = item.strip()
            if not entry:
                continue
            match = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", entry)
            self.assertIsNotNone(match, f"unexpected | project item: {entry!r}")
            assert match is not None
            columns.add(match.group(1))
        return columns

    def test_section_4_schema_table_matches_expected_columns(self) -> None:
        section = self._section("4.", level=2)
        rows = [
            [cell.strip() for cell in line.strip().strip("|").split("|")]
            for line in section.splitlines()
            if line.strip().startswith("|")
        ]
        self.assertGreaterEqual(len(rows), 3, "expected a markdown table in Section 4")
        self.assertEqual(rows[0], ["#", "Column", "Type"])

        parsed_columns: list[dict[str, str]] = []
        for expected_idx, row in enumerate(rows[2:], start=1):
            self.assertEqual(len(row), 3, f"expected 3 cells in Section 4 row {expected_idx}: {row}")
            self.assertEqual(row[0], str(expected_idx))
            col_match = re.fullmatch(r"`([^`]+)`", row[1])
            type_match = re.fullmatch(r"`([^`]+)`", row[2])
            self.assertIsNotNone(col_match, f"expected backticked column name: {row[1]!r}")
            self.assertIsNotNone(type_match, f"expected backticked column type: {row[2]!r}")
            assert col_match is not None and type_match is not None
            parsed_columns.append({"name": col_match.group(1), "type": type_match.group(1)})

        self.assertEqual(parsed_columns, EXPECTED_COLUMNS)

    def test_query_a_uses_only_expected_audit_columns(self) -> None:
        blocks = self._kql_blocks("A.")
        self.assertEqual(len(blocks), 2, "expected two ```kql blocks under ### A.")
        for idx, block in enumerate(blocks, start=1):
            with self.subTest(block=idx):
                self.assertIn("QuovyBridgeAudit_CL", block)
                refs = self._kql_column_refs(block, extra_allowed={"QuovyBridgeAudit_CL"})
                self.assertTrue(refs, "expected at least one QuovyBridgeAudit_CL column reference")
                unknown = refs - EXPECTED_COLUMN_NAMES
                self.assertEqual(unknown, set(), f"unknown QuovyBridgeAudit_CL columns: {sorted(unknown)}")

    def test_query_b_uses_only_expected_audit_columns(self) -> None:
        query_b = self._kql_block("B.")
        statements = [stmt.strip() for stmt in query_b.split(";") if stmt.strip()]
        self.assertGreaterEqual(len(statements), 3, "expected let bindings and a join pipeline in Query B")

        let_bindings: dict[str, str] = {}
        pipeline_statements: list[str] = []
        for stmt in statements:
            match = re.match(r"let\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)", stmt, flags=re.DOTALL)
            if match:
                let_bindings[match.group(1)] = match.group(2).strip()
            else:
                pipeline_statements.append(stmt)

        self.assertEqual(len(pipeline_statements), 1, "expected one final join pipeline in Query B")
        self.assertIn("bridgeEvents", let_bindings)
        self.assertIn("storageEvents", let_bindings)

        bridge_body = let_bindings["bridgeEvents"]
        storage_body = let_bindings["storageEvents"]
        self.assertTrue(bridge_body.startswith("QuovyBridgeAudit_CL"))
        self.assertTrue(storage_body.startswith("StorageFileLogs"))

        let_names = set(let_bindings)
        bridge_refs = self._kql_column_refs(bridge_body, extra_allowed={"QuovyBridgeAudit_CL"} | let_names)
        self.assertTrue(bridge_refs, "expected QuovyBridgeAudit_CL column references in bridgeEvents")
        unknown_bridge = bridge_refs - EXPECTED_COLUMN_NAMES
        self.assertEqual(
            unknown_bridge,
            set(),
            f"unknown QuovyBridgeAudit_CL columns in bridgeEvents: {sorted(unknown_bridge)}",
        )

        bridge_cols = self._projected_columns(bridge_body)
        storage_cols = self._projected_columns(storage_body)
        final_refs = self._kql_column_refs(pipeline_statements[0], extra_allowed=let_names)
        self.assertTrue(final_refs, "expected column references in Query B final join pipeline")
        unknown_final = final_refs - (bridge_cols | storage_cols)
        self.assertEqual(
            unknown_final,
            set(),
            f"unknown columns in Query B final join pipeline: {sorted(unknown_final)}",
        )

    def test_query_c_uses_valid_nta_columns_and_inbound_pe_flows(self) -> None:
        query_c = self._kql_block("C.")
        self.assertNotIn("NSGRules", query_c)
        for col in (
            "NsgRule",
            "AclRule",
            "FlowDirection",
            "AllowedInFlows",
            "AllowedOutFlows",
            "DeniedInFlows",
            "DeniedOutFlows",
        ):
            self.assertIn(col, query_c)

    def test_query_d_guards_dynamic_azure_diagnostics_columns(self) -> None:
        query_d = self._kql_block("D.")
        self.assertNotIn("coalesce(tostring(identity_claim_oid_g)", query_d)
        for col in (
            "id_s",
            "httpStatusCode_d",
            "identity_claim_http_schemas_microsoft_com_identity_claims_objectidentifier_g",
            "identity_claim_http_schemas_xmlsoap_org_ws_2005_05_identity_claims_upn_s",
        ):
            self.assertIn(f'column_ifexists("{col}"', query_d)
        self.assertIn("case(", query_d)
        self.assertIn("isnotempty(", query_d)


if __name__ == "__main__":
    unittest.main()
