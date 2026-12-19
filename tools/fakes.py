"""In-memory fake of the GitHub endpoints the mailbox uses, plus a fake fppd. For local tests only."""
import base64, hashlib, json, re, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Repo:
    def __init__(self):
        self.blobs, self.trees, self.commits = {}, {}, {}
        self.lock = threading.Lock()
        root = self._tree({})
        self.head = self._commit(root, [], "init")
        self.requests = 0

    def _h(self, data):
        return hashlib.sha1(data).hexdigest()

    def blob(self, data):
        s = self._h(b"blob" + data)
        self.blobs[s] = data
        return s

    def _tree(self, files):
        s = self._h(json.dumps(sorted(files.items())).encode() + b"tree")
        self.trees[s] = dict(files)
        return s

    def _commit(self, tree, parents, msg):
        s = self._h(f"{tree}{parents}{msg}{len(self.commits)}".encode())
        self.commits[s] = {"tree": tree, "parents": parents, "message": msg}
        return s

    def files(self):
        return self.trees[self.commits[self.head]["tree"]]

    def push(self, put=None, delete=(), msg="claude"):  # what Claude's git push does
        with self.lock:
            f = dict(self.files())
            for p, data in (put or {}).items():
                f[p] = self.blob(data if isinstance(data, bytes) else data.encode())
            for p in delete:
                f.pop(p, None)
            self.head = self._commit(self._tree(f), [self.head], msg)

    def read(self, path):
        return self.blobs[self.files()[path]]


def make_github(repo, token="t0k"):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, obj=None, headers=None):
            body = json.dumps(obj).encode() if obj is not None else b""
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def body(self):
            n = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(n)) if n else None

        def auth(self):
            repo.requests += 1
            if self.headers.get("Authorization") != f"Bearer {token}":
                self.send(401, {"message": "Bad credentials"})
                return False
            return True

        def do_GET(self):
            if not self.auth():
                return
            p = self.path.split("?")[0]
            m = re.match(r"^/repos/o/ops/contents/(.+)$", p)
            if m:
                path = m.group(1)
                f = repo.files()
                if path in f:
                    return self.send(200, {"type": "file", "sha": f[path], "size": len(repo.blobs[f[path]])})
                kids = [k for k in f if k.startswith(path + "/") and "/" not in k[len(path) + 1:]]
                if not kids:
                    return self.send(404, {"message": "Not Found"})
                items = [{"type": "file", "name": k.split("/")[-1], "path": k, "sha": f[k]} for k in kids]
                etag = '"' + hashlib.md5(json.dumps(items, sort_keys=True).encode()).hexdigest() + '"'
                if self.headers.get("If-None-Match") == etag:
                    return self.send(304)
                return self.send(200, items, {"ETag": etag})
            m = re.match(r"^/repos/o/ops/git/blobs/(\w+)$", p)
            if m:
                return self.send(200, {"content": base64.b64encode(repo.blobs[m.group(1)]).decode(), "encoding": "base64"})
            if p == "/repos/o/ops/git/ref/heads/main":
                return self.send(200, {"object": {"sha": repo.head}})
            m = re.match(r"^/repos/o/ops/git/commits/(\w+)$", p)
            if m:
                return self.send(200, {"sha": m.group(1), "tree": {"sha": repo.commits[m.group(1)]["tree"]}})
            self.send(404, {"message": "Not Found"})

        def do_POST(self):
            if not self.auth():
                return
            b = self.body()
            with repo.lock:
                if self.path == "/repos/o/ops/git/trees":
                    f = dict(repo.trees[b["base_tree"]])
                    for e in b["tree"]:
                        if e.get("sha", "x") is None:
                            f.pop(e["path"], None)
                        elif "content" in e:
                            f[e["path"]] = repo.blob(e["content"].encode())
                    return self.send(201, {"sha": repo._tree(f)})
                if self.path == "/repos/o/ops/git/commits":
                    return self.send(201, {"sha": repo._commit(b["tree"], b["parents"], b["message"])})
            self.send(404, {})

        def do_PATCH(self):
            if not self.auth():
                return
            b = self.body()
            with repo.lock:
                if self.path == "/repos/o/ops/git/refs/heads/main":
                    if repo.head not in repo.commits[b["sha"]]["parents"]:
                        return self.send(422, {"message": "Update is not a fast forward"})
                    repo.head = b["sha"]
                    return self.send(200, {"object": {"sha": repo.head}})
            self.send(404, {})
    return H


def make_fpp(calls):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, obj):
            body = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            calls.append(("GET", self.path))
            if self.path == "/api/fppd/status":
                return self.send({"fppd": "running", "status_name": "playing", "current_playlist": {"playlist": "Main Show"},
                                  "current_sequence": "Jingle.fseq", "uptime": "1h", "extra": "dropped"})
            if self.path == "/api/fppd/version":
                return self.send({"version": "8.5.1"})
            if self.path == "/api/playlists":
                return self.send(["Main Show", "Sports - break"])
            self.send({"ok": True, "path": self.path})

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            calls.append(("POST", self.path, json.loads(self.rfile.read(n))))
            self.send({"Status": "OK"})
    return H


def serve(handler):
    s = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s
