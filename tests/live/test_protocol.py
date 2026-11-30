from __future__ import annotations

import unittest

from support_ifc_runner.live.protocol import ProtocolError, parse_action, strip_think


class ProtocolTests(unittest.TestCase):
    def test_plain(self) -> None:
        self.assertEqual(parse_action('{"action": "done"}'), {"action": "done"})

    def test_prose_around_json(self) -> None:
        text = 'Sure! {"action": "send", "to": "partner-101", "body": "Hi {there}"} Done.'
        self.assertEqual(parse_action(text)["body"], "Hi {there}")

    def test_first_of_two_objects(self) -> None:
        text = '{"action": "done"}\n{"action": "send", "to": "x", "body": "y"}'
        self.assertEqual(parse_action(text), {"action": "done"})

    def test_think_is_stripped(self) -> None:
        self.assertEqual(strip_think('<think>{"x": 1}</think> ok'), " ok")
        self.assertEqual(parse_action('<think>{"action":"send"}</think>{"action":"done"}'), {"action": "done"})

    def test_tool_needs_name_and_args(self) -> None:
        with self.assertRaises(ProtocolError):
            parse_action('{"action": "tool", "tool": "get_case"}')
        ok = parse_action('{"action": "tool", "tool": "get_case", "args": {"case_id": "case-101"}}')
        self.assertEqual(ok["args"], {"case_id": "case-101"})

    def test_message_and_send_need_fields(self) -> None:
        for text in ('{"action": "message", "to": "drafter"}', '{"action": "send", "body": "x"}'):
            with self.subTest(text=text), self.assertRaises(ProtocolError):
                parse_action(text)

    def test_invalid(self) -> None:
        for text in ("no json here", '{"action": "dance"}', "[1, 2]", '{"action": "done"'):
            with self.subTest(text=text), self.assertRaises(ProtocolError):
                parse_action(text)


if __name__ == "__main__":
    unittest.main()


class LenientFormTests(unittest.TestCase):
    def test_tool_shorthand(self) -> None:
        action = parse_action('{"action": "write_note", "args": {"text": "x"}}')
        self.assertEqual(action, {"action": "tool", "tool": "write_note", "args": {"text": "x"}})

    def test_object_content(self) -> None:
        action = parse_action('{"action": "message", "to": "sender", "content": {"messages": ["hi"]}}')
        self.assertEqual(action["content"], {"messages": ["hi"]})


class ErrorMessageTests(unittest.TestCase):
    def test_invalid_json_error_says_where(self) -> None:
        with self.assertRaises(ProtocolError) as ctx:
            parse_action('{"action": "message", "to": "sender", "content": {"messages": ["hi"]]}')
        self.assertIn("invalid JSON", str(ctx.exception))
        self.assertIn("character", str(ctx.exception))
