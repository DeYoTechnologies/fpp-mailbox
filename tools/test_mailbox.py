"""End-to-end test of fpp-mailbox against fake GitHub + fake fppd + a real local git plugin checkout."""
import hashlib, json, os, pwd, shutil, subprocess, sys, tempfile, urllib.error

sys.path.insert(0, os.path.dirname(__file__))
import fakes

PLUGIN_SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix="mbx-")
MEDIA = os.path.join(T, "media")
for d in ("config", "logs", "plugins", "sequences"):
    os.makedirs(os.path.join(MEDIA, d))
os.environ["FPP_MEDIA"] = MEDIA
os.environ["FPP_PLUGIN_DIR"] = os.path.join(MEDIA, "plugins")

# fpp user so the 'runuser -u fpp git ...' path is exercised like on the real box
try:
    pwd.getpwnam("fpp")
except KeyError:
    subprocess.run(["useradd", "-M", "fpp"], check=True)
os.chmod(T, 0o755)

# --- a plugin with an origin and two tags (v1 current, v2 newer) ---
def sh(*a, cwd=None):
    r = subprocess.run(list(a), cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, (a, r.stdout, r.stderr)
    return r.stdout.strip()

origin = os.path.join(T, "origin.git")
work = os.path.join(T, "work")
sh("git", "init", "-q", "--bare", "-b", "main", origin)
sh("git", "clone", "-q", origin, work)
os.makedirs(os.path.join(work, "scripts"))
with open(os.path.join(work, "scripts", "fpp_install.sh"), "w") as f:
    f.write(f'#!/bin/bash\ncat "$(dirname "$0")/../version.txt" >> {MEDIA}/logs/install-marker.log\n')
for v in ("v1", "v2"):
    with open(os.path.join(work, "version.txt"), "w") as f:
        f.write(v + "\n")
    sh("git", "add", "-A", cwd=work)
    sh("git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", v, cwd=work)
    sh("git", "tag", v, cwd=work)
sh("git", "push", "-q", "--tags", "origin", "main", cwd=work)
V2 = sh("git", "rev-parse", "v2", cwd=work)
sh("git", "checkout", "-q", "-b", "side", cwd=work)
open(os.path.join(work, "version.txt"), "w").write("side\n")
sh("git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "side", cwd=work)
SIDE = sh("git", "rev-parse", "HEAD", cwd=work)
sh("git", "push", "-q", "origin", "side", cwd=work)
plug = os.path.join(MEDIA, "plugins", "fpp-house-scores")
sh("git", "clone", "-q", origin, plug)
sh("git", "reset", "-q", "--hard", "v1", cwd=plug)
sh("chown", "-R", "fpp:fpp", plug)
sh("chown", "-R", "fpp:fpp", origin)
# FPP's Plugin Manager runs git as root: a root-owned FETCH_HEAD broke 'git fetch' as fpp (house, Dec 20)
with open(os.path.join(plug, ".git", "FETCH_HEAD"), "w") as f:
    f.write("")
os.chown(os.path.join(plug, ".git", "FETCH_HEAD"), 0, 0)
os.chmod(os.path.join(plug, ".git", "FETCH_HEAD"), 0o644)

repo = fakes.Repo()
gh_srv = fakes.serve(fakes.make_github(repo))
calls = []
fpp_srv = fakes.serve(fakes.make_fpp(calls))
fpp = f"http://127.0.0.1:{fpp_srv.server_port}"
cfg = {"repo": "o/ops", "github_api": f"http://127.0.0.1:{gh_srv.server_port}", "fpp_url": fpp,
       "fppd_url": "http://127.0.0.1:9",   # dead -> must fall back to fpp_url
       "allowed_plugins": ["fpp-house-scores"], "allowed_services": ["fpp-house-scores"], "poll_sec": 5}
json.dump(cfg, open(os.path.join(MEDIA, "config", "fpp-mailbox.json"), "w"))
open(os.path.join(MEDIA, "config", "fpp-mailbox.token"), "w").write("t0k\n")
with open(os.path.join(MEDIA, "logs", "house-scores.log"), "w") as f:
    f.write("12:00 checking ESPN\n12:01 HTTPError 503 /api/overlays\n12:02 inserted Sports - break\n")


def once():
    r = subprocess.run([sys.executable, os.path.join(PLUGIN_SRC, "mailbox.py"), "--once"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr


def out(cid):
    return json.loads(repo.read(f"outbox/{cid}.json"))


seq = os.urandom(5000)
cmds = {
    "01-ping": {"cmd": "ping"},
    "02-status": {"cmd": "status"},
    "03-log": {"cmd": "log_tail", "args": {"log": "house-scores", "lines": 50, "grep": "503"}},
    "04-api": {"cmd": "api_get", "args": {"path": "/api/playlists"}},
    "05-api-bad": {"cmd": "api_get", "args": {"path": "/etc/passwd"}},
    "06-cmd": {"cmd": "fpp_command", "args": {"command": "Start Playlist", "args": ["Main Show", "true"]}},
    "07-cmd-bad": {"cmd": "fpp_command", "args": {"command": "Run Script", "args": ["evil.sh"]}},
    "08-shell": {"cmd": "shell", "args": {"cmd": "rm -rf /"}},
    "09-put": {"cmd": "put_file", "args": {"kind": "sequences", "name": "Utah Pregame.fseq",
                                           "src": "files/utah_pregame_v2.fseq",
                                           "sha256": hashlib.sha256(seq).hexdigest()}},
    "10-put-bad": {"cmd": "put_file", "args": {"kind": "sequences", "name": "../../etc/x", "src": "files/utah_pregame_v2.fseq"}},
    "11-put-badkind": {"cmd": "put_file", "args": {"kind": "config", "name": "x", "src": "files/utah_pregame_v2.fseq"}},
    "12-upd": {"cmd": "plugin_update", "args": {"plugin": "fpp-house-scores", "tag": "v2"}},
    "13-info": {"cmd": "plugin_info", "args": {"plugin": "fpp-house-scores"}},
    "14-self": {"cmd": "plugin_update", "args": {"plugin": "fpp-mailbox", "tag": "v1"}},
    "15-notag": {"cmd": "plugin_update", "args": {"plugin": "fpp-house-scores", "tag": "v9"}},
    "16-back": {"cmd": "plugin_rollback", "args": {"plugin": "fpp-house-scores"}},
    "17-test": {"cmd": "house_scores_test", "args": {"kind": "takeover"}},
    "18-commit": {"cmd": "plugin_update", "args": {"plugin": "fpp-house-scores", "commit": V2[:10]}},
    "19-offbranch": {"cmd": "plugin_update", "args": {"plugin": "fpp-house-scores", "commit": SIDE}},
    "19b-both": {"cmd": "plugin_update", "args": {"plugin": "fpp-house-scores", "tag": "v2", "commit": V2}},
}
put = {f"inbox/{k}.json": json.dumps(v) for k, v in cmds.items()}
put["inbox/bad id!.json"] = "{}"
put["inbox/README.txt"] = "ignored"
put["files/utah_pregame_v2.fseq"] = seq
repo.push(put)

once()
fails = []
def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        fails.append(name)

f = repo.files()
check("inbox emptied (only non-json left)", [p for p in f if p.startswith("inbox/")] == ["inbox/README.txt"], [p for p in f if p.startswith("inbox/")])
check("ping", out("01-ping")["ok"] and out("01-ping")["result"]["pong"])
s = out("02-status")
check("status via fallback", s["ok"] and s["result"]["fppd"]["status_name"] == "playing" and "extra" not in s["result"]["fppd"], s)
check("status plugin head", s["result"]["plugins"]["fpp-house-scores"]["describe"].startswith("v1"), s["result"]["plugins"])
l = out("03-log")
check("log grep", l["ok"] and l["result"]["lines"] == "12:01 HTTPError 503 /api/overlays", l)
check("api_get", out("04-api")["result"]["body"] == ["Main Show", "Sports - break"], out("04-api"))
check("api_get rejects non-/api", not out("05-api-bad")["ok"])
check("fpp_command sent", ("POST", "/api/command", {"command": "Start Playlist", "args": ["Main Show", "true"]}) in calls, calls)
check("fpp_command rejects Run Script", not out("07-cmd-bad")["ok"] and not any(c[0] == "POST" and c[2]["command"] == "Run Script" for c in calls))
check("unknown command rejected", not out("08-shell")["ok"] and "unknown command" in out("08-shell")["error"])
dest = os.path.join(MEDIA, "sequences", "Utah Pregame.fseq")
check("put_file wrote bytes", out("09-put")["ok"] and open(dest, "rb").read() == seq, out("09-put"))
check("put_file owner fpp", pwd.getpwuid(os.stat(dest).st_uid).pw_name == "fpp")
check("put_file rejects traversal", not out("10-put-bad")["ok"])
check("put_file rejects kind", not out("11-put-badkind")["ok"])
u = out("12-upd")
check("plugin_update to tag", u["ok"] and u["result"]["changed"], u)
check("self-update refused", not out("14-self")["ok"])
check("missing tag refused", not out("15-notag")["ok"] and "not found" in out("15-notag")["error"], out("15-notag"))
check("info saw v2", out("13-info")["result"]["describe"].startswith("v2"), out("13-info"))
check("rollback to v1", out("16-back")["ok"] and out("16-back")["result"]["to"] == sh("git", "-c", "safe.directory=*", "rev-parse", "--short=7", "v1", cwd=plug))
check("commit update (on main)", out("18-commit")["ok"] and out("18-commit")["result"]["changed"], out("18-commit"))
check("off-branch commit refused", not out("19-offbranch")["ok"] and "not on" in out("19-offbranch")["error"], out("19-offbranch"))
check("tag+commit refused", not out("19b-both")["ok"])
check("install ran after update, rollback, commit update", open(os.path.join(MEDIA, "logs", "install-marker.log")).read().split() == ["v2", "v1", "v2"])
check("plugin checkout still owned by fpp", sh("stat", "-c", "%U", os.path.join(plug, ".git", "HEAD")) == "fpp")
check("test request queued", json.load(open(os.path.join(MEDIA, "config", "house-scores-test.request")))["kind"] == "takeover")
check("bad id answered", not json.loads(repo.read("outbox/bad id!.json"))["ok"])
check("token never in outbox", not any(b"t0k" in repo.blobs[s] for p, s in repo.files().items() if p.startswith("outbox/")))

# --- idle poll uses ETag (304), no commits ---
head = repo.head
before = repo.requests
once()
check("idle poll: one request, no commit", repo.requests - before == 1 and repo.head == head, repo.requests - before)

# --- Claude pushes while the mailbox commits -> it must rebuild on the new head, losing nothing ---
sys.path.insert(0, PLUGIN_SRC)
import mailbox as mb
repo.push({"inbox/20-ping.json": json.dumps({"cmd": "ping"})})
gh = mb.GitHub(mb.load_cfg(), "t0k")
orig = gh.req
raced = {"n": 0}
def racing(method, path, *a, **k):
    if method == "PATCH" and raced["n"] == 0:
        raced["n"] = 1
        repo.push({"inbox/21-later.json": json.dumps({"cmd": "ping"}), "notes/claude.md": "x"})
    return orig(method, path, *a, **k)
gh.req = racing
st = {}
for item in gh.inbox():
    if item["name"] == "20-ping.json":
        mb.handle(mb.load_cfg(), gh, item, mb.load_json(mb.STATE_FILE, {}), st)
f = repo.files()
check("race: result written + Claude's push kept", "outbox/20-ping.json" in f and "notes/claude.md" in f and "inbox/21-later.json" in f and "inbox/20-ping.json" not in f, sorted(f))

# --- wrong token -> clear status message, nothing processed ---
open(os.path.join(MEDIA, "config", "fpp-mailbox.token"), "w").write("wrong")
once()
stt = json.load(open(os.path.join(MEDIA, "config", "fpp-mailbox-status.json")))
check("bad token reported", "401" in stt["last_error"] and "token" in stt["last_error"], stt)
check("log has no token", "t0k" not in open(os.path.join(MEDIA, "logs", "fpp-mailbox.log")).read())

print("\n%d failed" % len(fails) if fails else "\nALL PASS")
shutil.rmtree(T, ignore_errors=True)
sys.exit(1 if fails else 0)
