import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from super_manager import SuperManagerAgent

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "retest_data"


def load_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def save_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def fresh_dir(name: str) -> Path:
    d = DATA_DIR / name
    if d.exists():
        for f in d.glob("*"):
            f.unlink()
    d.mkdir(parents=True, exist_ok=True)
    return d


def worker_step(mode: str, work_dir: str, protect_flag: str):
    d = Path(work_dir)
    protect = protect_flag == "on"
    agent = SuperManagerAgent(
        tracker_file=str(d / "tracker.json"),
        outbox_file=str(d / "mock_outbox.json"),
        tickets_file=str(d / "mock_tickets.json"),
        db_path=str(d / "state.db"),
        deadline_minutes=60,
        duplicate_protection=protect,
    )

    if mode in ("reminder_crash", "reminder_replay"):
        msg = {
            "message_id": "R-MSG-1",
            "sender": "Sneha Patil",
            "timestamp": (datetime.now() - timedelta(minutes=10)).isoformat(),
            "text": "JOB-201 is done on line 1.",
        }
        agent.process_message(msg, crash_on_followup=(mode == "reminder_crash"))

    elif mode in ("ticket_crash", "ticket_replay"):
        msg = {
            "message_id": "T-MSG-1",
            "sender": "Rahul Verma",
            "timestamp": (datetime.now() - timedelta(minutes=90)).isoformat(),
            "text": "JOB-202 completed.",
        }
        agent.process_message(msg, crash_on_ticket=(mode == "ticket_crash"))


def write_tracker(path: Path, jobs: dict):
    save_json(path, {"tracker_online": True, "jobs": jobs})


def main():
    print("=== FOCUSED RETEST SUITE (USING SuperManagerAgent / LOCAL MOCKS) ===\n")

    # TEST 1A: Reminder crash-before-commit + restart replay (Protection ON)
    d_rem_on = fresh_dir("reminder_on")
    write_tracker(d_rem_on / "tracker.json", {
        "JOB-201": {"assigned_supervisor": "Sneha Patil", "status": "IN_PROGRESS", "record_id": None}
    })
    rc1 = subprocess.run([sys.executable, __file__, "worker", "reminder_crash", str(d_rem_on), "on"], stdout=subprocess.DEVNULL).returncode
    subprocess.run([sys.executable, __file__, "worker", "reminder_replay", str(d_rem_on), "on"], stdout=subprocess.DEVNULL, check=True)
    rem_on_count = len(load_json(d_rem_on / "mock_outbox.json", []))
    print(f"[TEST 1A] Reminder crash+replay (protection=ON)  | crash_rc={rc1} | saved_reminders={rem_on_count} (expected=1) -> {'PASS' if rem_on_count == 1 else 'FAIL'}")

    # TEST 1B: Ticket crash-before-commit + restart replay (Protection ON)
    d_tkt_on = fresh_dir("ticket_on")
    write_tracker(d_tkt_on / "tracker.json", {
        "JOB-202": {"assigned_supervisor": "Rahul Verma", "status": "IN_PROGRESS", "record_id": None}
    })
    rc2 = subprocess.run([sys.executable, __file__, "worker", "ticket_crash", str(d_tkt_on), "on"], stdout=subprocess.DEVNULL).returncode
    subprocess.run([sys.executable, __file__, "worker", "ticket_replay", str(d_tkt_on), "on"], stdout=subprocess.DEVNULL, check=True)
    tkt_on_count = len(load_json(d_tkt_on / "mock_tickets.json", []))
    print(f"[TEST 1B] Ticket crash+replay   (protection=ON)  | crash_rc={rc2} | saved_tickets={tkt_on_count} (expected=1)   -> {'PASS' if tkt_on_count == 1 else 'FAIL'}")

    # TEST 2: Negative control (Protection OFF)
    d_rem_off = fresh_dir("reminder_off")
    write_tracker(d_rem_off / "tracker.json", {
        "JOB-201": {"assigned_supervisor": "Sneha Patil", "status": "IN_PROGRESS", "record_id": None}
    })
    rc3 = subprocess.run([sys.executable, __file__, "worker", "reminder_crash", str(d_rem_off), "off"], stdout=subprocess.DEVNULL).returncode
    subprocess.run([sys.executable, __file__, "worker", "reminder_replay", str(d_rem_off), "off"], stdout=subprocess.DEVNULL, check=True)
    rem_off_count = len(load_json(d_rem_off / "mock_outbox.json", []))
    print(f"[TEST 2]  Reminder crash+replay (protection=OFF) | crash_rc={rc3} | saved_reminders={rem_off_count} (expected=1) -> {'PASS' if rem_off_count == 1 else 'FAIL (duplicate reproduced)'}")

    # TEST 3: Strict proof verification & unrelated job isolation
    print("\n[TEST 3]  Strict Proof Verification & Job Isolation")
    d_proof = fresh_dir("proof_check")
    tracker_path = d_proof / "tracker.json"
    agent = SuperManagerAgent(
        tracker_file=str(tracker_path),
        outbox_file=str(d_proof / "mock_outbox.json"),
        tickets_file=str(d_proof / "mock_tickets.json"),
        db_path=str(d_proof / "state.db"),
        duplicate_protection=True,
    )
    unrelated_job = {"assigned_supervisor": "Amit Joshi", "status": "IN_PROGRESS", "record_id": None, "expected_qty": 50, "quantity": 0}
    cases = [
        ("P-MSG-1", "Stale/old proof",         {"assigned_supervisor": "Sneha Patil", "status": "SAVED", "record_id": "ERP-OLD-1", "is_fresh": False, "expected_qty": 120, "quantity": 120}),
        ("P-MSG-2", "Partial qty (30 of 120)", {"assigned_supervisor": "Sneha Patil", "status": "SAVED", "record_id": "ERP-PART-1", "is_fresh": True, "expected_qty": 120, "quantity": 30}),
        ("P-MSG-3", "Uncertain lookup",        {"assigned_supervisor": "Sneha Patil", "status": "SAVED", "record_id": "ERP-UNC-1", "is_fresh": True, "expected_qty": 120, "quantity": 120, "uncertain": True}),
        ("P-MSG-4", "Fresh exact proof (120)", {"assigned_supervisor": "Sneha Patil", "status": "SAVED", "record_id": "ERP-OK-1", "is_fresh": True, "expected_qty": 120, "quantity": 120}),
        ("P-MSG-5", "Replay fresh exact proof",{"assigned_supervisor": "Sneha Patil", "status": "SAVED", "record_id": "ERP-OK-1", "is_fresh": True, "expected_qty": 120, "quantity": 120}),
    ]
    close_transitions = 0
    for msg_id, label, j_rec in cases:
        write_tracker(tracker_path, {"JOB-301": j_rec, "JOB-999": unrelated_job})
        prev_status = agent.store.get_job_state("JOB-301")["status"]
        agent.process_message({
            "message_id": msg_id,
            "sender": "Sneha Patil",
            "timestamp": datetime.now().isoformat(),
            "text": "JOB-301 is done.",
        })
        new_status = agent.store.get_job_state("JOB-301")["status"]
        if prev_status != "CLOSED" and new_status == "CLOSED":
            close_transitions += 1
        print(f"  - {label:25s} -> status={new_status}")

    unrelated_status = agent.store.get_job_state("JOB-999")["status"]
    print(f"  - JOB-301 total transitions to CLOSED: {close_transitions} (expected=1)")
    print(f"  - Unrelated JOB-999 status: {unrelated_status} (expected=OPEN, unchanged)")


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "worker":
        worker_step(sys.argv[2], sys.argv[3], sys.argv[4])
    else:
        main()