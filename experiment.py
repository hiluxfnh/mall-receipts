"""Practical Works 7 and 8: backup and recovery experiment for MallReceipts.

Run the steps one after another from the project folder:

    python3 experiment.py prepare    clean start, five test receipts
    python3 experiment.py backup     backup into ./backups (outside the Docker volume)
    python3 experiment.py more       two more receipts, all seven are shown
    python3 experiment.py recover    simulate the loss, restore, verify, timings

Everything printed is also appended to evidence/pw7-8-log.txt.
The test shop is Beta Electronics (Premium plan, token beta-test-token-002).
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "http://127.0.0.1:8080"
TOKEN = "beta-test-token-002"
CONTAINER = "mallreceipts"
IMAGE = "mallreceipts:1"
VOL_WORK = "mallreceipts-data"          # working data store
VOL_NEW = "mallreceipts-data-new"       # new empty volume used after the failure
STATE = os.path.join(HERE, "evidence", "pw7-8-state.json")
LOG = os.path.join(HERE, "evidence", "pw7-8-log.txt")
RTO_TARGET_S = int(os.environ.get("RTO_TARGET_S", 15 * 60))    # proposed RTO: 15 minutes
RPO_TARGET_S = int(os.environ.get("RPO_TARGET_S", 60 * 60))    # proposed RPO: 1 hour

PRODUCTS = [
    ("LAPTOP", "Laptop", 80000, 5),
    ("PHONE", "Phone", 50000, 10),
    ("CABLE", "USB Cable", 1000, 0),
    ("MOUSE", "Mouse", 2500, 0),
    ("KEYBOARD", "Keyboard", 4500, 0),
]
BEFORE = [  # five records made before the backup
    ([("LAPTOP", 1)], 0),
    ([("CABLE", 3)], 0),
    ([("PHONE", 2)], 5),
    ([("MOUSE", 1), ("KEYBOARD", 1)], 0),
    ([("CABLE", 1), ("MOUSE", 2)], 0),
]
AFTER = [  # two records made after the backup
    ([("PHONE", 1)], 0),
    ([("LAPTOP", 1), ("CABLE", 1)], 0),
]
NEW_RECORD = ([("KEYBOARD", 2)], 0)  # made after recovery


# ------------------------------------------------------------------ helpers
def now():
    return time.time()


def stamp(t=None):
    t = now() if t is None else t
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] + " UTC"


def say(text=""):
    print(text, flush=True)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a") as f:
        f.write(text + "\n")


def banner(title):
    say()
    say("=" * 8 + f" {title} " + "=" * 8)
    say()


def sh(cmd, check=True):
    r = subprocess.run(["bash", "-c", cmd], cwd=HERE, capture_output=True, text=True)
    if check and r.returncode != 0:
        say(r.stdout + r.stderr)
        sys.exit(f"Command failed: {cmd}")
    return r.stdout.strip()


def api(method, path, body=None, token=TOKEN):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # talk to localhost directly
    try:
        with opener.open(req, timeout=10) as r:
            raw = r.read().decode()
            return r.status, json.loads(raw) if raw.startswith(("{", "[")) else raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        return e.code, json.loads(raw) if raw.startswith(("{", "[")) else raw


def wait_ready():
    for _ in range(60):
        try:
            if api("GET", "/health", token=None)[0] == 200:
                return
        except Exception:
            pass
        time.sleep(0.3)
    sys.exit("Service did not become ready")


def make_receipt(items, extra):
    body = {"items": [{"sku": s, "qty": q} for s, q in items]}
    if extra:
        body["extra_discount_percent"] = extra
    status, rc = api("POST", "/receipts", body)
    if status != 201:
        sys.exit(f"Could not create receipt: {status} {rc}")
    return rc


def money(c):
    return f"{c / 100:.2f}"


def show_records(receipts, title=None):
    if title:
        say(title)
    say(f"  {'id':>4}  {'receipt no':>10}  {'created (UTC)':<20}  {'items':<34} {'total':>9}")
    for rc in receipts:
        items = ", ".join(f"{i['qty']} x {i['name']}" for i in rc["items"])
        say(f"  {rc['id']:>4}  {rc['receipt_no']:>10}  {rc['created_at'].replace('T', ' ')[:19]:<20}  {items:<34} {money(rc['total_cents']):>9}")


def list_full():
    status, lst = api("GET", "/receipts")
    out = []
    for row in sorted(lst, key=lambda r: r["id"]):
        out.append(api("GET", f"/receipts/{row['id']}")[1])
    return out


def load_state():
    if not os.path.exists(STATE):
        sys.exit("Run the earlier steps first (prepare, backup, more).")
    return json.load(open(STATE))


def save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(st, open(STATE, "w"), indent=2)


# -------------------------------------------------------------------- steps
def prepare():
    for p in (STATE, LOG):
        if os.path.exists(p):
            os.remove(p)
    banner("PW7 step 1: where is the data stored?")
    say("The app stores all shop data (shops, tokens, products, receipts) in one SQLite file:")
    say("  /data/mall.sqlite inside the container, on the Docker volume " + VOL_WORK)
    say("There is no separate file storage, so this one file is all that needs a backup.")
    banner("Clean start")
    sh(f"docker rm -f {CONTAINER} >/dev/null 2>&1; docker volume rm -f {VOL_WORK} {VOL_NEW} >/dev/null 2>&1; true", check=False)
    say(sh("bash run.sh up"))
    say(sh("bash run.sh seed"))
    say(sh(f"docker volume ls --filter name=mallreceipts-data"))
    banner("PW7 step 2: create five test records (receipts of Beta Electronics)")
    for sku, name, price, disc in PRODUCTS:
        s, _ = api("POST", "/products", {"sku": sku, "name": name, "price_cents": price, "discount_percent": disc})
        assert s == 201, s
    say("Products added: " + ", ".join(p[0] for p in PRODUCTS))
    say()
    recs = [make_receipt(i, e) for i, e in BEFORE]
    full = list_full()
    show_records(full, "Five records created before the backup:")
    save_state({"before": full, "before_ids": [r["id"] for r in full]})
    say()
    s, me = api("GET", "/me")
    say(f"Shop status: {me['receipts_this_month']} of {me['monthly_receipt_limit']} receipts used this month ({me['plan']} plan)")
    say("Record IDs: " + ", ".join(str(r["id"]) for r in full))


def backup():
    st = load_state()
    banner("PW7 step 3: run the backup script")
    say("$ bash backup.sh")
    out = sh("bash backup.sh")
    say(out)
    info = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
    st["backup_file"] = info["BACKUP_FILE"]
    st["snapshot_time"] = info["SNAPSHOT_TIME"]
    save_state(st)
    say()
    say("Backup folder (separate from the Docker volume):")
    say(sh("ls -l backups"))
    say()
    say("Records in the snapshot: the five records created before this backup.")


def more():
    st = load_state()
    banner("PW7 step 4: create two more records after the backup")
    for i, e in AFTER:
        make_receipt(i, e)
    full = list_full()
    after_ids = [r["id"] for r in full if r["id"] not in st["before_ids"]]
    st["after_ids"] = after_ids
    st["seven"] = full
    save_state(st)
    show_records(full, f"The application now shows {len(full)} records:")
    say()
    say("Records created before the backup (5): " + ", ".join(map(str, st["before_ids"])))
    say("Records created after the backup  (2): " + ", ".join(map(str, after_ids)))
    say(f"Snapshot time of the backup: {st['snapshot_time']}")


def recover():
    st = load_state()
    if "after_ids" not in st:
        sys.exit("Run 'more' first.")
    results = []

    def check(name, expected, actual):
        ok = expected == actual
        results.append(f"{name:<58} expected {str(expected):<10} actual {str(actual):<10} {'PASS' if ok else 'FAIL'}")
        return ok

    banner("PW8 step 1: simulate the loss of the working data store")
    t_fail = now()
    say(f"FAILURE STARTS at {stamp(t_fail)}")
    say(f"$ docker rm -f {CONTAINER}      (the app is stopped)")
    sh(f"docker rm -f {CONTAINER}")
    say(f"$ docker run ... --mount type=volume,src={VOL_NEW},dst=/data {IMAGE}      (new, empty volume)")
    sh(f"docker volume rm -f {VOL_NEW} >/dev/null 2>&1; docker volume create {VOL_NEW} >/dev/null && "
       f"docker run -d --name {CONTAINER} -p 127.0.0.1:8080:8080 --mount type=volume,src={VOL_NEW},dst=/data {IMAGE}")
    wait_ready()
    say("The app is running again, but on an empty data store.")
    say()
    s, body = api("GET", "/me")
    say(f"GET /me with the shop token -> HTTP {s} {body.get('error', '')}  (the shop itself is gone)")
    say("Creating the test shops again, as an empty system would have them:")
    say(sh(f"docker exec {CONTAINER} python seed.py"))
    s, lst = api("GET", "/receipts")
    say(f"GET /receipts -> HTTP {s}, {len(lst)} records")
    unavailable = 0
    for rid in st["before_ids"] + st["after_ids"]:
        s, _ = api("GET", f"/receipts/{rid}")
        say(f"GET /receipts/{rid} -> HTTP {s}")
        unavailable += s == 404
    check("1a no records after the failure", 0, len(lst))
    check("1b all 7 old record IDs answer 404", 7, unavailable)

    banner("PW8 step 2: restore from the backup")
    say(f"$ bash restore.sh {st['backup_file']} {VOL_NEW}")
    say(sh(f"bash restore.sh {st['backup_file']} {VOL_NEW}"))
    wait_ready()

    banner("PW8 step 3: verify the recovered data")
    full = list_full()
    show_records(full, f"The recovered application shows {len(full)} records:")
    say()
    ids = [r["id"] for r in full]
    check("2a records after recovery", 5, len(full))
    check("2b the five original IDs are present", True, ids == st["before_ids"])
    same = all(a == b for a, b in zip(full, st["before"])) and len(full) == len(st["before"])
    check("2c contents identical to the pre-backup data", "identical", "identical" if same else "DIFFERENT")
    gone = 0
    for rid in st["after_ids"]:
        s, _ = api("GET", f"/receipts/{rid}")
        say(f"GET /receipts/{rid} (created after the backup) -> HTTP {s}")
        gone += s == 404
    check("2d the 2 records made after the backup are absent", 2, gone)
    say()
    rc = make_receipt(*NEW_RECORD)
    s, back = api("GET", f"/receipts/{rc['id']}")
    t_verified = now()
    say(f"New record created: id {rc['id']}, receipt no {rc['receipt_no']}, total {money(rc['total_cents'])}")
    say(f"Read back: GET /receipts/{rc['id']} -> HTTP {s}, total {money(back['total_cents'])}")
    check("3a new record accepted (write)", True, rc["id"] is not None)
    check("3b new record read back identical (read)", "identical", "identical" if back == rc else "DIFFERENT")
    say(f"VERIFIED at {stamp(t_verified)}")

    banner("PW8 step 4: measurements")
    snap = datetime.strptime(st["snapshot_time"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc).timestamp()
    recovery_s = t_verified - t_fail
    window_s = t_fail - snap
    lost = len(st["after_ids"])
    say(f"Snapshot time of the restored backup : {st['snapshot_time']}")
    say(f"Failure started                      : {stamp(t_fail)}")
    say(f"Reading and writing verified         : {stamp(t_verified)}")
    say()
    say(f"Recovery time (failure start -> verified read and write): {recovery_s:.1f} seconds")
    say(f"Potential data loss window (snapshot -> failure start)  : {window_s:.1f} seconds ({window_s / 60:.1f} minutes)")
    say(f"Records actually lost                                   : {lost}")
    say()
    say(f"Proposed RTO: {RTO_TARGET_S // 60} minutes. Measured {recovery_s:.1f} s -> " + ("met" if recovery_s <= RTO_TARGET_S else "NOT met"))
    say(f"Proposed RPO: {RPO_TARGET_S // 60} minutes. Measured {window_s / 60:.1f} min -> " + ("met" if window_s <= RPO_TARGET_S else "NOT met"))
    check("4a recovery time within the RTO", "met", "met" if recovery_s <= RTO_TARGET_S else "not met")
    check("4b data loss window within the RPO", "met", "met" if window_s <= RPO_TARGET_S else "not met")
    check("4c records lost", 2, lost)

    banner("SUMMARY (expected vs actual)")
    for line in results:
        say(line)
    say()
    say("ALL CHECKS PASSED" if all(l.rstrip().endswith("PASS") for l in results) else "SOME CHECKS FAILED")
    st.update({"t_fail": stamp(t_fail), "t_verified": stamp(t_verified), "recovery_s": round(recovery_s, 1),
               "window_s": round(window_s, 1), "lost": lost, "new_record": rc["id"]})
    save_state(st)


if __name__ == "__main__":
    steps = {"prepare": prepare, "backup": backup, "more": more, "recover": recover}
    if len(sys.argv) != 2 or sys.argv[1] not in steps:
        sys.exit(__doc__)
    steps[sys.argv[1]]()
