#!/usr/bin/env python3
"""FPP Mailbox - lets Claude operate this FPP through a private GitHub repo, without a browser.

How it works
  Claude commits a command file to  inbox/<id>.json  in the ops repo (default branch main).
  This service checks the repo every poll_sec seconds, runs each command it recognises, then in ONE commit
  writes  outbox/<id>.json  (the result) and removes the inbox file.

Safety
  * Only the commands in COMMANDS exist. There is no shell command. Unknown commands are rejected and logged.
  * Plugins only move to a named release (git tag, or exact commit already on origin main), only plugins in
    allowed_plugins, and the previous
    commit is remembered so plugin_rollback can put it back. The mailbox never updates itself.
  * FPP commands are limited to allowed_fpp_commands; file uploads only go to the media folders in PUT_KINDS.
  * The GitHub token is read from a separate file (mode 600) and never written to a result or the log.

Standard library only (same as fpp-house-scores).
"""
import base64, fcntl, hashlib, json, os, re, shutil, subprocess, sys, time, traceback
import urllib.error, urllib.parse, urllib.request
from datetime import datetime

VERSION = "1.0.1"
MEDIA = os.environ.get("FPP_MEDIA", "/home/fpp/media")
PLUGIN_DIR = os.environ.get("FPP_PLUGIN_DIR", os.path.join(MEDIA, "plugins"))
CFG_FILE = os.path.join(MEDIA, "config", "fpp-mailbox.json")
TOKEN_FILE = os.path.join(MEDIA, "config", "fpp-mailbox.token")
STATE_FILE = os.path.join(MEDIA, "config", "fpp-mailbox-state.json")
ROLLBACK_FILE = os.path.join(MEDIA, "config", "fpp-mailbox-rollback.json")  # plugin -> previous commit
STATUS_FILE = os.path.join(MEDIA, "config", "fpp-mailbox-status.json")
LOGFILE = os.path.join(MEDIA, "logs", "fpp-mailbox.log")
HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULTS = {
    "repo": "",                         # owner/name of the PRIVATE ops repo, e.g. DeYoTechnologies/fpp-ops
    "branch": "main",
    "poll_sec": 20,
    "github_api": "https://api.github.com",
    "fpp_url": "http://127.0.0.1",      # Apache (UI + /api)
    "fppd_url": "http://127.0.0.1:32322",  # fppd direct (Apache's /api proxy 503s after one failure)
    "allowed_plugins": ["fpp-house-scores"],
    "allowed_services": ["fpp-house-scores"],
    "allowed_fpp_commands": [
        "Start Playlist", "Stop Now", "Stop Gracefully", "Stop Gracefully After Loop",
        "Insert Playlist After Current", "Insert Playlist Immediate",
        "Overlay Model State", "Overlay Model Clear", "Overlay Model Fill",
        "Volume Set", "Next Playlist Item", "Prev Playlist Item", "Pause Playlist", "Resume Playlist",
    ],
}
LOGS = {
    "fppd": os.path.join(MEDIA, "logs", "fppd.log"),
    "house-scores": os.path.join(MEDIA, "logs", "house-scores.log"),
    "mailbox": LOGFILE,
    "apache-error": os.path.join(MEDIA, "logs", "apache2-error.log"),
    "syslog": "/var/log/syslog",
}
PUT_KINDS = ("sequences", "playlists", "music", "videos", "effects", "images", "scripts")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.()'&+-]{0,150}$")
MAX_OUT = 200_000          # bytes of text kept in one result
MAX_FILE = 100 * 1024 * 1024


# ------------------------------------------------------------------ small helpers
def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(msg):
    line = f"{now()} {msg}\n"
    try:
        if os.path.exists(LOGFILE) and os.path.getsize(LOGFILE) > 1_000_000:
            with open(LOGFILE, "rb") as f:
                f.seek(-400_000, 2)
                tail = f.read()
            with open(LOGFILE, "wb") as f:
                f.write(b"(log trimmed)\n" + tail)
        with open(LOGFILE, "a") as f:
            f.write(line)
    except OSError:
        pass
    sys.stdout.write(line)
    sys.stdout.flush()


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, obj, mode=None):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def load_cfg():
    cfg = dict(DEFAULTS)
    cfg.update(load_json(CFG_FILE, {}))
    return cfg


def read_token():
    try:
        with open(TOKEN_FILE) as f:
            return f.read().strip()
    except OSError:
        return ""


def clip(text):
    if isinstance(text, bytes):
        text = text.decode(errors="replace")
    if len(text) > MAX_OUT:
        return "(...clipped...)\n" + text[-MAX_OUT:]
    return text


def run(argv, timeout=60, as_user=None):
    """Run a fixed argv (never a shell string). as_user: run as that account (keeps file ownership right)."""
    if as_user and as_user != "root" and os.geteuid() == 0 and shutil.which("runuser"):
        argv = ["runuser", "-u", as_user, "--"] + argv
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout + p.stderr).strip()


class CommandError(Exception):
    pass


# ------------------------------------------------------------------ GitHub (private ops repo)
class GitHub:
    def __init__(self, cfg, token):
        self.api = cfg["github_api"].rstrip("/")
        self.repo = cfg["repo"]
        self.branch = cfg["branch"]
        self.token = token
        self.etag = None

    def req(self, method, path, body=None, extra_headers=None, timeout=30):
        url = f"{self.api}/repos/{self.repo}{path}"
        headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {self.token}",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": f"fpp-mailbox/{VERSION}"}
        headers.update(extra_headers or {})
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        r = urllib.request.Request(url, data=data, method=method, headers=headers)
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, resp.headers, (json.loads(raw) if raw else None)

    def inbox(self):
        """List inbox/*.json. Returns None when nothing changed since last time (ETag 304)."""
        hdr = {"If-None-Match": self.etag} if self.etag else {}
        q = urllib.parse.urlencode({"ref": self.branch})
        try:
            _, h, items = self.req("GET", f"/contents/inbox?{q}", extra_headers=hdr)
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return None
            if e.code == 404:          # empty inbox (git keeps no empty folders) or missing branch
                self.etag = None
                return []
            raise
        self.etag = h.get("ETag")
        files = [i for i in items if i.get("type") == "file" and i["name"].endswith(".json")]
        return sorted(files, key=lambda i: i["name"])

    def blob(self, sha):
        _, _, b = self.req("GET", f"/git/blobs/{sha}", timeout=120)
        return base64.b64decode(b["content"])

    def file_sha(self, path):
        q = urllib.parse.urlencode({"ref": self.branch})
        _, _, meta = self.req("GET", f"/contents/{urllib.parse.quote(path)}?{q}")
        if not isinstance(meta, dict) or meta.get("type") != "file":
            raise CommandError(f"{path} is not a file in the ops repo")
        return meta["sha"], meta.get("size", 0)

    def commit(self, message, put=None, delete=()):
        """One commit: write {path: text} and delete paths. Retries if Claude pushed at the same time."""
        put = put or {}
        for attempt in range(5):
            _, _, ref = self.req("GET", f"/git/ref/heads/{self.branch}")
            head = ref["object"]["sha"]
            _, _, c = self.req("GET", f"/git/commits/{head}")
            tree = [{"path": p, "mode": "100644", "type": "blob", "content": t} for p, t in put.items()]
            tree += [{"path": p, "mode": "100644", "type": "blob", "sha": None} for p in delete]
            _, _, t = self.req("POST", "/git/trees", {"base_tree": c["tree"]["sha"], "tree": tree})
            _, _, nc = self.req("POST", "/git/commits", {"message": message, "tree": t["sha"], "parents": [head]})
            try:
                self.req("PATCH", f"/git/refs/heads/{self.branch}", {"sha": nc["sha"], "force": False})
                self.etag = None
                return nc["sha"]
            except urllib.error.HTTPError as e:
                if e.code == 422 and attempt < 4:   # branch moved under us -> rebuild on the new head
                    time.sleep(1 + attempt)
                    continue
                raise


# ------------------------------------------------------------------ FPP access
def http(method, url, body=None, timeout=15, raw=False):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        out = resp.read()
    if raw:
        return out
    try:
        return json.loads(out or b"null")
    except ValueError:
        return out.decode(errors="replace")


def fppd(cfg, method, path, body=None):
    """fppd API: direct to :32322 first, Apache /api as fallback."""
    errs = []
    for base in (cfg["fppd_url"].rstrip("/"), cfg["fpp_url"].rstrip("/")):
        try:
            return http(method, base + path, body)
        except Exception as e:  # noqa: BLE001 - report both attempts
            errs.append(f"{base}: {e}")
    raise CommandError("; ".join(errs))


# ------------------------------------------------------------------ commands
def c_ping(cfg, gh, args):
    return {"pong": True, "mailbox_version": VERSION, "time": now()}


def c_status(cfg, gh, args):
    out = {"mailbox_version": VERSION, "time": now()}
    try:
        st = fppd(cfg, "GET", "/api/fppd/status")
        keep = ("fppd", "status_name", "mode_name", "current_playlist", "current_sequence", "current_song",
                "seconds_played", "seconds_remaining", "time", "uptime", "scheduler", "volume", "warnings")
        out["fppd"] = {k: st.get(k) for k in keep if isinstance(st, dict) and k in st}
    except CommandError as e:
        out["fppd"] = f"unreachable: {e}"
    try:
        out["fpp_version"] = http("GET", cfg["fpp_url"].rstrip("/") + "/api/fppd/version")
    except Exception as e:  # noqa: BLE001
        out["fpp_version"] = f"unavailable: {e}"
    out["plugins"] = {p: plugin_head(p) for p in cfg["allowed_plugins"]}
    du = shutil.disk_usage(MEDIA)
    out["media_free_gb"] = round(du.free / 1e9, 2)
    try:
        with open("/proc/uptime") as f:
            out["system_uptime_h"] = round(float(f.read().split()[0]) / 3600, 1)
    except OSError:
        pass
    return out


def c_log_tail(cfg, gh, args):
    name = args.get("log", "fppd")
    lines = max(1, min(int(args.get("lines", 100)), 2000))
    grep = args.get("grep")
    if name.startswith("journal:"):
        unit = name.split(":", 1)[1]
        if unit not in set(cfg["allowed_services"]) | {"fpp-mailbox", "fppd"}:
            raise CommandError(f"journal for '{unit}' not allowed")
        rc, text = run(["journalctl", "-u", unit, "-n", str(lines), "--no-pager"])
        text_lines = text.splitlines()
    else:
        path = LOGS.get(name)
        if not path:
            raise CommandError(f"unknown log '{name}'. Known: {sorted(LOGS)} or journal:<service>")
        if not os.path.exists(path):
            raise CommandError(f"{path} does not exist")
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 4_000_000))
            text_lines = f.read().decode(errors="replace").splitlines()
    if grep:
        text_lines = [l for l in text_lines if grep.lower() in l.lower()]
    return {"log": name, "lines": clip("\n".join(text_lines[-lines:]))}


def c_api_get(cfg, gh, args):
    path = args.get("path", "")
    if not path.startswith("/api/") or ".." in path:
        raise CommandError("path must start with /api/")
    body = http("GET", cfg["fpp_url"].rstrip("/") + path, timeout=20)
    if isinstance(body, str):
        body = clip(body)
    return {"path": path, "body": body}


def c_fpp_command(cfg, gh, args):
    command = args.get("command", "")
    if command not in cfg["allowed_fpp_commands"]:
        raise CommandError(f"FPP command '{command}' not in allowed_fpp_commands")
    cargs = [str(a) for a in args.get("args", [])]
    return {"command": command, "args": cargs,
            "response": fppd(cfg, "POST", "/api/command", {"command": command, "args": cargs})}


def c_fppd_restart(cfg, gh, args):
    return {"response": http("GET", cfg["fpp_url"].rstrip("/") + "/api/system/fppd/restart", timeout=30)}


def c_service_restart(cfg, gh, args):
    svc = args.get("service", "")
    if svc not in cfg["allowed_services"]:
        raise CommandError(f"service '{svc}' not in allowed_services")
    rc, text = run(["systemctl", "--no-block", "restart", svc])
    if rc:
        raise CommandError(text or f"systemctl exit {rc}")
    time.sleep(3)
    _, active = run(["systemctl", "is-active", svc])
    return {"service": svc, "state_after_3s": active}


def plugin_path(name):
    if name not in load_cfg()["allowed_plugins"] or not NAME_RE.match(name):
        raise CommandError(f"plugin '{name}' not in allowed_plugins")
    d = os.path.join(PLUGIN_DIR, name)
    if not os.path.isdir(os.path.join(d, ".git")):
        raise CommandError(f"{d} is not a git checkout")
    return d


def git(d, *a, timeout=120):
    """git as the owner of the plugin checkout (fpp on a normal install), so files keep their owner."""
    try:
        import pwd
        owner = pwd.getpwuid(os.stat(d).st_uid).pw_name
    except (KeyError, OSError):
        owner = None
    return run(["git", "-c", f"safe.directory={d}", "-C", d] + list(a), timeout=timeout, as_user=owner)


def plugin_head(name):
    try:
        d = plugin_path(name)
    except CommandError as e:
        return str(e)
    _, head = git(d, "rev-parse", "--short", "HEAD")
    _, desc = git(d, "describe", "--tags", "--always", "--dirty")
    _, subj = git(d, "log", "-1", "--format=%cd %s", "--date=format:%Y-%m-%d %H:%M")
    return {"head": head, "describe": desc, "last_commit": subj}


def reinstall(d):
    """Same as FPP's plugin manager after an update: run fpp_install.sh (it returns at once)."""
    script = os.path.join(d, "scripts", "fpp_install.sh")
    if os.path.exists(script):
        rc, text = run(["/bin/bash", script], timeout=60)
        return f"fpp_install.sh exit {rc}" + (f": {text[-500:]}" if text else "")
    return "no scripts/fpp_install.sh"


def c_plugin_info(cfg, gh, args):
    name = args.get("plugin", "")
    d = plugin_path(name)
    _, recent = git(d, "log", "-8", "--format=%h %cd %s", "--date=format:%m-%d %H:%M")
    return {"plugin": name, **plugin_head(name), "recent": recent.splitlines(),
            "rollback_to": load_json(ROLLBACK_FILE, {}).get(name)}


def repair_git_owner(d):
    """FPP's own Plugin Manager runs git as root, which leaves root-owned files in .git (FETCH_HEAD,
    objects...) and then 'git fetch' as the checkout's owner fails with Permission denied. As root, give
    anything in the plugin's .git back to the checkout's owner. Returns how many paths were fixed."""
    if os.geteuid() != 0:
        return 0
    st = os.stat(d)
    fixed = 0
    for root, dirs, files in os.walk(os.path.join(d, ".git")):
        for p in [root] + [os.path.join(root, f) for f in files]:
            try:
                ls = os.lstat(p)
                if ls.st_uid != st.st_uid or ls.st_gid != st.st_gid:
                    os.lchown(p, st.st_uid, st.st_gid)
                    fixed += 1
            except OSError:
                pass
    if fixed:
        log(f"repaired ownership of {fixed} path(s) in {d}/.git")
    return fixed


def c_plugin_update(cfg, gh, args):
    """Move a plugin to an exact, named release: a git tag, or a commit (7-40 hex) that is already on
    origin's branch. Never 'whatever is latest'."""
    name, tag, commit = args.get("plugin", ""), args.get("tag", ""), args.get("commit", "")
    if tag and not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,60}$", tag):
        raise CommandError("invalid tag")
    if commit and not re.match(r"^[0-9a-fA-F]{7,40}$", commit):
        raise CommandError("commit must be 7-40 hex characters")
    if bool(tag) == bool(commit):
        raise CommandError("give exactly one of tag or commit")
    d = plugin_path(name)
    repaired = repair_git_owner(d)
    rc, out = git(d, "fetch", "--force", "--tags", "origin")
    if rc:
        raise CommandError(f"git fetch failed: {out}")
    if tag:
        rc, target = git(d, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
        if rc:
            raise CommandError(f"tag {tag} not found on origin")
    else:
        rc, target = git(d, "rev-parse", "--verify", f"{commit}^{{commit}}")
        if rc:
            raise CommandError(f"commit {commit} not found after fetching origin")
        _, branch = git(d, "rev-parse", "--abbrev-ref", "origin/HEAD")
        branch = branch if branch.startswith("origin/") and " " not in branch else "origin/main"
        rc, _ = git(d, "merge-base", "--is-ancestor", target, branch)
        if rc:
            raise CommandError(f"commit {commit} is not on {branch} (push it to the branch first)")
        tag = commit[:12]
    _, before = git(d, "rev-parse", "HEAD")
    if before == target:
        return {"plugin": name, "tag": tag, "changed": False, "head": target[:7]}
    rc, out = git(d, "reset", "--hard", target)
    if rc:
        raise CommandError(f"git reset failed: {out}")
    rb = load_json(ROLLBACK_FILE, {})
    rb[name] = before
    save_json(ROLLBACK_FILE, rb)
    log(f"plugin_update {name}: {before[:7]} -> {tag} ({target[:7]})")
    return {"plugin": name, "tag": tag, "changed": True, "from": before[:7], "to": target[:7],
            "install": reinstall(d), "repaired_git_files": repaired}


def c_plugin_rollback(cfg, gh, args):
    name = args.get("plugin", "")
    d = plugin_path(name)
    rb = load_json(ROLLBACK_FILE, {})
    prev = rb.get(name)
    if not prev:
        raise CommandError("no previous version recorded for this plugin")
    _, before = git(d, "rev-parse", "HEAD")
    repair_git_owner(d)
    rc, out = git(d, "reset", "--hard", prev)
    if rc:
        raise CommandError(f"git reset failed: {out}")
    rb[name] = before                  # a second rollback undoes the first
    save_json(ROLLBACK_FILE, rb)
    log(f"plugin_rollback {name}: {before[:7]} -> {prev[:7]}")
    return {"plugin": name, "from": before[:7], "to": prev[:7], "install": reinstall(d)}


def c_put_file(cfg, gh, args):
    kind, name, src = args.get("kind", ""), args.get("name", ""), args.get("src", "")
    if kind not in PUT_KINDS:
        raise CommandError(f"kind must be one of {PUT_KINDS}")
    if not NAME_RE.match(name) or "/" in name or ".." in name:
        raise CommandError("bad file name")
    if not src.startswith("files/") or ".." in src:
        raise CommandError("src must be a path under files/ in the ops repo")
    sha, size = gh.file_sha(src)
    if size > MAX_FILE:
        raise CommandError("file over 100 MB")
    data = gh.blob(sha)
    digest = hashlib.sha256(data).hexdigest()
    if args.get("sha256") and args["sha256"].lower() != digest:
        raise CommandError(f"sha256 mismatch (got {digest})")
    dest_dir = os.path.join(MEDIA, kind)
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, name)
    existed = os.path.exists(dest)
    tmp = dest + ".mailbox-tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    if os.geteuid() == 0:
        try:
            shutil.chown(tmp, "fpp", "fpp")
        except (LookupError, OSError):
            pass
    os.replace(tmp, dest)
    return {"written": dest, "bytes": len(data), "sha256": digest, "replaced": existed}


def c_house_scores_test(cfg, gh, args):
    kind = "takeover" if args.get("kind") == "takeover" else "touchdown"
    req = os.path.join(MEDIA, "config", "house-scores-test.request")
    if os.path.exists(req):
        raise CommandError("a house-scores test is already queued")
    with open(req, "w") as f:
        json.dump({"kind": kind, "t": int(time.time())}, f)
    return {"queued": kind, "note": "plays after the current song; check log_tail house-scores"}


COMMANDS = {
    "ping": c_ping, "status": c_status, "log_tail": c_log_tail, "api_get": c_api_get,
    "fpp_command": c_fpp_command, "fppd_restart": c_fppd_restart, "service_restart": c_service_restart,
    "plugin_info": c_plugin_info, "plugin_update": c_plugin_update, "plugin_rollback": c_plugin_rollback,
    "put_file": c_put_file, "house_scores_test": c_house_scores_test,
}


# ------------------------------------------------------------------ main loop
def handle(cfg, gh, item, state, status):
    name = item["name"]
    cid = name[:-5]
    result = {"id": cid, "ok": False, "received": now(), "mailbox_version": VERSION}
    done = state.setdefault("done", {})
    if cid in done:                                   # ran before but the commit failed: just re-commit
        result = done[cid]
    elif not ID_RE.match(cid):
        result["error"] = "bad id (file name)"
    else:
        try:
            cmd = json.loads(gh.blob(item["sha"]))
            result["cmd"] = cmd.get("cmd")
            fn = COMMANDS.get(cmd.get("cmd"))
            if not fn:
                raise CommandError(f"unknown command '{cmd.get('cmd')}'. Known: {sorted(COMMANDS)}")
            log(f"run {cid}: {cmd.get('cmd')} {json.dumps(cmd.get('args', {}))[:200]}")
            result["result"] = fn(cfg, gh, cmd.get("args") or {})
            result["ok"] = True
        except CommandError as e:
            result["error"] = str(e)
        except Exception as e:  # noqa: BLE001 - every failure goes back to Claude
            result["error"] = f"{type(e).__name__}: {e}"
            result["trace"] = traceback.format_exc()[-3000:]
        result["finished"] = now()
        done[cid] = result
        save_json(STATE_FILE, state)
    log(f"{'ok ' if result['ok'] else 'ERR'} {cid}" + ("" if result["ok"] else f": {result.get('error')}"))
    gh.commit(f"mailbox: {'ok' if result['ok'] else 'error'} {cid}",
              put={f"outbox/{cid}.json": json.dumps(result, indent=1) + "\n"}, delete=[f"inbox/{name}"])
    done.pop(cid, None)
    keep = state.setdefault("recent", [])
    keep.append({"id": cid, "ok": result["ok"], "at": result.get("finished", now()), "cmd": result.get("cmd")})
    state["recent"] = keep[-20:]
    save_json(STATE_FILE, state)
    status["last_command"] = f"{cid} ({'ok' if result['ok'] else 'error'})"


def write_status(status):
    try:
        save_json(STATUS_FILE, status)
    except OSError:
        pass


def main():
    lock = open("/tmp/fpp-mailbox.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another fpp-mailbox is running")
        return
    log(f"fpp-mailbox {VERSION} starting")
    status = {"version": VERSION, "started": now(), "polls": 0, "last_poll": "", "last_error": "",
              "last_command": "", "repo": ""}
    gh = None
    gh_key = None
    once = "--once" in sys.argv
    while True:
        cfg = load_cfg()
        token = read_token()
        status["repo"] = cfg["repo"]
        if not cfg["repo"] or not token:
            status["last_error"] = "not set up: enter the ops repo and token on the FPP Mailbox page"
            write_status(status)
            if once:
                return
            time.sleep(30)
            continue
        if gh_key != (cfg["repo"], cfg["branch"], cfg["github_api"], token):
            gh = GitHub(cfg, token)
            gh_key = (cfg["repo"], cfg["branch"], cfg["github_api"], token)
        try:
            items = gh.inbox()
            status["polls"] += 1
            status["last_poll"] = now()
            state = load_json(STATE_FILE, {})
            for item in items or []:
                handle(cfg, gh, item, state, status)
            status["last_error"] = ""
        except urllib.error.HTTPError as e:
            msg = f"GitHub HTTP {e.code} at {now()}"
            if e.code in (401, 403):
                msg += " - token wrong/expired or lacks Contents read+write on the ops repo"
            status["last_error"] = msg
            log(msg)
        except Exception as e:  # noqa: BLE001 - keep the service alive
            status["last_error"] = f"{type(e).__name__}: {e} at {now()}"
            log(status["last_error"])
        write_status(status)
        if once:
            return
        time.sleep(max(5, int(cfg.get("poll_sec", 20))))


if __name__ == "__main__":
    main()
