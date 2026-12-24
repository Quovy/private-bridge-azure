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

    def _kql_block(self, heading_prefix: str) -> str:
        pattern = rf"^### {re.escape(heading_prefix)} .*?^```kql\n(.*?)^```"
        match = re.search(pattern, self.readme, flags=re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(match, f"expected a ```kql block under ### {heading_prefix}")
        assert match is not None
        return match.group(1)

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
