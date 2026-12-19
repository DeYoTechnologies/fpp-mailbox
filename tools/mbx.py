#!/usr/bin/env python3
"""Claude-side helper: send a command to the FPP mailbox and wait for the answer.

  python3 mbx.py <ops-clone-dir> <cmd> ['{"json":"args"}'] [--wait 90] [--file local_path:files/name]

Prints the outbox result JSON. Exit 0 if ok, 1 if the command failed, 2 if no answer in time
(FPP off / mailbox down / not set up - send 'ping' and check the FPP Mailbox page).
"""
import json, os, subprocess, sys, time
from datetime import datetime


def git(d, *a):
    r = subprocess.run(["git", "-C", d] + list(a), capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"git {' '.join(a)} failed: {r.stderr.strip()}")
    return r.stdout.strip()


def main():
    argv = sys.argv[1:]
    wait, files = 90, []
    if "--wait" in argv:
        i = argv.index("--wait"); wait = int(argv[i + 1]); del argv[i:i + 2]
    while "--file" in argv:
        i = argv.index("--file"); files.append(argv[i + 1]); del argv[i:i + 2]
    d, cmd = argv[0], argv[1]
    args = json.loads(argv[2]) if len(argv) > 2 else {}
    cid = datetime.now().strftime("%Y%m%d-%H%M%S-") + cmd
    git(d, "pull", "-q", "--rebase")
    for spec in files:
        local, dest = spec.split(":", 1)
        assert dest.startswith("files/")
        os.makedirs(os.path.join(d, os.path.dirname(dest)), exist_ok=True)
        with open(local, "rb") as s, open(os.path.join(d, dest), "wb") as o:
            o.write(s.read())
        git(d, "add", dest)
    os.makedirs(os.path.join(d, "inbox"), exist_ok=True)
    with open(os.path.join(d, "inbox", cid + ".json"), "w") as f:
        json.dump({"cmd": cmd, "args": args}, f)
    git(d, "add", f"inbox/{cid}.json")
    git(d, "commit", "-qm", f"claude: {cid}")
    for _ in range(4):
        r = subprocess.run(["git", "-C", d, "push", "-q"], capture_output=True, text=True)
        if r.returncode == 0:
            break
        git(d, "pull", "-q", "--rebase")       # the FPP committed a result meanwhile
    else:
        raise SystemExit("push failed: " + r.stderr)
    out = os.path.join(d, "outbox", cid + ".json")
    t0 = time.time()
    while time.time() - t0 < wait:
        time.sleep(8)
        subprocess.run(["git", "-C", d, "pull", "-q", "--rebase"], capture_output=True)
        if os.path.exists(out):
            res = json.load(open(out))
            print(json.dumps(res, indent=1))
            sys.exit(0 if res.get("ok") else 1)
    print(json.dumps({"id": cid, "ok": False, "error": f"no answer in {wait}s"}))
    sys.exit(2)


if __name__ == "__main__":
    main()
