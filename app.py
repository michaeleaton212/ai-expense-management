"""Local standalone application. Run with python app.py."""

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
from email.message import EmailMessage
from functools import wraps
from getpass import getpass
from pathlib import Path

import requests
from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    abort,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from waitress import serve
from werkzeug.security import check_password_hash, generate_password_hash

from analysis_service import analyze, differences, policy_flags
from receipt_image import MAX_BYTES, normalize
from worker import LOCAL, recipient_hint, send_message, validate_recipient

ROOT = Path(__file__).resolve().parent
DDL = """
CREATE TABLE IF NOT EXISTS claims(
 ref TEXT PRIMARY KEY, token TEXT UNIQUE, created TEXT DEFAULT CURRENT_TIMESTAMP,
 details TEXT NOT NULL, fingerprint TEXT NOT NULL, digest TEXT, receipt BLOB,
 rules TEXT NOT NULL, assessment TEXT, issues TEXT DEFAULT '[]', analysis_note TEXT NOT NULL,
 flagged INTEGER DEFAULT 1, status TEXT DEFAULT 'Pending', reason TEXT DEFAULT '',
 mail TEXT DEFAULT 'Awaiting decision');
CREATE INDEX IF NOT EXISTS claim_fingerprint ON claims(fingerprint);
CREATE INDEX IF NOT EXISTS receipt_digest ON claims(digest);
CREATE TABLE IF NOT EXISTS history(ref TEXT, at TEXT DEFAULT CURRENT_TIMESTAMP, event TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS review_notices(ref TEXT PRIMARY KEY, delivery TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS limits(bucket TEXT PRIMARY KEY, count INTEGER, until INTEGER);
"""


def finish_decision(db, ref, decision, reason, actor):
    """Commit one terminal decision, then send exactly one notification attempt."""
    with db:
        updated = db.execute(
            "UPDATE claims SET status=?,reason=?,mail='Delivery unconfirmed' WHERE ref=? AND status='Pending'",
            (decision, reason, ref),
        )
        if not updated.rowcount:
            return False
        db.execute(
            "INSERT INTO history(ref,event) VALUES(?,?)",
            (ref, actor + " recorded decision: " + decision),
        )
    next_step = (
        "Keep this reference for reimbursement enquiries."
        if decision == "Approved"
        else "Contact your reviewer with this reference if you have further evidence."
    )
    delivery = notify_employee(
        db,
        ref,
        f"Expense {decision.lower()}",
        f"was {decision.lower()}.",
        f"{actor} explanation: {reason}\n\n{next_step}",
    )
    with db:
        db.execute("UPDATE claims SET mail=? WHERE ref=?", (delivery, ref))
        db.execute("INSERT INTO history(ref,event) VALUES(?,?)", (ref, delivery))
    return True


def notify_employee(db, ref, subject, outcome, explanation):
    c = json.loads(
        db.execute("SELECT details FROM claims WHERE ref=?", (ref,)).fetchone()[0]
    )
    try:
        validate_recipient(c["email"])
        if (
            os.getenv("SMTP_HOST", "127.0.0.1") not in LOCAL
            and os.getenv("ENABLE_EXTERNAL_MAIL") != "1"
        ):
            raise ValueError("External mail disabled")
        message = EmailMessage()
        message["From"] = os.getenv("MAIL_FROM", "expenses@example.invalid")
        message["To"] = c["email"]
        message["Subject"] = f"{ref} - {subject}"
        message.set_content(
            f"Hello {c['name']},\n\nYour claim {ref} for {c['currency']} {c['amount']} {outcome}\n\n{explanation}"
        )
        send_message(message)
        return "Accepted by SMTP"
    except (ValueError, OSError):
        return "Delivery unconfirmed"


def route_claim(db, ref, policy):
    """Apply the demo policy to one assessed claim. Keep uncertain cases in the review queue."""
    row = db.execute(
        "SELECT details,assessment,rules,issues,flagged,receipt IS NOT NULL AS has_receipt FROM claims WHERE ref=? AND status='Pending'",
        (ref,),
    ).fetchone()
    if row is None:
        return
    claim = json.loads(row["details"])
    assessment = json.loads(row["assessment"] or "null")
    rules = json.loads(row["rules"])
    if (
        not row["flagged"]
        and row["has_receipt"]
        and assessment
        and assessment["recommendation"] == "consistent"
        and not rules
        and not json.loads(row["issues"])
        and not differences(claim, assessment)
        and claim["category"] in policy["category_limits"]
        and claim["currency"] in policy["currencies"]
        and not policy_flags(claim, policy, True, False)
    ):
        finish_decision(
            db,
            ref,
            "Approved",
            "Receipt fields match the submitted claim. The assessment is consistent and all configured policy and duplicate checks passed.",
            "Automatic policy",
        )
        return
    with db:
        inserted = db.execute(
            """INSERT OR IGNORE INTO review_notices(ref,delivery)
            SELECT ref,'Delivery unconfirmed' FROM claims WHERE ref=? AND status='Pending'""",
            (ref,),
        )
        if not inserted.rowcount:
            return
        db.execute(
            "INSERT INTO history(ref,event) VALUES(?,?)",
            (ref, "Automatic checks referred the claim to the finance review queue"),
        )
    delivery = notify_employee(
        db,
        ref,
        "Expense requires review",
        "requires further review.",
        "The automatic checks could not clear your claim. A finance team member will review it. Processing may take longer. We will email you the final decision.",
    )
    with db:
        db.execute("UPDATE review_notices SET delivery=? WHERE ref=?", (delivery, ref))
        db.execute(
            "INSERT INTO history(ref,event) VALUES(?,?)",
            (ref, "Review notice: " + delivery),
        )


def create_app(database, password, provider=analyze):
    if len(password) < 12:
        raise ValueError("Use a reviewer password of at least 12 characters.")
    verifier = generate_password_hash(password)
    app = Flask(__name__)
    app.config.update(
        AUTO_APPROVE_MATCHED=os.getenv("AUTO_APPROVE_MATCHED") == "1",
        SECRET_KEY=secrets.token_bytes(32),
        MAX_CONTENT_LENGTH=MAX_BYTES + 32000,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
        TRUSTED_HOSTS=["localhost", "127.0.0.1"],
        MAX_FORM_PARTS=20,
    )
    policy = json.loads((ROOT / "policy.json").read_text())
    with closing(sqlite3.connect(database)) as db:
        db.executescript(DDL)

    def conn():
        if "db" not in g:
            g.db = sqlite3.connect(database, timeout=8)
            g.db.row_factory = sqlite3.Row
        return g.db

    @app.teardown_appcontext
    def close(_error):
        if "db" in g:
            g.db.close()

    @app.before_request
    def csrf():
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(24)
        if request.method == "POST" and not hmac.compare_digest(
            request.form.get("csrf", "").encode(), session["csrf"].encode()
        ):
            abort(403)

    @app.after_request
    def headers(response):
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; object-src 'none'; form-action 'self'; base-uri 'none'",
            }
        )
        return response

    def limit(action, maximum):
        db = conn()
        now = int(time.time())
        with db:
            db.execute("DELETE FROM limits WHERE until<=?", (now,))
            count = db.execute(
                """INSERT INTO limits VALUES(?,1,?) ON CONFLICT(bucket) DO UPDATE SET count=count+1 RETURNING count""",
                (action + str(request.remote_addr), now + 3600),
            ).fetchone()[0]
        if count > maximum:
            abort(429)

    def reviewer(fn):
        @wraps(fn)
        def protected(*args, **kwargs):
            if not session.get("reviewer"):
                abort(403)
            return fn(*args, **kwargs)

        return protected

    def field(name, maximum, optional=False):
        value = request.form.get(name, "").strip()
        if (
            (not value and not optional)
            or len(value) > maximum
            or any(ord(c) < 32 and c not in "\r\n" for c in value)
        ):
            raise ValueError(f"Check the {name} field.")
        if name not in ("purpose", "notes", "reason") and any(
            c in value for c in "\r\n"
        ):
            raise ValueError(f"Check the {name} field.")
        return value

    @app.route("/", methods=["GET", "POST"])
    def submit():
        def form(error=None):
            return render_template(
                "submit.html",
                policy=policy,
                email_hint=recipient_hint(),
                today=date.today().isoformat(),
                token=secrets.token_hex(24),
                error=error,
            )

        if request.method == "GET":
            return form()
        token = request.form.get("token", "")
        if not re.fullmatch("[a-f0-9]{48}", token):
            abort(400)
        existing = (
            conn().execute("SELECT ref FROM claims WHERE token=?", (token,)).fetchone()
        )
        if existing:
            return render_template(
                "confirmation.html",
                ref=existing["ref"],
                status=current_status(existing["ref"]),
            )
        limit("claim", 25)
        try:
            claim = {
                k: field(k, n, k == "notes")
                for k, n in {
                    "name": 80,
                    "email": 254,
                    "date": 10,
                    "category": 30,
                    "merchant": 100,
                    "amount": 12,
                    "currency": 3,
                    "purpose": 500,
                    "notes": 500,
                }.items()
            }
            validate_recipient(claim["email"])
            if date.fromisoformat(claim["date"]) > date.today() or not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}", claim["date"]
            ):
                raise ValueError("Enter an expense date through today.")
            if (
                claim["category"] not in policy["category_limits"]
                or claim["currency"] not in policy["currencies"]
            ):
                raise ValueError("Select a listed category and currency.")
            if (
                not re.fullmatch(r"[0-9]{1,8}(\.\d{1,2})?", claim["amount"])
                or Decimal(claim["amount"]) <= 0
            ):
                raise ValueError(
                    "Enter a positive amount with up to two decimal places."
                )
            claim["amount"] = format(Decimal(claim["amount"]), ".2f")
            upload = request.files.get("receipt")
            image = (
                normalize(
                    upload.read(MAX_BYTES + 1),
                    upload.filename.rsplit(".", 1)[-1].lower(),
                )
                if upload and upload.filename
                else None
            )
        except ValueError as exc:
            return form(str(exc)), 400
        ref = "EX-" + secrets.token_hex(6).upper()
        digest = hashlib.sha256(image).hexdigest() if image else None
        fingerprint = json.dumps(
            [
                claim[k].casefold()
                for k in ("email", "merchant", "date", "amount", "currency")
            ]
        )
        db = conn()
        with db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT ref,status FROM claims WHERE token=?", (token,)
            ).fetchone()
            if existing:
                return render_template(
                    "confirmation.html", ref=existing["ref"], status=existing["status"]
                )
            duplicate = db.execute(
                "SELECT 1 FROM claims WHERE fingerprint=? OR digest=? LIMIT 1",
                (fingerprint, digest),
            ).fetchone()
            rules = policy_flags(claim, policy, bool(image), bool(duplicate))
            db.execute(
                """INSERT INTO claims(ref,token,details,fingerprint,digest,receipt,rules,analysis_note)
                VALUES(?,?,?,?,?,?,?,?)""",
                (
                    ref,
                    token,
                    json.dumps(claim),
                    fingerprint,
                    digest,
                    image,
                    json.dumps(rules),
                    "Manual inspection required until an assessment is available.",
                ),
            )
            db.execute(
                "INSERT INTO history(ref,event) VALUES(?,?)",
                (ref, "Employee submitted claim"),
            )
        result = None
        issues = []
        note = (
            "No receipt available."
            if not image
            else "AI unavailable. Inspect the receipt manually."
        )
        key = os.getenv("OPENROUTER_API_KEY")
        if image and key:
            try:
                result, _ = provider(claim, image, policy, key)
                issues = differences(claim, result)
                note = "Receipt assessment available."
            except (requests.RequestException, ValueError, TypeError, LookupError):
                note = "Provider failed or returned invalid evidence. Inspect the receipt manually."
        flagged = bool(
            rules or issues or not result or result["recommendation"] == "needs_review"
        )
        with db:
            db.execute(
                "UPDATE claims SET assessment=?,issues=?,analysis_note=?,flagged=? WHERE ref=?",
                (json.dumps(result), json.dumps(issues), note, flagged, ref),
            )
            db.execute("INSERT INTO history(ref,event) VALUES(?,?)", (ref, note))
        if app.config["AUTO_APPROVE_MATCHED"]:
            route_claim(db, ref, policy)
        return render_template("confirmation.html", ref=ref, status=current_status(ref))

    def current_status(ref):
        return (
            conn()
            .execute("SELECT status FROM claims WHERE ref=?", (ref,))
            .fetchone()[0]
        )

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            limit("login", 12)
            if check_password_hash(verifier, request.form.get("password", "")[:512]):
                session.clear()
                session.update(reviewer=True, csrf=secrets.token_hex(24))
                session.permanent = True
                return redirect(url_for("queue"))
            return render_template(
                "login.html", error="Incorrect reviewer password."
            ), 403
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect("/")

    @app.get("/review")
    @reviewer
    def queue():
        db = conn()
        status = request.args.get("status", "")
        q = request.args.get("q", "")[:100]
        rows = db.execute(
            """SELECT ref,status,created,flagged,details FROM claims
            WHERE (?='' OR status=? OR (?='Flagged' AND flagged=1)) AND
            (instr(lower(ref),lower(?)) OR instr(lower(json_extract(details,'$.merchant')),lower(?)) OR instr(lower(json_extract(details,'$.name')),lower(?)))
            ORDER BY rowid DESC LIMIT 200""",
            (status, status, status, q, q, q),
        )
        stats = dict(db.execute("SELECT status,count(*) FROM claims GROUP BY status"))
        stats.update(
            Submitted=sum(stats.values()),
            Flagged=db.execute(
                "SELECT count(*) FROM claims WHERE flagged=1"
            ).fetchone()[0],
        )
        return render_template(
            "queue.html",
            rows=[(r, json.loads(r["details"])) for r in rows],
            stats=stats,
            status=status,
            q=q,
        )

    def record(ref):
        row = (
            conn()
            .execute(
                """SELECT ref,created,status,details,rules,analysis_note,assessment,issues,
        receipt IS NOT NULL AS has_receipt,reason,mail FROM claims WHERE ref=?""",
                (ref,),
            )
            .fetchone()
        )
        if not row:
            abort(404)
        return row

    @app.get("/review/<ref>")
    @reviewer
    def detail(ref):
        r = record(ref)
        return render_template(
            "detail.html",
            r=r,
            c=json.loads(r["details"]),
            rules=json.loads(r["rules"]),
            issues=json.loads(r["issues"]),
            ai=json.loads(r["assessment"] or "null"),
            history=conn().execute(
                "SELECT at,event FROM history WHERE ref=? ORDER BY rowid", (ref,)
            ),
        )

    @app.get("/review/<ref>/receipt")
    @reviewer
    def receipt(ref):
        row = (
            conn().execute("SELECT receipt FROM claims WHERE ref=?", (ref,)).fetchone()
        )
        if not row or not row[0]:
            abort(404)
        return Response(row[0], mimetype="image/png")

    @app.post("/review/<ref>/decision")
    @reviewer
    def decide(ref):
        db = conn()
        record(ref)
        decision = request.form.get("decision")
        try:
            reason = field("reason", 500)
        except ValueError:
            abort(400, "Enter a decision explanation.")
        if decision not in ("Approved", "Rejected"):
            abort(400)
        if not finish_decision(db, ref, decision, reason, "Reviewer"):
            abort(409)
        return redirect(url_for("detail", ref=ref))

    return app


if __name__ == "__main__":
    load_dotenv(ROOT / ".env")
    password = os.getenv("REVIEWER_PASSWORD") or getpass(
        "Choose a reviewer password for this run (12+ characters): "
    )
    (ROOT / "data").mkdir(exist_ok=True)
    application = create_app(ROOT / "data/claims.sqlite", password)
    print("Expense Desk is ready at http://127.0.0.1:8000", flush=True)
    serve(
        application,
        host="127.0.0.1",
        port=8000,
        max_request_body_size=MAX_BYTES + 32000,
    )
