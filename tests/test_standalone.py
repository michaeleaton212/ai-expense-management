import io
import os
import re
import secrets
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from analysis_service import InvalidAssessment, analyze
from app import create_app, route_claim
from evaluate_receipts import fixtures
from receipt_image import normalize


class StandaloneTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "claims.db"
        self.password = secrets.token_hex(16)
        self.client = create_app(self.db, self.password).test_client()
        env = patch.dict(
            os.environ,
            {
                "OPENROUTER_API_KEY": "",
                "MAIL_ALLOWED_RECIPIENTS": "demo@example.invalid",
                "MAIL_DOMAIN": "example.invalid",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        page = self.client.get("/").text
        with self.client.session_transaction() as session:
            csrf = session["csrf"]
        self.form = {
            "csrf": csrf,
            "token": re.findall('name="token" value="([a-f0-9]+)"', page)[0],
            "name": "Synthetic Employee",
            "email": "demo@example.invalid",
            "merchant": "Test Rail",
            "category": "Travel",
            "amount": "15.50",
            "currency": "CHF",
            "date": "2025-01-21",
            "purpose": "Customer meeting",
        }

    def test_replay_restart_and_terminal_decision(self):
        first = self.client.post("/", data=self.form)
        ref = re.findall("EX-[A-F0-9]{12}", first.text)[0]
        self.assertIn(ref, self.client.post("/", data=self.form).text)
        client = create_app(self.db, self.password).test_client()
        client.get("/login")
        with client.session_transaction() as session:
            csrf = session["csrf"]
        client.post("/login", data={"csrf": csrf, "password": self.password})
        with client.session_transaction() as session:
            csrf = session["csrf"]
        url = f"/review/{ref}/decision"
        self.assertEqual(
            client.post(
                url, data={"csrf": csrf, "decision": "Rejected", "reason": " "}
            ).status_code,
            400,
        )
        with patch("app.send_message", side_effect=OSError()) as send:
            payload = {
                "csrf": csrf,
                "decision": "Approved",
                "reason": "Verified the supplier visit.",
            }
            self.assertEqual(client.post(url, data=payload).status_code, 302)
            self.assertEqual(client.post(url, data=payload).status_code, 409)
            send.assert_called_once()
        page = client.get("/review/" + ref).text
        self.assertIn("Delivery unconfirmed", page)
        self.assertIn("Verified the supplier visit.", page)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM claims").fetchone()[0], 1)

    def test_review_notice_sent_once_on_repeat_routing(self):
        response = self.client.post("/", data=self.form)
        ref = re.findall("EX-[A-F0-9]{12}", response.text)[0]
        with closing(sqlite3.connect(self.db)) as db, patch("app.send_message") as send:
            db.row_factory = sqlite3.Row
            route_claim(db, ref, {})
            route_claim(db, ref, {})
            send.assert_called_once()
            self.assertIn(
                "Processing may take longer", send.call_args.args[0].get_content()
            )
            self.assertEqual(
                db.execute("SELECT status FROM claims WHERE ref=?", (ref,)).fetchone()[
                    0
                ],
                "Pending",
            )

    def test_validation(self):
        for key, value in [
            ("email", "other@example.invalid"),
            ("date", "2099-12-01"),
            ("date", "2025-02-30"),
            ("amount", "NaN"),
            ("amount", "2.000"),
            ("currency", "ZZZ"),
            ("category", "Unknown"),
            ("purpose", " "),
        ]:
            with self.subTest(key=key, value=value):
                self.assertEqual(
                    self.client.post("/", data={**self.form, key: value}).status_code,
                    400,
                )
        self.assertEqual(
            self.client.post(
                "/",
                data={**self.form, "receipt": (io.BytesIO(b"unreadable"), "scan.png")},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/", data={**self.form, "csrf": "invalid"}).status_code,
            403,
        )

    def test_login_limit(self):
        for _ in range(12):
            self.assertEqual(
                self.client.post(
                    "/login", data={"csrf": self.form["csrf"], "password": "wrong"}
                ).status_code,
                403,
            )
        self.assertEqual(
            self.client.post(
                "/login", data={"csrf": self.form["csrf"], "password": "wrong"}
            ).status_code,
            429,
        )

    def test_schema_and_file_type(self):
        claim, _, image, _ = next(fixtures())
        with self.assertRaises(ValueError):
            normalize(image, "pdf")
        packets: tuple[object, ...] = (
            [],
            {},
            {"choices": [{"message": {"content": '{"decision":"Approved"}'}}]},
        )
        for packet in packets:
            resp = Mock()
            resp.json.return_value = packet
            with (
                patch("analysis_service.requests.post", return_value=resp),
                self.assertRaises(InvalidAssessment),
            ):
                analyze(claim, image, {}, "test")
