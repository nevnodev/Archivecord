"""Stand-ins for Google and Discord, close enough to exercise the real HTTP code."""
import json
import re
from contextlib import asynccontextmanager

from aiohttp import web

from archiver.crawl import SourceError
from archiver.drive import FOLDER, SCOPE


class FakeGoogle:
    def __init__(self):
        self.files, self.sessions, self.n = {}, {}, 0
        self.calls, self.fail_from, self.hiccups, self.sign_in = 0, None, set(), ["pending", "ok"]
        self.bad_client, self.bad_secret = None, False
        self.full, self.revoked, self.keep_content = False, False, True

    def app(self):
        app = web.Application(client_max_size=64 * 2**20)
        app.router.add_post("/device/code", self.device)
        app.router.add_post("/token", self.token)
        app.router.add_route("*", "/{tail:.*}", self.drive)
        return app

    async def device(self, request):
        if self.bad_client:
            return web.json_response({"error": "invalid_client", "error_description": self.bad_client}, status=401)
        return web.json_response({"device_code": "D", "user_code": "ABCD-EFGH", "verification_url": "https://www.google.com/device",
                                  "expires_in": 1800, "interval": 0.01})

    async def token(self, request):
        form = await request.post()
        if self.bad_secret:
            return web.json_response({"error": "invalid_client"}, status=401)
        if form["grant_type"] == "refresh_token":
            return web.json_response({"error": "invalid_grant"}, status=400) if self.revoked else web.json_response({"access_token": "A", "expires_in": 3600})
        step = self.sign_in.pop(0)
        if step == "pending":
            return web.json_response({"error": "authorization_pending"}, status=428)
        if step == "denied":
            return web.json_response({"error": "access_denied"}, status=403)
        return web.json_response({"refresh_token": "R", "scope": SCOPE if step == "ok" else "openid"})

    def error(self, status, reason):
        return web.json_response({"error": {"errors": [{"reason": reason}]}}, status=status)

    def add(self, meta, data=b"", size=None):
        self.n += 1
        self.files[f"f{self.n}"] = {"label": meta.get("appProperties", {}).get("archiver"), "name": meta["name"], "parents": meta.get("parents", []), "mime": meta.get("mimeType"),
                                    "data": data, "size": len(data) if size is None else size, "trashed": False}
        return web.json_response({"id": f"f{self.n}"})

    async def drive(self, request):
        self.calls += 1
        body = await request.read()
        if self.fail_from and self.calls >= self.fail_from:
            return self.error(400, "crash")
        if self.calls in self.hiccups:
            return self.error(503, "backendError")
        path, q = request.path, request.query
        if "/revisions" in path:
            _, _, _, _, file_id, _, *old = path.split("/")
            versions = self.files[file_id].setdefault("versions", [])
            if request.method == "DELETE":
                versions[:] = [v for v in versions if v[0] != old[0]]
                return web.Response(status=204)
            return web.json_response({"revisions": [{"id": v[0]} for v in versions] + [{"id": "head"}]})
        if request.method == "DELETE":
            return web.Response(status=204) if self.files.pop(path.rsplit("/", 1)[1], None) else self.error(404, "notFound")
        if path.startswith("/session/"):
            return self.session(path[9:], request, body)
        assert request.headers["Authorization"] == "Bearer A"
        if self.full and request.method != "GET":
            return self.error(403, "storageQuotaExceeded")
        file_id = path.rsplit("/", 1)[1]
        if request.method == "GET" and file_id == "files":
            label = re.search(r"value='([^']+)'", q["q"])
            if label:
                return web.json_response({"files": [{"id": i} for i, f in self.files.items() if f["label"] == label[1] and not self.gone(i)]})
            parent = re.search(r"'(\w+)' in parents", q["q"])[1]
            name = re.search(r"and name = '((?:\\.|[^'\\])*)'", q["q"])
            name = re.sub(r"\\(.)", r"\1", name[1]) if name else None
            return web.json_response({"files": [{"id": i, "name": f["name"]} for i, f in self.files.items()
                                                if parent in f["parents"] and not f["trashed"] and name in (None, f["name"])]})
        if request.method == "GET":
            f = self.files.get(file_id)
            if not f:
                return self.error(404, "notFound")
            return web.Response(body=f["data"]) if q.get("alt") == "media" else web.json_response({"id": file_id, "trashed": self.gone(file_id), "parents": f["parents"]})
        if request.method == "PATCH" and path.startswith("/drive/"):
            f = self.files[file_id]
            f["label"] = json.loads(body).get("appProperties", {}).get("archiver", f["label"])
            if "addParents" in q:
                f["parents"] = [p for p in f["parents"] if p != q.get("removeParents")] + [q["addParents"]]
            return web.json_response({"id": file_id})
        if request.method == "PATCH":
            self.files[file_id].setdefault("versions", []).append((str(self.calls), self.files[file_id]["data"]))
            self.files[file_id].update(data=body, size=len(body))
            return web.json_response({"id": file_id})
        if q.get("uploadType") == "multipart":
            mark = request.headers["Content-Type"].split("boundary=")[1].encode()
            _, meta, content, _ = body.split(b"--" + mark)
            return self.add(json.loads(meta.split(b"\r\n\r\n", 1)[1]), content.split(b"\r\n\r\n", 1)[1][:-2])
        if q.get("uploadType") == "resumable":
            self.sessions[str(self.calls)] = {"meta": json.loads(body), "size": int(request.headers["X-Upload-Content-Length"]), "data": bytearray(), "got": 0}
            return web.Response(headers={"Location": f"http://{request.host}/session/{self.calls}"})
        return self.add(json.loads(body))

    def gone(self, file_id):
        """A file is also in the bin when a folder above it is."""
        f = self.files[file_id]
        return f["trashed"] or any(p in self.files and self.gone(p) for p in f["parents"])

    def session(self, key, request, body):
        s = self.sessions[key]
        span = re.fullmatch(r"bytes (?:(\d+)-(\d+)|\*)/(\d+)", request.headers["Content-Range"])
        if span[1]:
            assert int(span[1]) == s["got"] and int(span[2]) - int(span[1]) + 1 == len(body)
            assert int(span[2]) + 1 == s["size"] or len(body) % (256 * 1024) == 0
            s["got"] += len(body)
            if self.keep_content:
                s["data"] += body
        if s["got"] == s["size"]:
            return self.add(s["meta"], bytes(s["data"]), s["size"])
        return web.Response(status=308, headers={"Range": f"bytes=0-{s['got'] - 1}"} if s["got"] else {})

    def tree(self, parent):
        """The folder as someone would have it after downloading: {path: contents}."""
        out = {}
        for i, f in self.files.items():
            if parent in f["parents"] and not f["trashed"]:
                items = {f["name"] + "/" + k: v for k, v in self.tree(i).items()} if f["mime"] == FOLDER else {f["name"]: f["data"]}
                assert not items.keys() & out.keys(), "two files with one name"
                out.update(items)
        return out


class FakeSource:
    def __init__(self, messages, files):
        self.all, self.files, self.asked, self.compared = messages, files, [], []

    async def messages(self, after):
        for m in self.all:
            if int(m["id"]) > after:
                yield json.loads(json.dumps(m))

    @asynccontextmanager
    async def open(self, url):
        data = self.files.get(url)
        if data is None:
            raise SourceError("Discord answered with error 404")

        async def pieces():
            for i in range(0, len(data), 100_000):
                yield data[i:i + 100_000]
        yield len(data), pieces(), "image/png" if "pic" in url else "video/mp4" if "clip" in url else "text/plain"

    async def between(self, first, last):
        self.compared.append((first, last))
        for m in self.all:
            if first <= int(m["id"]) <= last:
                yield json.loads(json.dumps(m))

    async def previews(self, first, last):
        self.asked.append((first, last))
        return {m["id"]: json.loads(json.dumps(m["embeds"])) for m in self.all if first <= int(m["id"]) <= last and m.get("embeds")}


def msg(i, time, text="hello", **extra):
    return {"id": str(i), "time": time + "+00:00", "author": {"id": "1", "name": "Ann <b>", "bot": False}, "text": text, "attachments": [], **extra}


def att(i, name, **extra):
    return {"id": str(i), "name": name, "size": 5, "type": "image/png", "description": None, "url": f"u{i}", **extra}
