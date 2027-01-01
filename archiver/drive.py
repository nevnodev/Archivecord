"""A small Google Drive client. It streams, so no file is ever written to local disk."""
import asyncio
import json
import time
import uuid

import aiohttp

SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER = "application/vnd.google-apps.folder"
CHUNK = 8 * 1024 * 1024  # Google requires a multiple of 256 KB.
TRIES = 6


class DriveError(Exception):
    """The message is written for the owner to read."""


class DriveDisconnected(DriveError):
    pass


class DriveFull(DriveError):
    pass


class NotFound(DriveError):
    pass


class SignInFailed(DriveError):
    pass


ID_END = ".apps.googleusercontent.com"
FIX_ID = ("The bot's Google client ID is wrong. Whoever runs the bot needs to correct the GOOGLE_CLIENT_ID line in its "
          "settings file, then restart the bot.")
FIX_SECRET = ("The bot's Google client ID was accepted, but its client secret was not. Whoever runs the bot needs to correct the "
              "GOOGLE_CLIENT_SECRET line in its settings file, then restart the bot. The secret must belong to the same client as the ID.")
FIX_TYPE = ("The bot's Google client is the wrong type. Whoever runs the bot needs to make a new client of the type "
            "TVs and Limited Input devices, put its ID and secret in the settings file, then restart the bot.")


def quoted(text):
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


class Google:
    """Addresses are parameters so tests can point them at a stand-in server."""

    def __init__(self, http, client_id, client_secret, api="https://www.googleapis.com", auth="https://oauth2.googleapis.com"):
        self.http, self.client_id, self.client_secret = http, client_id, client_secret
        self.api, self.auth = api, auth

    async def _post(self, path, **data):
        try:
            async with self.http.post(self.auth + path, data={"client_id": self.client_id, **data}) as r:
                return r.status, await r.json(content_type=None) or {}
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return 0, {}

    async def _ask_for_token(self, started):
        return await self._post("/token", client_secret=self.client_secret, device_code=started["device_code"],
                                grant_type="urn:ietf:params:oauth:grant-type:device_code")

    async def start_sign_in(self):
        """Asks Google for a code, and tests the client ID and secret so that a code is only shown if it can work."""
        if ID_END in self.client_secret:
            raise SignInFailed("GOOGLE_CLIENT_SECRET holds a client ID instead of a secret. " + FIX_SECRET.partition(". ")[2])
        if not self.client_id.endswith(ID_END) or self.client_id.count(ID_END) > 1:
            raise SignInFailed(f"{FIX_ID} It should end with {ID_END}, once.")
        status, started = await self._post("/device/code", scope=SCOPE)
        if status == 0 or status >= 500:
            raise SignInFailed("Google is not answering. Try again later.")
        if status != 200:
            if "client type" in str(started.get("error_description", "")).lower():
                raise SignInFailed(FIX_TYPE)
            if started.get("error") == "invalid_client":
                raise SignInFailed(FIX_ID)
            raise SignInFailed(f"Google did not start the sign-in. Its reason: {started.get('error', status)}.")
        # Nobody has typed the code yet, so a good ID and secret get "authorization_pending" here.
        status, body = await self._ask_for_token(started)
        self._check_client(body)
        return started

    @staticmethod
    def _check_client(body):
        if body.get("error") in ("invalid_client", "unauthorized_client"):
            raise SignInFailed(FIX_SECRET)

    async def wait_for_sign_in(self, started, seconds):
        """Returns the lasting token, or raises SignInFailed."""
        interval = started.get("interval", 5)
        end = time.monotonic() + min(seconds, started["expires_in"])
        while time.monotonic() + interval < end:
            await asyncio.sleep(interval)
            status, body = await self._ask_for_token(started)
            if status == 0 or status >= 500:
                continue
            if status == 200:
                if SCOPE not in body.get("scope", "").split():
                    raise SignInFailed("Google Drive access was not ticked on Google's page, so nothing was connected.")
                return body["refresh_token"]
            self._check_client(body)
            error = body.get("error")
            if error == "slow_down":
                interval += 5
            elif error == "access_denied":
                raise SignInFailed("The request was refused on Google's page.")
            elif error != "authorization_pending":
                raise SignInFailed(f"Google stopped the sign-in. Its reason: {error}.")
        raise SignInFailed("The code was not used in time.")


class Drive:
    def __init__(self, google, refresh_token):
        self.google, self.refresh_token = google, refresh_token
        self.token, self.token_ends = None, 0
        self.made = {}  # {folder: {name: id}} for folders made in this run, whose contents need no asking.

    async def _headers(self):
        if time.monotonic() > self.token_ends:
            g = self.google
            for attempt in range(TRIES):
                try:
                    async with g.http.post(g.auth + "/token", data={
                        "client_id": g.client_id, "client_secret": g.client_secret,
                        "refresh_token": self.refresh_token, "grant_type": "refresh_token",
                    }) as r:
                        body = await r.json(content_type=None)
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                    await asyncio.sleep(2 ** attempt)
                    continue
                if r.status == 200:
                    break
                if body and body.get("error") == "invalid_grant":
                    raise DriveDisconnected("Google Drive is no longer connected. Run /archive connect again.")
                if body:
                    g._check_client(body)
                await asyncio.sleep(2 ** attempt)
            else:
                raise DriveError("Google would not renew the sign-in. Try again later.")
            self.token = body["access_token"]
            self.token_ends = time.monotonic() + body.get("expires_in", 3600) - 120
        return {"Authorization": "Bearer " + self.token}

    async def _call(self, method, url, headers=None, ok=(200, 204), raw=False, **kwargs):
        """One request, retried when Google is busy. Returns (status, headers, body)."""
        if url.startswith("/"):
            url = self.google.api + url
        for attempt in range(TRIES):
            wait = 2 ** attempt
            try:
                async with self.google.http.request(method, url, headers={**(await self._headers()), **(headers or {})}, **kwargs) as r:
                    data = await r.read()
                    if r.status in ok:
                        return r.status, r.headers, data if raw else (json.loads(data) if data else {})
            except (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, asyncio.TimeoutError):
                await asyncio.sleep(wait)
                continue
            reason = self._reason(data)
            if r.status == 401:
                self.token_ends = 0
            elif r.status == 404:
                raise NotFound("A file or folder of the archive is missing from Google Drive.")
            elif reason == "storageQuotaExceeded":
                raise DriveFull("Google Drive is full, so the archive has stopped. Free some space, then run it again.")
            elif not (r.status == 429 or r.status >= 500 or "ateLimitExceeded" in reason):
                raise DriveError(f"Google Drive refused a request. Its reason: {reason or r.status}.")
            await asyncio.sleep(wait)
        raise DriveError("Google Drive is not answering. Try again later.")

    @staticmethod
    def _reason(data):
        try:
            return json.loads(data)["error"]["errors"][0]["reason"]
        except (ValueError, KeyError, IndexError, TypeError):
            return ""

    async def exists(self, file_id):
        try:
            _, _, body = await self._call("GET", f"/drive/v3/files/{file_id}", params={"fields": "id,trashed"})
        except NotFound:
            return False
        return not body.get("trashed")

    async def list(self, parent, name=None):
        """Returns {name: id} for the files directly inside a folder."""
        if parent in self.made:
            return dict(self.made[parent])
        query = f"{quoted(parent)} in parents and trashed = false"
        if name is not None:
            query += f" and name = {quoted(name)}"
        found, page = {}, None
        while True:
            params = {"q": query, "fields": "nextPageToken,files(id,name)", "pageSize": "1000"}
            if page:
                params["pageToken"] = page
            _, _, body = await self._call("GET", "/drive/v3/files", params=params)
            for f in body.get("files", []):
                found.setdefault(f["name"], f["id"])
            page = body.get("nextPageToken")
            if not page:
                return found

    async def find(self, label):
        """Finds a file or folder by the hidden label the bot gave it, wherever it is and whatever it is called now."""
        query = f"appProperties has {{ key='archiver' and value={quoted(label)} }} and trashed = false"
        _, _, body = await self._call("GET", "/drive/v3/files", params={"q": query, "fields": "files(id)", "orderBy": "createdTime"})
        return body["files"][0]["id"] if body.get("files") else None

    async def label(self, file_id, label):
        await self._call("PATCH", f"/drive/v3/files/{file_id}", params={"fields": "id"}, json={"appProperties": {"archiver": label}})

    async def move(self, file_id, parent):
        _, _, body = await self._call("GET", f"/drive/v3/files/{file_id}", params={"fields": "parents"})
        old = [p for p in body.get("parents", []) if p != parent]
        await self._call("PATCH", f"/drive/v3/files/{file_id}", json={},
                         params={"fields": "id", "addParents": parent, **({"removeParents": ",".join(old)} if old else {})})

    async def folder(self, name, parent=None, label=None):
        """Finds or makes a folder. One with a label is found by that, never by its name."""
        found = await self.find(label) if label else (await self.list(parent, name)).get(name)
        if found:
            return found
        meta = {"name": name, "mimeType": FOLDER, **({"parents": [parent]} if parent else {}),
                **({"appProperties": {"archiver": label}} if label else {})}
        _, _, body = await self._call("POST", "/drive/v3/files", params={"fields": "id"}, json=meta)
        self.made[body["id"]] = {}
        self.made.get(parent, {})[name] = body["id"]
        return body["id"]

    async def read(self, file_id):
        _, _, data = await self._call("GET", f"/drive/v3/files/{file_id}", params={"alt": "media"}, raw=True)
        return data

    async def write(self, name, parent, data, mime, file_id=None, look=True):
        """Replaces a small file, or creates it. A file left by an interrupted run is reused, unless look is off."""
        if not file_id and look:
            file_id = (await self.list(parent, name)).get(name)
        if file_id:
            await self._call("PATCH", f"/upload/drive/v3/files/{file_id}", params={"uploadType": "media", "fields": "id"},
                             headers={"Content-Type": mime}, data=data)
            return file_id
        mark = uuid.uuid4().hex
        meta = json.dumps({"name": name, "parents": [parent]}).encode()
        body = (f"--{mark}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode() + meta
                + f"\r\n--{mark}\r\nContent-Type: {mime}\r\n\r\n".encode() + data + f"\r\n--{mark}--".encode())
        _, _, result = await self._call("POST", "/upload/drive/v3/files", params={"uploadType": "multipart", "fields": "id"},
                                        headers={"Content-Type": f"multipart/related; boundary={mark}"}, data=body)
        self.made.get(parent, {})[name] = result["id"]
        return result["id"]

    async def remove(self, file_id):
        """Erases a file for good, without the bin. One that is gone already is fine."""
        try:
            await self._call("DELETE", f"/drive/v3/files/{file_id}", raw=True)
        except NotFound:
            pass

    async def forget_versions(self, file_id):
        """Erases the older versions that Drive keeps of a file that was replaced. The newest stays."""
        found, page = [], None
        while True:
            params = {"fields": "nextPageToken,revisions(id)", "pageSize": "1000", **({"pageToken": page} if page else {})}
            _, _, body = await self._call("GET", f"/drive/v3/files/{file_id}/revisions", params=params)
            found += [r["id"] for r in body.get("revisions", [])]
            page = body.get("nextPageToken")
            if not page:
                break
        for old in found[:-1]:  # Google lists them oldest first.
            try:
                await self._call("DELETE", f"/drive/v3/files/{file_id}/revisions/{old}", raw=True)
            except NotFound:
                pass

    async def stream(self, name, parent, size, pieces, mime):
        """Copies a file of known size into Drive, holding one chunk in memory at a time."""
        self.made.pop(parent, None)  # Attachments are not tracked, to save memory.
        if size == 0:
            return await self.write(name, parent, b"", mime)
        _, headers, _ = await self._call(
            "POST", "/upload/drive/v3/files", params={"uploadType": "resumable", "fields": "id"},
            headers={"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)},
            json={"name": name, "parents": [parent]})
        session, start, buffer, result = headers["Location"], 0, bytearray(), None
        async for piece in pieces:
            buffer += piece
            if start + len(buffer) > size:
                raise IncompleteFile("More data arrived than Discord announced.")
            while len(buffer) >= CHUNK:
                result = await self._send(session, start, bytes(buffer[:CHUNK]), size)
                start += CHUNK
                del buffer[:CHUNK]
        if start + len(buffer) != size:
            raise IncompleteFile("Discord sent less data than it announced.")
        if buffer:
            result = await self._send(session, start, bytes(buffer), size)
        return result

    async def _send(self, session, start, chunk, size):
        """Returns the file ID after the last chunk, otherwise None."""
        end = start + len(chunk)
        position = start
        for attempt in range(TRIES):
            if position < start:
                raise DriveError("Google Drive lost part of an upload. Run the archive again.")
            if position < end:
                headers = {"Content-Range": f"bytes {position}-{end - 1}/{size}"}
                data = chunk[position - start:]
            else:
                headers, data = {"Content-Range": f"bytes */{size}"}, b""
            try:
                async with self.google.http.put(session, headers=headers, data=data) as r:
                    body = await r.read()
            except (aiohttp.ClientConnectionError, asyncio.TimeoutError):
                r = None
            if r is not None and r.status in (200, 201):
                return json.loads(body)["id"]
            if r is not None and r.status == 308:
                position = self._received(r.headers)
                if position >= end:
                    return None
                continue
            if r is not None and self._reason(body) == "storageQuotaExceeded":
                raise DriveFull("Google Drive is full, so the archive has stopped. Free some space, then run it again.")
            if r is not None and r.status < 500 and r.status != 429:
                raise DriveError(f"Google Drive refused an upload. Its reason: {self._reason(body) or r.status}.")
            await asyncio.sleep(2 ** attempt)
            # Ask how much arrived before sending anything again.
            try:
                async with self.google.http.put(session, headers={"Content-Range": f"bytes */{size}"}) as r:
                    body = await r.read()
                    if r.status in (200, 201):
                        return json.loads(body)["id"]
                    if r.status == 308:
                        position = self._received(r.headers)
                        if position >= end:
                            return None
            except (aiohttp.ClientConnectionError, asyncio.TimeoutError):
                pass
        raise DriveError("Google Drive is not accepting uploads. Try again later.")

    @staticmethod
    def _received(headers):
        return int(headers["Range"].rsplit("-", 1)[1]) + 1 if "Range" in headers else 0


class IncompleteFile(Exception):
    pass
