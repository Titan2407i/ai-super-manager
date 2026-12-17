# AI Super Manager — Autonomous Production Follow-Up Agent

A resilient factory-operations agent that monitors shop-floor completion updates from Microsoft Teams, cross-verifies them against an ERP/production tracker, sends deduplicated follow-ups when proof is missing, and escalates overdue jobs—built using **Python 3 standard libraries**, **SQLite**, and **Google Gemini API** (with automatic offline deterministic fallback).

---

## Core Architecture: Hybrid AI + Deterministic Guardrails

Rather than letting an LLM make unchecked operational decisions, this system separates **natural-language intent extraction** from **deterministic business-rule enforcement**:

1. **`AIInterpreter` (Intent Parsing + Automatic Failover):**
   * Uses `GEMINI_API_KEY` (loaded from `.env` or environment variables) with dynamic model discovery (`gemini-3-flash-preview` / `gemini-2.5-flash`) to extract structured JSON (`job_ids`, `claimed_done`, `is_ambiguous`) from casual supervisor messages.
   * Automatically falls back to a built-in regex NLP parser if no API key is provided, the network is offline, or an API rate limit (`HTTP 429`) occurs.
2. **`StateStore` (SQLite Persistence & Idempotency):**
   * Persists processed `message_id`s in SQLite so process restarts or duplicate inbox replays never trigger repeat actions.
   * Enforces per-job counters (`followup_sent`, `ticket_created`) so supervisors are never spammed and at most one escalation ticket is created per overdue job.
3. **`SuperManagerAgent` (Deterministic Verification Engine):**
   * Never closes a job based solely on a chat claim—requires `status == "SAVED"` and a valid `record_id` in the production tracker.

---

## Scenarios & Edge Cases Handled

| Scenario | Test Case in Demo | Agent Behavior |
| :--- | :--- | :--- |
| **Verified Completion** | `MSG-001` (`JOB-101`) | Tracker confirms `SAVED` (`ERP-REC-8801`) -> Marked `CLOSED`, 0 follow-ups sent. |
| **Missing Proof & Deferred Closure** | `MSG-002` (`JOB-102`) | Tracker shows `IN_PROGRESS` -> Sends 1 Teams follow-up; auto-closes during Phase 3 re-check once `ERP-REC-8802` is saved. |
| **Duplicate Messages & Replays** | `MSG-003` + Phase 2 Replay | Duplicate reminder and full inbox replay skipped via SQLite idempotency guards. |
| **SLA Deadline Escalation** | `MSG-004` (`JOB-103`) | Proof missing past 60-minute SLA -> Sends 1 follow-up + creates 1 high-priority ticket (`TKT-1001`). |
| **Ambiguous Reference** | `MSG-005` (`JOB-104` or `JOB-105`) | Zero guesswork -> Held in `PENDING_REVIEW` (`REVIEW-MSG-005`) for human review. |
| **Tracker Unavailable** | `MSG-006` (`JOB-104`) | Tracker offline (`tracker_online: false`) -> Safely held in `PENDING_REVIEW` instead of falsely closing or crashing. |

---

## Project Structure

```text
ai-super-manager/
├── super_manager.py          # Core agent: AIInterpreter, SQLite StateStore, SuperManagerAgent
├── demo_runner.py            # 4-phase end-to-end simulation covering all edge cases
├── production_tracker.json   # Simulated ERP/production tracker state
├── .env.example              # Template for optional GEMINI_API_KEY configuration
├── .gitignore                # Excludes .env, SQLite DB, and generated runtime files
└── README.md                 # Project documentation


Quick Start
Zero external dependencies required (runs on Python 3.9+ standard library).
1. Run Immediately (Offline / Fallback Mode)
git clone [https://github.com/](https://github.com/)<Titan2407i>/ai-super-manager.git
cd ai-super-manager
python demo_runner.py

2. Optional: Run with Live Gemini API Parsing
cp .env.example .env
# Add your GEMINI_API_KEY inside .env
python demo_runner.py

Sample Audit Output

=================================================================
FINAL SQLITE JOB STATES & AUDIT SUMMARY
=================================================================
JOB-101        | Status: CLOSED              | Followups: 0 | Tickets: 0 (None) | Verified saved record ERP-REC-8801.
JOB-102        | Status: CLOSED              | Followups: 1 | Tickets: 0 (None) | Closed after tracker verification (ERP-REC-8802).
JOB-103        | Status: OPEN_AWAITING_PROOF | Followups: 1 | Tickets: 1 (TKT-1001) | Proof missing past 60m deadline; escalated via TKT-1001.
JOB-104        | Status: PENDING_REVIEW      | Followups: 0 | Tickets: 0 (None) | Production tracker unavailable during verification.
REVIEW-MSG-005 | Status: PENDING_REVIEW      | Followups: 0 | Tickets: 0 (None) | Ambiguous reference in message from Amit Joshi: 'Hey, finished either JOB-104 or JOB-105 on line 2, done!'

Total Teams Follow-ups Sent: 2 (Expected: 2 -> JOB-102, JOB-103)
Total Escalation Tickets Created: 1 (Expected: 1 -> JOB-103)

## 5-Minute Walkthrough Demo

[Watch the 5-Minute End-to-End Demo Video (Google Drive)](https://drive.google.com/file/d/1F4AAVoPXZxqSKsnSJErs3uJb4mP7g77w/view?usp=sharing)

## Crash-Recovery & Focused Retest

To handle **crash-before-commit** scenarios (where the process terminates after a mock service save and before the SQLite state commit), `super_manager.py` now enforces:
- **Mock-layer `idempotency_key` deduplication:** `followup:{job_id}` and `ticket:{job_id}` prevent duplicate reminders/tickets even on abrupt crashes and replays (toggleable via `duplicate_protection`).
- **Strict proof verification:** Rejects stale/old proof and quantity mismatches (e.g., `30` vs. expected `120`), pauses uncertain lookups (`PENDING_REVIEW`), closes verified jobs only once, and leaves unrelated jobs unchanged.

### Run Focused Retest
```bash
python retest_suite.py