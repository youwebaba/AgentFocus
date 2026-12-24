"""Offline protocol checks for Computer Access requests and mixed batch results."""

import json
import unittest
from unittest.mock import Mock

from agentfocus import DEFINITIONS, RpcError, tool_response
from af_windows import Refused


TARGET_A = "a" * 32
TARGET_B = "b" * 32
TARGET_C = "c" * 32
TARGET_D = "d" * 32
FRAME = "f" * 32


def operation(name, target_id, **arguments):
    return {"name": name, "arguments": {"target_id": target_id, **arguments}}


class ComputerMcpTests(unittest.TestCase):
    def setUp(self):
        self.broker = Mock()

    def call(self, name, **arguments):
        return tool_response(self.broker, {"name": name, "arguments": arguments})

    def test_computer_access_has_no_programmatic_approval(self):
        for arguments in ({"always_allow": True}, {"approve": True}, {"scope": "visual_control"}):
            with self.subTest(arguments=arguments), self.assertRaises(RpcError) as invalid:
                self.call("computer_access", **arguments)
            self.assertEqual(invalid.exception.code, -32602)
        self.broker.dispatch.assert_not_called()
        self.broker.dispatch.return_value = {"access_id": TARGET_A}
        self.assertEqual(self.call("computer_access")["structuredContent"], {"access_id": TARGET_A})
        self.broker.dispatch.assert_called_once_with("computer_access", {})

    def test_explicit_ids_reach_broker_and_legacy_arguments_still_pass(self):
        self.broker.dispatch.return_value = {}
        for name, args in (
            ("attach", {"pid": 25, "hwnd": 178, "scope": "visual_control", "access_id": TARGET_A}),
            ("inspect", {"target_id": TARGET_B}),
            ("status", {"target_id": TARGET_B}),
            ("detach", {"target_id": TARGET_B}),
            ("status", {}),
            ("detach", {}),
            ("attach", {"pid": 25, "hwnd": 178, "scope": "control"}),
            ("inspect", {}),
        ):
            with self.subTest(name=name, args=args):
                self.call(name, **args)
                self.broker.dispatch.assert_called_with(name, args)

    def test_invalid_ids_are_refused_before_dispatch(self):
        for name, args in (
            ("attach", {"pid": 25, "hwnd": 178, "scope": "inspect", "access_id": True}),
            ("status", {"target_id": "a" * 31}),
            ("detach", {"target_id": TARGET_A + "\n"}),
            ("screenshot", {"target_id": TARGET_A[:-1] + "+"}),
            ("type", {"target_id": {"id": TARGET_A}, "frame": FRAME, "text": "value"}),
        ):
            with self.subTest(name=name, args=args), self.assertRaises(RpcError) as invalid:
                self.call(name, **args)
            self.assertEqual(invalid.exception.code, -32602)
        self.broker.dispatch.assert_not_called()

    def test_parallel_rejects_entire_batch_before_dispatch(self):
        first = operation("inspect", TARGET_A)
        second = operation("screenshot", TARGET_B)
        batches = (
            [], [first], [first, second] * 3, {"first": first, "second": second},
            [first, operation("click", TARGET_A, frame=FRAME, x=4, y=5)],
            [first, operation("type", TARGET_B, frame=FRAME, text="\ud800")],
            [first, operation("click", TARGET_B, frame=FRAME, x=True, y=5)],
            [first, operation("scroll", TARGET_B, frame=FRAME, x=4, y=5, delta=0)],
            [first, operation("drag", TARGET_B, frame=FRAME, x=4, y=5, end_x=6)],
            [first, operation("inspect", TARGET_B, hwnd=178)],
            [first, operation("screenshot", TARGET_B, backend="desktop")],
            [first, operation("parallel", TARGET_B, operations=[first, second])],
            [first, operation("attach", TARGET_B, pid=25, hwnd=178, scope="control")],
            [first, operation("discover", TARGET_B, pid=25)],
            [first, operation("status", TARGET_B)],
            [first, operation("detach", TARGET_B)],
            [first, operation("computer_access", TARGET_B)],
            [first, operation("unknown", TARGET_B)],
            [first, {**second, "approve": True}],
            [first, operation("screenshot", TARGET_B, access_id=TARGET_C)],
            [first, {"name": "inspect", "arguments": {}}],
            [first, {"name": {"value": "inspect"}, "arguments": second["arguments"]}],
            [first, {"name": "inspect", "arguments": []}],
        )
        for batch in batches:
            with self.subTest(batch=batch), self.assertRaises(RpcError) as invalid:
                self.call("parallel", operations=batch)
            self.assertEqual(invalid.exception.code, -32602)
        self.broker.dispatch.assert_not_called()

    def test_parallel_schema_advertises_the_exact_operation_arguments(self):
        rule = DEFINITIONS["parallel"]["properties"]["operations"]
        self.assertEqual((rule["minItems"], rule["maxItems"]), (2, 4))
        alternatives = {
            alternative["properties"]["name"]["enum"][0]: alternative
            for alternative in rule["items"]["oneOf"]
        }
        self.assertEqual(alternatives.keys(), {
            "inspect", "screenshot", "click", "type", "double_click", "drag", "scroll",
        })
        for name, alternative in alternatives.items():
            args = alternative["properties"]["arguments"]
            self.assertFalse(alternative["additionalProperties"])
            self.assertFalse(args["additionalProperties"])
            self.assertEqual(args["properties"], DEFINITIONS[name]["properties"])
            self.assertEqual(set(args["required"]), {"target_id", *DEFINITIONS[name]["required"]})

    def test_parallel_preserves_order_errors_and_image_mapping(self):
        operations = [
            operation("screenshot", TARGET_A),
            operation("click", TARGET_B, frame=FRAME, x=4, y=5),
            operation("screenshot", TARGET_C),
            operation("inspect", TARGET_D),
        ]
        self.broker.dispatch.return_value = {"results": [
            {"target_id": TARGET_A, "name": "screenshot", "result": {"frame": FRAME, "image": "YWJj"}},
            {"target_id": TARGET_B, "name": "click", "error": "Test outcome unknown", "unknown": True},
            {"target_id": TARGET_C, "name": "screenshot", "result": {"frame": TARGET_A, "image": "ZGVm"}},
            {"target_id": TARGET_D, "name": "inspect", "error": "Test refusal", "unknown": False},
        ]}
        response = self.call("parallel", operations=operations)
        self.broker.dispatch.assert_called_once_with("parallel", {"operations": operations})
        results = response["structuredContent"]["results"]
        self.assertEqual([entry["target_id"] for entry in results], [TARGET_A, TARGET_B, TARGET_C, TARGET_D])
        self.assertEqual(results[1], self.broker.dispatch.return_value["results"][1])
        self.assertEqual(results[3], self.broker.dispatch.return_value["results"][3])
        for index, data in ((0, "YWJj"), (2, "ZGVm")):
            value = results[index]["result"]
            self.assertNotIn("image", value)
            self.assertEqual(response["content"][value["image_content_index"]],
                             {"type": "image", "data": data, "mimeType": "image/png"})
        self.assertEqual(json.loads(response["content"][2]["text"]), response["structuredContent"])
        self.assertIn("image", self.broker.dispatch.return_value["results"][0]["result"])

    def test_standalone_result_retains_existing_mcp_shape(self):
        self.broker.dispatch.return_value = {"frame": FRAME, "image": "YWJj"}
        response = self.call("screenshot")
        self.assertEqual(response["content"][0], {"type": "image", "data": "YWJj", "mimeType": "image/png"})
        self.assertEqual(response["structuredContent"], {"frame": FRAME})
        self.broker.dispatch.side_effect = Refused("No active attachment")
        self.assertEqual(self.call("inspect"), {
            "isError": True, "content": [{"type": "text", "text": "No active attachment"}],
        })
