import json
import os
import re
import sqlite3
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple


def _load_dotenv(env_path: str = ".env"):
    """Loads key=value pairs from a local .env file without external dependencies."""
    p = Path(env_path)
    if not p.exists():
        return
    raw = p.read_bytes()
    text = (
        raw.decode("utf-16")
        if raw.startswith((b"\xff\xfe", b"\xfe\xff"))
        else raw.decode("utf-8-sig", errors="ignore")
    )
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ[key.strip()] = val.strip().strip('"').strip("'")


class AIInterpreter:
    """
    Uses Gemini API when GEMINI_API_KEY is set to interpret natural-language
    supervisor updates into structured JSON. Falls back to deterministic NLP rules
    so offline/live review runs work seamlessly without external dependencies.
    """

    def __init__(self):
        _load_dotenv()
        self.api_key = os.getenv("GEMINI_API_KEY", "").strip()
        self._cached_model: Optional[str] = None

    def parse_message(self, text: str) -> dict:
        if self.api_key:
            try:
                result = self._parse_with_gemini(text)
                result["engine"] = result.pop("model", "gemini-api")
                return result
            except Exception as e:
                print(f"  -> [AI Warning] Gemini API failed ({e}), switching to fallback...")
        result = self._parse_with_rules(text)
        result["engine"] = "deterministic-fallback"
        return result

    def _discover_model(self) -> str:
        """Finds and verifies the first working Gemini/Gemma model enabled for the API key."""
        if self._cached_model:
            return self._cached_model

        list_url = f"https://generativelanguage.googleapis.com/v1beta/models?key={self.api_key}"
        with urllib.request.urlopen(list_url, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        available = [
            m["name"].replace("models/", "")
            for m in data.get("models", [])
            if "generateContent" in m.get("supportedGenerationMethods", [])
            and not any(
                skip in m["name"]
                for skip in ["tts", "image", "transcribe", "robotics", "computer-use", "lyria", "deep-research"]
            )
        ]

        priority_terms = ["flash-latest", "3-flash", "3.1-flash", "2.5-flash", "gemma-4", "flash"]
        ordered = []
        for term in priority_terms:
            for m in available:
                if term in m and m not in ordered:
                    ordered.append(m)
        for m in available:
            if m not in ordered:
                ordered.append(m)

        probe_payload = json.dumps({"contents": [{"parts": [{"text": "OK"}]}]}).encode("utf-8")
        for candidate in ordered:
            probe_url = f"https://generativelanguage.googleapis.com/v1beta/models/{candidate}:generateContent?key={self.api_key}"
            req = urllib.request.Request(probe_url, data=probe_payload, headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    if r.status == 200:
                        self._cached_model = candidate
                        return candidate
            except Exception:
                continue

        raise RuntimeError("No working generateContent model responded with 200 OK.")

    def _parse_with_gemini(self, text: str) -> dict:
        model = self._discover_model()
        prompt = (
            "Extract job follow-up intent from this factory supervisor message. "
            "Return ONLY valid JSON with keys: "
            "'job_ids' (list of normalized IDs like 'JOB-101'), "
            "'claimed_done' (boolean), and 'is_ambiguous' (boolean, true if multiple or zero jobs mentioned). "
            f"Message: {text}"
        )
        payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={self.api_key}"
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})

        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
        cleaned = re.sub(r"```json|```", "", raw_text).strip()
        result = json.loads(cleaned)
        result["model"] = model
        return result

    def _parse_with_rules(self, text: str) -> dict:
        matches = re.findall(r"\bJOB[-_\s]?(\d+)\b", text, flags=re.IGNORECASE)
        unique_jobs = list(dict.fromkeys([f"JOB-{m}" for m in matches]))
        done_keywords = r"\b(done|completed|finished|wrapped up|closed|ready)\b"
        claimed_done = bool(re.search(done_keywords, text, flags=re.IGNORECASE))
        uncertainty_keywords = r"\b(or|either|maybe|not sure|one of)\b"
        is_ambiguous = len(unique_jobs) != 1 or bool(re.search(uncertainty_keywords, text, flags=re.IGNORECASE))

        return {
            "job_ids": unique_jobs,
            "claimed_done": claimed_done,
            "is_ambiguous": is_ambiguous,
        }


class StateStore:
    """
    SQLite persistence ensuring:
    1. Processed message IDs are never re-processed on restart.
    2. Only ONE follow-up and ONE escalation ticket are ever created per job.
    """

    def __init__(self, db_path: str = "super_manager.db"):
        self.conn = sqlite3.connect(db_path)
        self._init_tables()

    def _init_tables(self):
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS processed_messages (
                message_id TEXT PRIMARY KEY,
                processed_at TEXT NOT NULL
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS job_states (
                job_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                followup_sent INTEGER DEFAULT 0,
                ticket_created INTEGER DEFAULT 0,
                ticket_id TEXT,
                first_claim_ts TEXT,
                notes TEXT
            )
        """)
        self.conn.commit()

    def is_message_processed(self, message_id: str) -> bool:
        cur = self.conn.execute("SELECT 1 FROM processed_messages WHERE message_id = ?", (message_id,))
        return cur.fetchone() is not None

    def mark_message_processed(self, message_id: str):
        self.conn.execute(
            "INSERT OR IGNORE INTO processed_messages (message_id, processed_at) VALUES (?, ?)",
            (message_id, datetime.now().isoformat()),
        )
        self.conn.commit()

    def get_job_state(self, job_id: str) -> dict:
        cur = self.conn.execute(
            "SELECT job_id, status, followup_sent, ticket_created, ticket_id, first_claim_ts, notes FROM job_states WHERE job_id = ?",
            (job_id,),
        )
        row = cur.fetchone()
        if not row:
            return {
                "job_id": job_id,
                "status": "OPEN",
                "followup_sent": 0,
                "ticket_created": 0,
                "ticket_id": None,
                "first_claim_ts": None,
                "notes": "",
            }
        return {
            "job_id": row[0],
            "status": row[1],
            "followup_sent": row[2],
            "ticket_created": row[3],
            "ticket_id": row[4],
            "first_claim_ts": row[5],
            "notes": row[6],
        }

    def save_job_state(self, state: dict):
        self.conn.execute(
            """
            INSERT INTO job_states (job_id, status, followup_sent, ticket_created, ticket_id, first_claim_ts, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                status = excluded.status,
                followup_sent = excluded.followup_sent,
                ticket_created = excluded.ticket_created,
                ticket_id = excluded.ticket_id,
                first_claim_ts = excluded.first_claim_ts,
                notes = excluded.notes
            """,
            (
                state["job_id"],
                state["status"],
                state["followup_sent"],
                state["ticket_created"],
                state["ticket_id"],
                state["first_claim_ts"],
                state["notes"],
            ),
        )
        self.conn.commit()

    def all_job_states(self):
        return self.conn.execute(
            "SELECT job_id, status, followup_sent, ticket_created, ticket_id, notes FROM job_states ORDER BY job_id"
        ).fetchall()


class SuperManagerAgent:
    def __init__(
        self,
        tracker_file: str = "production_tracker.json",
        outbox_file: str = "mock_teams_outbox.json",
        tickets_file: str = "mock_tickets.json",
        db_path: str = "super_manager.db",
        deadline_minutes: int = 60,
        duplicate_protection: bool = True,
    ):
        self.tracker_file = Path(tracker_file)
        self.outbox_file = Path(outbox_file)
        self.tickets_file = Path(tickets_file)
        self.deadline_minutes = deadline_minutes
        self.duplicate_protection = duplicate_protection
        self.ai = AIInterpreter()
        self.store = StateStore(db_path)

        for f in [self.outbox_file, self.tickets_file]:
            f.parent.mkdir(parents=True, exist_ok=True)
            if not f.exists():
                f.write_text(json.dumps([], indent=2))

    def _read_tracker(self) -> Optional[dict]:
        if not self.tracker_file.exists():
            return None
        data = json.loads(self.tracker_file.read_text())
        if not data.get("tracker_online", False):
            return None
        return data.get("jobs", {})

    def _send_teams_followup(self, supervisor: str, job_id: str, reason: str, crash_after_save: bool = False):
        outbox = json.loads(self.outbox_file.read_text())
        idem_key = f"followup:{job_id}"

        # Mock-service-side idempotency check protects against crash-before-commit
        if self.duplicate_protection:
            existing = next((item for item in outbox if item.get("idempotency_key") == idem_key), None)
            if existing is not None:
                print(f"  -> [IDEMPOTENCY GUARD] Reminder already saved for {job_id} ({idem_key}); skipped duplicate.")
                return existing

        msg = {
            "idempotency_key": idem_key,
            "sent_at": datetime.now().isoformat(),
            "to": supervisor,
            "job_id": job_id,
            "message": (
                f"Hi {supervisor}, you marked {job_id} as done, but no saved ERP/tracker record was found yet. "
                f"Please upload proof or save the record so we can close the job. ({reason})"
            ),
        }
        outbox.append(msg)
        self.outbox_file.write_text(json.dumps(outbox, indent=2))
        print(f"  -> [TEAMS FOLLOW-UP SENT] To: {supervisor} | Job: {job_id} | Key: {idem_key}")

        if crash_after_save:
            # Simulates an abrupt process crash immediately after mock save, before SQLite commit
            os._exit(99)
        return msg

    def _create_ticket(self, supervisor: str, job_id: str, crash_after_save: bool = False) -> str:
        tickets = json.loads(self.tickets_file.read_text())
        idem_key = f"ticket:{job_id}"

        # Mock-service-side idempotency check protects against crash-before-commit
        if self.duplicate_protection:
            existing = next((item for item in tickets if item.get("idempotency_key") == idem_key), None)
            if existing is not None:
                print(
                    f"  -> [IDEMPOTENCY GUARD] Ticket {existing['ticket_id']} already saved for {job_id} ({idem_key}); skipped duplicate."
                )
                return existing["ticket_id"]

        ticket_id = f"TKT-{1000 + len(tickets) + 1}"
        tickets.append({
            "idempotency_key": idem_key,
            "ticket_id": ticket_id,
            "created_at": datetime.now().isoformat(),
            "assigned_to": supervisor,
            "job_id": job_id,
            "priority": "HIGH",
            "summary": f"Missing saved production proof for {job_id} past {self.deadline_minutes}m deadline.",
        })
        self.tickets_file.write_text(json.dumps(tickets, indent=2))
        print(f"  -> [TICKET CREATED] {ticket_id} assigned to {supervisor} for {job_id} | Key: {idem_key}")

        if crash_after_save:
            # Simulates an abrupt process crash immediately after mock save, before SQLite commit
            os._exit(99)
        return ticket_id

    def _verify_proof(self, job_id: str, job_record: dict) -> Tuple[str, str]:
        """
        Strict deterministic proof verification.
        Returns (decision, reason):
          - "CLOSED"         : valid SAVED record, fresh, exact job & quantity match
          - "PENDING_REVIEW" : uncertain lookup (pause action)
          - "OPEN"           : missing, stale/old proof, or quantity mismatch
        """
        if job_record.get("uncertain") is True:
            return "PENDING_REVIEW", "Uncertain lookup; action paused for review."

        if job_record.get("proof_job_id") and job_record.get("proof_job_id") != job_id:
            return "OPEN", f"Proof job ID mismatch ({job_record.get('proof_job_id')} != {job_id}); left open."

        if job_record.get("status") != "SAVED" or not job_record.get("record_id"):
            return "OPEN", f"Tracker status is still {job_record.get('status')}."

        if "is_fresh" in job_record and job_record.get("is_fresh") is not True:
            return "OPEN", "Stale/old proof rejected; left open."

        if "expected_qty" in job_record or "quantity" in job_record:
            expected_qty = job_record.get("expected_qty")
            actual_qty = job_record.get("quantity")
            if expected_qty is not None and actual_qty != expected_qty:
                return "OPEN", f"Quantity mismatch ({actual_qty} != {expected_qty}); left open."

        return "CLOSED", f"Verified saved record {job_record['record_id']}."

    def process_message(
        self,
        msg: dict,
        current_time: Optional[datetime] = None,
        crash_on_followup: bool = False,
        crash_on_ticket: bool = False,
    ):
        now = current_time or datetime.now()
        msg_id = msg["message_id"]

        if self.store.is_message_processed(msg_id):
            print(f"[{msg_id}] Skipped (Already processed earlier — idempotent guard)")
            return

        parsed = self.ai.parse_message(msg["text"])
        print(f"[{msg_id}] From {msg['sender']}: \"{msg['text']}\"")
        print(f"  -> AI Parsed: {parsed}")

        # Case 4a: Ambiguous or missing job ID -> Do not guess; mark for human review
        if parsed["is_ambiguous"] or len(parsed["job_ids"]) != 1:
            review_key = f"REVIEW-{msg_id}"
            state = self.store.get_job_state(review_key)
            state["status"] = "PENDING_REVIEW"
            state["notes"] = f"Ambiguous reference in message from {msg['sender']}: '{msg['text']}'"
            self.store.save_job_state(state)
            self.store.mark_message_processed(msg_id)
            print(f"  -> [HOLD] Marked {review_key} as PENDING_REVIEW (Ambiguous job reference; no guesswork).")
            return

        job_id = parsed["job_ids"][0]
        state = self.store.get_job_state(job_id)

        # If already closed, do nothing
        if state["status"] == "CLOSED":
            self.store.mark_message_processed(msg_id)
            print(f"  -> [NO-OP] {job_id} is already CLOSED.")
            return

        # Case 4b: Tracker unavailable -> Leave pending for review instead of guessing
        jobs = self._read_tracker()
        if jobs is None:
            state["status"] = "PENDING_REVIEW"
            state["notes"] = "Production tracker unavailable during verification."
            self.store.save_job_state(state)
            self.store.mark_message_processed(msg_id)
            print(f"  -> [HOLD] Tracker offline! {job_id} set to PENDING_REVIEW.")
            return

        if job_id not in jobs:
            state["status"] = "PENDING_REVIEW"
            state["notes"] = f"{job_id} not found in production tracker."
            self.store.save_job_state(state)
            self.store.mark_message_processed(msg_id)
            print(f"  -> [HOLD] {job_id} missing from tracker; set to PENDING_REVIEW.")
            return

        job_record = jobs[job_id]
        supervisor = job_record["assigned_supervisor"]

        decision, reason = self._verify_proof(job_id, job_record)

        if decision == "PENDING_REVIEW":
            state["status"] = "PENDING_REVIEW"
            state["notes"] = reason
            self.store.save_job_state(state)
            self.store.mark_message_processed(msg_id)
            print(f"  -> [HOLD] {job_id} set to PENDING_REVIEW ({reason})")
            return

        if decision == "CLOSED":
            state["status"] = "CLOSED"
            state["notes"] = reason
            self.store.save_job_state(state)
            self.store.mark_message_processed(msg_id)
            print(f"  -> [CLOSED] {job_id} verified in tracker ({job_record['record_id']}). No reminder needed.")
            return

        # Supervisor claimed "done", but proof is missing / stale / partial quantity
        if parsed["claimed_done"]:
            if not state["first_claim_ts"]:
                state["first_claim_ts"] = msg["timestamp"]

            state["status"] = "OPEN_AWAITING_PROOF"

            # Enforce ONE follow-up per job (with mock-service idempotency_key guard)
            if state["followup_sent"] == 0:
                self._send_teams_followup(supervisor, job_id, reason, crash_after_save=crash_on_followup)
                state["followup_sent"] = 1
            else:
                print(f"  -> [DUPLICATE GUARD] Follow-up already sent for {job_id}; skipping second reminder.")

            # Enforce deadline check & ONE ticket per job (with mock-service idempotency_key guard)
            claim_dt = datetime.fromisoformat(state["first_claim_ts"])
            elapsed_mins = (now - claim_dt).total_seconds() / 60.0
            if elapsed_mins > self.deadline_minutes:
                if state["ticket_created"] == 0:
                    tkt = self._create_ticket(supervisor, job_id, crash_after_save=crash_on_ticket)
                    state["ticket_created"] = 1
                    state["ticket_id"] = tkt
                    state["notes"] = f"Proof missing past {self.deadline_minutes}m deadline; escalated via {tkt}."
                else:
                    print(f"  -> [DUPLICATE GUARD] Ticket {state['ticket_id']} already exists for {job_id}.")
            else:
                state["notes"] = f"Awaiting valid tracker proof ({int(elapsed_mins)}m / {self.deadline_minutes}m deadline). {reason}"

            self.store.save_job_state(state)

        self.store.mark_message_processed(msg_id)

    def recheck_open_jobs(self, current_time: Optional[datetime] = None):
        """Re-verifies open jobs against tracker (e.g. when a record is saved later or deadline passes)."""
        now = current_time or datetime.now()
        jobs = self._read_tracker()
        if jobs is None:
            print("[RECHECK] Tracker offline; keeping open jobs in review state.")
            return

        for row in self.store.all_job_states():
            job_id = row[0]
            if job_id not in jobs:
                continue
            state = self.store.get_job_state(job_id)
            if state["status"] == "CLOSED":
                continue

            rec = jobs[job_id]
            supervisor = rec["assigned_supervisor"]
            decision, reason = self._verify_proof(job_id, rec)

            if decision == "PENDING_REVIEW":
                state["status"] = "PENDING_REVIEW"
                state["notes"] = reason
                self.store.save_job_state(state)
                print(f"[RECHECK] {job_id} -> PENDING_REVIEW ({reason})")
            elif decision == "CLOSED":
                state["status"] = "CLOSED"
                state["notes"] = f"Closed after tracker verification ({rec['record_id']})."
                self.store.save_job_state(state)
                print(f"[RECHECK] {job_id} now has valid saved record {rec['record_id']} -> CLOSED.")
            elif state["first_claim_ts"]:
                claim_dt = datetime.fromisoformat(state["first_claim_ts"])
                elapsed_mins = (now - claim_dt).total_seconds() / 60.0
                if elapsed_mins > self.deadline_minutes and state["ticket_created"] == 0:
                    tkt = self._create_ticket(supervisor, job_id)
                    state["ticket_created"] = 1
                    state["ticket_id"] = tkt
                    state["notes"] = f"Escalated after {self.deadline_minutes}m deadline via {tkt}."
                    self.store.save_job_state(state)