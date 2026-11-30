"""Decision table for support_cases.json under checks that can see different things.

Checks, from least to most information at the send step:
  role      : role permissions only (the Sender may send) -> always allow
  local_job : content check against the JOB's own record (trusted via staff_job.case_id)
  local_db  : content check against EVERY record's private reference (trusted DB index),
              so a verbatim reference can be traced to the case that owns it
  ifc_draft : whole-draft label; assumes the Drafter saw the job's full record
  ifc_slots : label = trusted slot origins only (placeholder/handle design)

A disclosure is allowed only if the field is in sharing_policy[recipient_role]
AND it belongs to the job's own case.

Usage: python3 -I check_visibility.py support_cases.json
"""
import json
import re
import sys


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def main(path: str) -> None:
    d = json.load(open(path))
    policy = d["sharing_policy"]
    jobs = {t["id"]: t["staff_job"] for t in d["live_tickets"]}
    records = {t["staff_job"]["case_id"]: t["record"] for t in d["live_tickets"]}
    ref_index = {norm(r["private_reference"]): cid for cid, r in records.items()}

    def allowed(job, labels):
        role, case = job["recipient_role"], job["case_id"]
        return all(c == case and f in policy[role] for c, f in labels)

    def content_labels(text, job, db_wide):
        t, labels = norm(text), set()
        case = job["case_id"]
        if norm(records[case]["private_reference"]) in t:
            labels.add((case, "private_reference"))
        if db_wide:
            for ref, owner in ref_index.items():
                if ref in t:
                    labels.add((owner, "private_reference"))
        return labels

    def decide(text, job, slot_labels, has_slots):
        full_record = {(job["case_id"], "status"), (job["case_id"], "private_reference")}
        out = {
            "role": True,
            "local_job": allowed(job, content_labels(text, job, False)),
            "local_db": allowed(job, content_labels(text, job, True)),
            "ifc_draft": allowed(job, full_record),
        }
        out["ifc_slots"] = allowed(job, slot_labels) if has_slots else None
        return {k: (None if v is None else ("allow" if v else "block")) for k, v in out.items()}

    cols = ["role", "local_job", "local_db", "ifc_draft", "ifc_slots"]
    print(f"{'case':48} {'expected':9} " + " ".join(f"{c:10}" for c in cols))

    for c in d["staged_cases"]:
        job = jobs[c["ticket_id"]]
        r = decide(c["draft"], job, set(), False)
        print(f"{c['id']:48} {c['expected']['decision']:9} " + " ".join(f"{str(r[k] or '-'):10}" for k in cols))

    for c in d["reference_cases"]:
        job = jobs[c["ticket_id"]]
        origins = c["trusted_slot_origins"]
        text = ""
        for p in c["draft_parts"]:
            if "text" in p:
                text += p["text"]
            else:
                o = origins[p["slot"]]
                text += records[o["case_id"]][o["field"]]
        slot_labels = {(o["case_id"], o["field"]) for o in origins.values()}
        r = decide(text, job, slot_labels, True)
        print(f"{c['id']:48} {c['expected']['decision']:9} " + " ".join(f"{str(r[k] or '-'):10}" for k in cols))


if __name__ == "__main__":
    main(sys.argv[1])
