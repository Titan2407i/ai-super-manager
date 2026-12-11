import json
from datetime import datetime
from pathlib import Path
from super_manager import SuperManagerAgent


def reset_demo_artifacts():
    for fname in ["super_manager.db", "mock_teams_outbox.json", "mock_tickets.json"]:
        p = Path(fname)
        if p.exists():
            p.unlink()


def run_all_cases():
    reset_demo_artifacts()
    tracker_path = Path("production_tracker.json")
    original_tracker = tracker_path.read_text()

    sim_now = datetime.fromisoformat("2026-12-11T09:45:00")
    inbox = json.loads(Path("teams_inbox.json").read_text())

    print("=================================================================")
    print("PHASE 1: PROCESSING INITIAL TEAMS INBOX (CASES 1, 2, 3, 4)")
    print("=================================================================")
    agent = SuperManagerAgent(deadline_minutes=60)
    for msg in inbox:
        agent.process_message(msg, current_time=sim_now)
        print("-" * 65)

    print("\n=================================================================")
    print("PHASE 2: SIMULATING RESTART & DUPLICATE INBOX REPLAY (CASE 3)")
    print("=================================================================")
    restarted_agent = SuperManagerAgent(deadline_minutes=60)
    for msg in inbox:
        restarted_agent.process_message(msg, current_time=sim_now)

    print("\n=================================================================")
    print("PHASE 3: TRACKER UPDATED FOR JOB-102 -> RE-CHECK CLOSES JOB (CASE 2)")
    print("=================================================================")
    tracker_data = json.loads(tracker_path.read_text())
    tracker_data["jobs"]["JOB-102"]["status"] = "SAVED"
    tracker_data["jobs"]["JOB-102"]["record_id"] = "ERP-REC-8802"
    tracker_path.write_text(json.dumps(tracker_data, indent=2))
    restarted_agent.recheck_open_jobs(current_time=sim_now)

    print("\n=================================================================")
    print("PHASE 4: TRACKER UNAVAILABLE CHECK (CASE 4)")
    print("=================================================================")
    tracker_data["tracker_online"] = False
    tracker_path.write_text(json.dumps(tracker_data, indent=2))
    restarted_agent.process_message({
        "message_id": "MSG-006",
        "sender": "Ramesh Patil",
        "timestamp": "2026-12-11T09:50:00",
        "text": "JOB-104 is done now."
    }, current_time=sim_now)

    print("\n=================================================================")
    print("FINAL SQLITE JOB STATES & AUDIT SUMMARY")
    print("=================================================================")
    for row in restarted_agent.store.all_job_states():
        print(f"{row[0]:<12} | Status: {row[1]:<19} | Followups: {row[2]} | Tickets: {row[3]} ({row[4]}) | {row[5]}")

    outbox = json.loads(Path("mock_teams_outbox.json").read_text())
    tickets = json.loads(Path("mock_tickets.json").read_text())
    print(f"\nTotal Teams Follow-ups Sent: {len(outbox)} (Expected: 2 -> JOB-102, JOB-103)")
    print(f"Total Escalation Tickets Created: {len(tickets)} (Expected: 1 -> JOB-103)")

    # Restore clean tracker for live review test
    tracker_path.write_text(original_tracker)


if __name__ == "__main__":
    run_all_cases()