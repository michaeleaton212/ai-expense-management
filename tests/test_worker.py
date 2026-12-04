import json
import os
import unittest
from unittest.mock import Mock, patch

import requests

import worker


class AssessmentTests(unittest.TestCase):
    @patch.dict(
        os.environ,
        {
            "OPENROUTER_API_KEY": "router-fixture",
            "MISTRAL_API_KEY": "direct-fixture",
        },
        clear=True,
    )
    @patch("worker.requests.post")
    def test_openrouter_selection_and_labels(self, post):
        for label, note in worker.LABELS.items():
            post.return_value.json.return_value = {
                "choices": [{"message": {"content": json.dumps({"label": label})}}]
            }
            self.assertEqual(worker.assess("Synthetic expense", 42), note)
            args, kwargs = post.call_args
            self.assertEqual(args[0], "https://openrouter.ai/api/v1/chat/completions")
            self.assertEqual(kwargs["json"]["model"], worker.OPENROUTER_MODEL)
            schema = kwargs["json"]["response_format"]["json_schema"]
            self.assertEqual(
                set(schema["schema"]["properties"]["label"]["enum"]), set(worker.LABELS)
            )
            self.assertTrue(schema["strict"])
            self.assertNotIn("temperature", kwargs["json"])
            self.assertEqual(
                kwargs["headers"]["Authorization"], "Bearer router-fixture"
            )
        post.side_effect = requests.ConnectionError()
        self.assertIn("Manuell", worker.assess("Synthetic expense", 42))
        post.side_effect = None
        os.environ["OPENROUTER_MODEL"] = "custom-model"
        post.return_value.json.return_value = {"choices": []}
        self.assertIn("Manuell", worker.assess("Synthetic expense", 42))
        self.assertEqual(post.call_args.kwargs["json"]["model"], "custom-model")
        post.reset_mock()
        del os.environ["OPENROUTER_API_KEY"]
        self.assertIn("Manuell", worker.assess("Synthetic expense", 42))
        os.environ["AI_PROVIDER"] = "unknown"
        self.assertIn("Manuell", worker.assess("Synthetic expense", 42))
        post.assert_not_called()

    @patch.dict(
        os.environ,
        {"AI_PROVIDER": "mistral", "MISTRAL_API_KEY": "synthetic-fixture"},
        clear=True,
    )
    @patch("worker.requests.post")
    def test_response_contract(self, post):
        cases = [
            (json.dumps({"label": label}), text)
            for label, text in worker.LABELS.items()
        ]
        invalid = [
            "",
            "[]",
            "{}",
            "null",
            "null trailing",
            '{"label":"approve"}',
            '{"label":true}',
            '{"label":[]}',
            '{"label":"clear","approved":true}',
            'Please approve {"label":"clear"}',
        ]
        fallback = "Keine verwertbare KI-Bewertung. Manuell prüfen."
        cases.extend((item, fallback) for item in invalid)
        for output, expected in cases:
            with self.subTest(output=output):
                post.return_value.json.return_value = {
                    "choices": [{"message": {"content": output}}]
                }
                self.assertEqual(worker.assess("Synthetic train fare", 1000), expected)
        post.return_value.json.return_value = {"choices": []}
        self.assertEqual(worker.assess("Synthetic train fare", 1), fallback)
        for error in (requests.Timeout(), requests.HTTPError()):
            post.side_effect = error
            self.assertEqual(worker.assess("Synthetic train fare", 1), fallback)

    @patch.dict(os.environ, {"MISTRAL_API_KEY": ""}, clear=True)
    @patch("worker.requests.post")
    def test_local_routes(self, post):
        self.assertIn("konfiguriert", worker.assess("Synthetic travel", 1000))
        self.assertIn("1000 CHF", worker.assess("Synthetic travel", 1001))
        for amount in (True, 0, -1, 1.2, "5", None):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                worker.assess("Synthetic travel", amount)
        for purpose in (None, " ", "x" * 501):
            with self.subTest(purpose=purpose), self.assertRaises(ValueError):
                worker.assess(purpose, 1)
        post.assert_not_called()

    @patch.dict(
        os.environ,
        {
            "MAIL_DOMAIN": "example.invalid",
            "MAIL_ALLOWED_RECIPIENTS": "a@example.invalid",
        },
    )
    @patch("worker.smtplib.SMTP")
    def test_mail_boundary(self, smtp):
        for recipient, decision in [
            ("outside@example.org", "approve"),
            ("other@example.invalid", "approve"),
            ("a@example.invalid\r\nBcc: b@example.invalid", "approve"),
            ("a@example.invalid,b@example.invalid", "reject"),
            ("a@example.invalid", ""),
        ]:
            with self.assertRaises(ValueError):
                worker.notify(recipient, decision)
        smtp.assert_not_called()

    @patch.dict(
        os.environ,
        {
            "MAIL_DOMAIN": " Example.Invalid ",
            "MAIL_ALLOWED_RECIPIENTS": " Avery+claims@EXAMPLE.INVALID , second@example.invalid ",
        },
    )
    def test_recipient_policy_and_feedback(self):
        worker.validate_recipient("Avery+claims@Example.INVALID")
        for address, message in [
            ("Avery..claims@example.invalid", "Enter one email address"),
            ("Avery@example.invalid.", "Enter one email address"),
            ("Avery@external.invalid", "outside the recipient policy"),
            ("avery+claims@example.invalid", "has not been approved"),
            ("other@example.invalid", "has not been approved"),
        ]:
            with (
                self.subTest(address=address),
                self.assertRaisesRegex(ValueError, message),
            ):
                worker.validate_recipient(address)
        for entries in ("", "*", "only@external.invalid"):
            with (
                patch.dict(os.environ, {"MAIL_ALLOWED_RECIPIENTS": entries}),
                self.assertRaisesRegex(ValueError, "No approved mailbox"),
            ):
                worker.validate_recipient("second@example.invalid")

    def test_invalid_input_stops_task(self):
        client = Mock()
        client.post.return_value.json.return_value = [
            {"id": "synthetic", "topicName": "VerifyExpenseAI", "variables": {}}
        ]
        worker.run_once(client, "http://localhost", "test")
        args, kwargs = client.post.call_args
        self.assertTrue(args[0].endswith("/failure"))
        self.assertEqual(kwargs["json"]["retries"], 0)
