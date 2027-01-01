"""Copies new messages from one channel into the owner's Drive.

Drive holds the only record of what is saved. Each step can be repeated safely: the record is
written last, and files left behind by a run that was cut off are found by name and reused.
"""
import asyncio
import json
import logging
import re
import time

from bisect import bisect_right
from datetime import datetime, timezone

from . import render
from .drive import DriveDisconnected, DriveError, IncompleteFile

log = logging.getLogger(__name__)
PART_SIZE = 500
PAGE_SIZE = 200  # Messages on one page of all-messages.html.
KEEP_DAYS = 30  # Deleted messages are erased this long after the bot noticed.
RECENT_DAYS = 30  # Each run compares messages this new with Discord, rounded up to whole months,
FULL_DAYS = 27  # and everything once at least this many days have passed since the last time.
SETTLE = 30  # Seconds that Discord may need to add a link preview to a new message.
PICTURES = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp", "image/avif": "avif",
            "video/mp4": "mp4", "video/webm": "webm"}
# Names that a channel's folder cannot have: the archive's own folders, and those Windows refuses.
TAKEN = {"app", "data", "con", "prn", "aux", "nul", *(f"{n}{i}" for n in ("com", "lpt") for i in range(1, 10))}
HOME = "Discord archives"  # Holds the archive folder of every server that uses this Google account.


class ArchiveError(Exception):
    """The message is written for the owner to read."""


class SourceError(Exception):
    """One attachment could not be read from Discord. The run carries on without it."""


def safe_name(name, limit=80):
    name = re.sub(r'[<>:"/\\|?*#%\x00-\x1f\x7f]', "_", name).strip(" .") or "file"
    if len(name) > limit:
        stem, dot, ending = name.rpartition(".")
        name = stem[:limit - len(ending) - 1].rstrip(" .") + "." + ending if dot and len(ending) <= 10 else name[:limit]
    return name


def as_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def new_counts():
    return {"messages": 0, "files": 0, "failed": 0, "previews": 0, "changed": 0, "deleted": 0}


def clock():
    return time.time()


def moment(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")


def put(m, key, value):
    """Sets or clears one detail of a message. Returns True if that changed it."""
    if m.get(key) == value:
        return False
    if value is None:
        del m[key]
    else:
        m[key] = value
    return True


def without_media(embeds):
    return [{k: v for k, v in e.items() if k != "media"} for e in embeds]


async def starting_with(first, rest):
    yield first
    async for item in rest:
        yield item


class Archive:
    def __init__(self, drive, place, server_name, server_id, sources=lambda channel_id: None):
        """`place` is the server's saved settings. Only Drive folder and record IDs are added to it.
        `sources` finds the source of another channel, or None if it is gone."""
        self.sources = sources
        self.drive, self.place, self.server_name, self.server_id = drive, place, server_name, server_id
        self.record, self.listed = None, (None, {})

    async def open(self):
        """Reads the record from Drive, or starts a new archive. Returns True if the saved settings changed.

        Folders are known by ID, so moving or renaming them in Drive changes nothing. If the IDs are
        lost, hidden labels find the archive again.
        """
        ids = self.place.get("drive")
        if ids:
            if not await self.drive.exists(ids["root"]):
                raise ArchiveError("The archive folder has been removed from Google Drive. Restore it from Drive's bin, "
                                   "or run /archive connect to start a new archive.")
            if not await self.drive.exists(ids["record"]):
                raise ArchiveError("The archive's record file is missing from its Data folder. Restore it from Drive's bin.")
            self.record = json.loads(await self.drive.read(ids["record"]))
            return "home" not in ids and await self.move_home(ids)
        home = await self.drive.folder(HOME, label="home")
        root = await self.drive.folder("Discord archive - " + safe_name(self.server_name, 60), home, f"server {self.server_id}")
        data = await self.drive.folder("Data", root, f"data {self.server_id}")
        record = await self.drive.find(f"record {self.server_id}")
        if record:
            self.record = json.loads(await self.drive.read(record))
        else:
            self.record = {"version": 1, "server": self.server_name, "channels": {}}
            await self.drive.write("Read me first.txt", root, render.READ_ME.encode("utf-8-sig"), "text/plain")
            record = await self.drive.write("record.json", data, as_json(self.record), "application/json")
            await self.drive.label(record, f"record {self.server_id}")
        self.place["drive"] = {"home": home, "root": root, "data": data, "record": record}
        return True

    async def move_home(self, ids):
        """Moves an archive made before the shared folder existed into it, once. Nothing is saved again."""
        try:
            home = await self.drive.folder(HOME, label="home")
            for kind, key in (("server", "root"), ("data", "data"), ("record", "record")):
                await self.drive.label(ids[key], f"{kind} {self.server_id}")
            await self.drive.move(ids["root"], home)
        except DriveDisconnected:
            raise
        except DriveError as problem:
            log.warning("The archive folder could not be moved yet. %s", problem)  # Tried again on the next run.
            return False
        ids["home"] = home
        return True

    async def reload(self):
        """Goes back to what is in Drive, after a channel was given up halfway."""
        before, self.record = self.record["channels"], json.loads(await self.drive.read(self.place["drive"]["record"]))
        new = {i: {**c, "last": 0, "parts": []} for i, c in before.items() if i not in self.record["channels"]}
        if new:  # Their folders exist already, so no other channel may take the same name.
            self.record["channels"].update(new)
            await self.save_record()

    async def save_record(self):
        await self.drive.write("record.json", None, as_json(self.record), "application/json", self.place["drive"]["record"])

    async def channel(self, channel_id, name, about):
        """Finds the record of a channel or thread, or starts one. `about` has its kind, category, place and parent."""
        channels = self.record["channels"]
        if str(channel_id) not in channels:
            parent = channels.get(str(about.get("parent")))
            folder = safe_name(name, 30 if parent else 50)
            path = f"{parent['folder']}/threads/{folder}" if parent else folder
            if folder.lower() in TAKEN or any(c["folder"].lower() == path.lower() for c in channels.values()):
                folder, path = f"{folder} {channel_id}", f"{path} {channel_id}"
            ids = self.place["drive"]
            if parent and "threads_id" not in parent:
                parent["threads_id"] = await self.drive.folder("threads", parent["folder_id"])
            channels[str(channel_id)] = {
                "name": name, "folder": path, "last": 0, "parts": [], "unfinished": True, "look": render.LOOK, "stale": True, "checked": int(clock()), **about,
                "folder_id": await self.drive.folder(folder, parent["threads_id"] if parent else ids["root"]),
                "data_id": await self.drive.folder(str(channel_id), ids["data"]),
            }
        self.note(channel_id, name, about)
        return channels[str(channel_id)]

    def note(self, channel_id, name, about):
        """Keeps up with a channel that was renamed or moved. Its folder keeps its first name, so links stay good."""
        channel, now = self.record["channels"].get(str(channel_id)), {"name": name, **about}
        changed = {k for k, v in now.items() if channel and channel.get(k) != v}
        if changed:
            channel.update(now)
            self.record["stale"] = True
        if changed & {"name", "tags"}:
            self.mark(channel)

    async def files(self, channel):
        """The folder for a channel's attachments, made when the first one arrives."""
        if "files_id" not in channel:
            channel["files_id"] = await self.drive.folder("files", channel["folder_id"])
        return channel["files_id"]

    def has_all(self, channel_id, newest):
        """True if nothing can have been added since the last run, so the channel needs no requests at all."""
        c = self.record["channels"].get(str(channel_id))
        return bool(c and newest is not None and not c["unfinished"] and c.get("look") == render.LOOK and newest <= c["last"])

    async def update(self, channel_id, name, source, **about):
        """Saves one channel and everything that links to it. Returns counts for the report."""
        counts = new_counts()
        await self.save_channel(channel_id, name, source, counts, None, **about)
        await self.finish(counts)
        return counts

    async def finish(self, counts, everything=True):
        """Brings the pages that link to changed channels up to date. Safe to repeat after a run that was cut off."""
        channels = self.record["channels"]
        for other_id, other in channels.items() if everything else ():
            # A channel whose last run was cut off is refreshed by its own next run.
            if other.get("look") != render.LOOK and not other["unfinished"]:
                await self.refresh(other_id, other, self.sources(int(other_id)), counts)
        changed = [(i, c) for i, c in channels.items() if c.get("stale")]
        if changed or self.record.get("stale"):
            await self.save_indexes(changed)
            for _, c in changed:
                del c["stale"]
            self.record.pop("stale", None)
            await self.save_record()

    def mark(self, channel):
        """Notes that the index pages of a channel, and of the channel a thread belongs to, need saving."""
        for c in (channel, self.record["channels"].get(str(channel.get("parent")))):
            if c:
                c["stale"] = True

    async def save_channel(self, channel_id, name, source, counts, above=None, **about):
        """Adds everything newer than the last saved message of a channel or thread. `above` is the channel a thread is in."""
        arriving = source.messages(self.record["channels"].get(str(channel_id), {}).get("last", 0))
        if str(channel_id) not in self.record["channels"]:
            first = await anext(arriving, None)
            if first is None:
                return True  # Nothing to save, so no empty folder either.
            arriving = starting_with(first, arriving)
            if above and str(above.id) not in self.record["channels"]:
                (await self.channel(above.id, above.name, above.about))["unfinished"] = False
        channel = await self.channel(channel_id, name, about)
        # After a run that was cut off, some attachments may already be in Drive.
        already = {}
        if channel["unfinished"]:
            found = channel.get("files_id") or (await self.drive.list(channel["folder_id"], "files")).get("files")
            if found:
                channel["files_id"], already = found, await self.drive.list(found)
        before = counts["messages"]
        part, messages, known = None, [], set()
        if channel["parts"]:
            part = channel["parts"][-1]
            messages = json.loads(await self.drive.read(part["data"]))
            known = {m["id"] for m in messages}
        changed = False

        async for m in arriving:
            if m["id"] in known:
                channel["last"] = max(channel["last"], int(m["id"]))
                changed = True
                continue
            if not channel["unfinished"]:
                channel["unfinished"] = True
                await self.save_record()
            month = m["time"][:7]
            if part is None or part["month"] != month or len(messages) >= PART_SIZE:
                number = part["number"] + 1 if part and part["month"] == month else 1
                following = {"month": month, "number": number, "count": 0, "look": render.LOOK}
                if part:
                    await self.save_part(channel, part, messages, following)
                part, messages, known = following, [], set()
                channel["parts"].append(part)
            for a in m["attachments"]:
                await self.save_attachment(channel, a, source, already, counts)
            await self.save_previews(channel, m, source, already, counts)
            messages.append(m)
            known.add(m["id"])
            counts["messages"] += 1
            channel["last"], changed = int(m["id"]), True

        if counts["messages"] > before:
            await self.wait_for_previews(channel, messages, source, already, counts)
        if changed or channel["unfinished"]:
            channel["unfinished"] = True  # Until the pages below are saved too.
            if part:
                await self.save_part(channel, part, messages, None)
        behind = sum(p["count"] for p in channel["parts"]) != sum(p["count"] for p in channel.get("pages", []))
        if (channel["unfinished"] or behind) and channel.get("look") == render.LOOK:
            await self.save_pages(channel_id, channel)
            channel["unfinished"] = False
            self.mark(channel)
            await self.save_record()
        if channel.get("look") != render.LOOK:
            await self.refresh(channel_id, channel, source, counts)
        return True

    async def recheck(self, channel_id, source, counts):
        """Compares saved messages with Discord, to find edits and deletions."""
        channel, now = self.record["channels"][str(channel_id)], clock()
        await self.settle(channel_id, channel)
        everything = now - channel.get("checked", 0) > FULL_DAYS * 86400
        recent = moment(now - RECENT_DAYS * 86400)[:7]
        found = new_counts()
        for at, part in enumerate(channel["parts"]):
            if not everything and part["month"] < recent:
                continue
            messages = json.loads(await self.drive.read(part["data"]))
            there = {m["id"]: m async for m in source.between(int(messages[0]["id"]), int(messages[-1]["id"]))}
            changed = [i for i, m in enumerate(messages) if await self.compare(channel, at, m, there.get(m["id"]), source, found)]
            if changed:
                await self.change(channel, at, messages, changed)
        if everything:
            channel["checked"] = int(now)
        await self.settle(channel_id, channel)
        if everything:
            await self.save_record()
        for key, number in found.items():
            counts[key] += number
        return True

    async def compare(self, channel, at, m, there, source, counts):
        """Brings one saved message up to date. Returns True if it changed."""
        if m.get("erased"):
            return False
        gone, now = channel.setdefault("deleted", {}), moment(clock())
        if there is None:
            if "deleted" in m:
                return False
            m["deleted"] = gone.setdefault(m["id"], [now, at])[0]
            counts["deleted"] += 1
            return True
        changed = bool(m.pop("deleted", None))  # It is back, so Discord's answer was wrong at the time.
        gone.pop(m["id"], None)
        edited = m.get("edited") != there.get("edited")
        # Names inside the text can differ because someone was renamed. That is not an edit.
        for key in ("edited", "text", "forwarded") if edited else ():
            changed |= put(m, key, there.get(key))
        for key in ("pinned", "reactions", "poll"):
            changed |= put(m, key, there.get(key))
        saved, current = {a["id"]: a for a in m["attachments"]}, {a["id"]: a for a in there["attachments"]}
        for i, a in saved.items():
            if i not in current and "removed" not in a:
                a["removed"] = gone.setdefault(f"{m['id']}/{i}", [now, at])[0]
                changed = True
            elif i in current and "file" not in a:  # It could not be saved before.
                again = current[i]
                await self.save_attachment(channel, again, source, await self.saved_files(channel), counts)
                if "file" in again:
                    a.pop("problem", None)
                    a["file"], changed = again["file"], True
                else:
                    counts["failed"] -= 1  # Already reported when it was first tried.
        for i, a in current.items():
            if i not in saved:
                await self.save_attachment(channel, a, source, await self.saved_files(channel), counts)
                m["attachments"].append(a)
                changed = True
        old, new = m.get("embeds", []), there.get("embeds", [])
        if without_media(old) != without_media(new) and (new or edited):
            files = await self.saved_files(channel)
            for name in [n for n in files if n.startswith(f"{m['id']}-preview-")]:
                await self.drive.remove(files.pop(name))
            put(m, "embeds", new)
            await self.save_previews(channel, m, source, files, counts)
            changed = True
        counts["changed"] += changed
        return put(m, "starter", there.get("starter")) or changed

    async def saved_files(self, channel):
        """What is in a channel's folder of attachments. Each run asks Drive only once."""
        if self.listed[0] is not channel:
            self.listed = channel, await self.drive.list(await self.files(channel))
        return self.listed[1]

    async def change(self, channel, at, messages, positions, purge=False):
        """Saves changed messages of one part. What has to be made again is noted first, in case the run is cut off."""
        channel["redo"] = redo = channel.get("redo") or {"parts": [], "pages": [], "purge": False}
        part, start, pages = channel["parts"][at], sum(p["count"] for p in channel["parts"][:at]), set(redo["pages"])
        ends, end = [], 0
        for p in channel.get("pages", []):
            end += p["count"]
            ends.append(end)
        pages |= {n for i in positions if (n := bisect_right(ends, start + i) + 1) <= len(ends)}
        redo.update(parts=sorted({*redo["parts"], at}), pages=sorted(pages), purge=redo["purge"] or purge)
        part["erased"] = sum(1 for m in messages if m.get("erased"))
        await self.save_record()
        await self.drive.write(None, None, as_json(messages), "application/json", part["data"])

    async def settle(self, channel_id, channel):
        """Makes the pages again that show changed messages."""
        redo, parts, pages = channel.get("redo"), channel["parts"], channel.get("pages", [])
        if not redo:
            return
        for at in redo["parts"]:
            part = parts[at]
            messages = json.loads(await self.drive.read(part["data"]))
            html = render.channel_page(channel, part, messages, parts[at - 1] if at else None, parts[at + 1] if at + 1 < len(parts) else None)
            await self.drive.write(None, None, html, "text/html", part["page"])
            if redo["purge"]:
                await self.drive.forget_versions(part["data"])
                await self.drive.forget_versions(part["page"])
        ids = await self.drive.list(channel["pages_id"]) if redo["pages"] else {}
        for number in redo["pages"]:
            start = sum(p["count"] for p in pages[:number - 1])
            batch = await self.stretch(channel, start, start + pages[number - 1]["count"])
            for name, data in self.page_files(channel_id, number, batch):
                file_id = await self.drive.write(name, channel["pages_id"], data, "text/javascript", ids.get(name))
                if redo["purge"]:
                    await self.drive.forget_versions(file_id)
        del channel["redo"]
        self.mark(channel)
        await self.save_record()

    async def stretch(self, channel, start, end):
        """Messages by their position in the channel, which may cross from one part into the next."""
        out, before = [], 0
        for part in channel["parts"]:
            if before < end and before + part["count"] > start:
                out += json.loads(await self.drive.read(part["data"]))[max(0, start - before):end - before]
            before += part["count"]
        return out

    @staticmethod
    def page_files(channel_id, number, batch):
        return ((f"{number}.js", render.page_script(channel_id, number, batch)),
                (f"{number}-search.js", render.search_script(channel_id, number, batch)))

    def next_erase(self):
        """When the next deleted message has to be erased, or None."""
        times = [t for c in self.record["channels"].values() for t, _ in c.get("deleted", {}).values()]
        return datetime.fromisoformat(min(times)).timestamp() + KEEP_DAYS * 86400 if times else None

    async def erase(self, still_there):
        """Erases what was deleted in Discord at least 30 days ago: text, files, quotes in replies, and Drive's older versions.

        `still_there(channel_id, message_id)` asks Discord once more, so that a mistake can never cost a message.
        Its answer is True, False, or None if the bot may not look. Then the channel is left for another day.
        """
        limit = moment(clock() - KEEP_DAYS * 86400)
        channels = self.record["channels"]
        for channel_id, channel in channels.items():
            await self.settle(channel_id, channel)
            due = {key: at for key, (t, at) in channel.get("deleted", {}).items() if t <= limit}
            if not due:
                continue
            answers = {key: await still_there(int(channel_id), int(key)) for key in due if "/" not in key}
            if None in answers.values():
                continue
            back = {key for key, there in answers.items() if there}
            gone = answers.keys() - back
            files = await self.drive.list(channel["files_id"]) if "files_id" in channel else {}
            for key in gone:
                if key in channels:
                    await self.erase_starter(key, channels[key])
            for at in range(min(due.values()), len(channel["parts"])):
                messages, changed = json.loads(await self.drive.read(channel["parts"][at]["data"])), []
                for i, m in enumerate(messages):
                    lost, quotes = [a for a in m.get("attachments", []) if f"{m['id']}/{a['id']}" in due], (m.get("reply") or {}).get("id") in gone
                    if not (lost or quotes or m["id"] in answers):
                        continue
                    if m["id"] in gone:
                        lost = m.get("attachments", []) + [x for e in m.get("embeds", []) for x in e.get("media", [])]
                        messages[i] = {"id": m["id"], "time": m["time"], "erased": True}
                    else:
                        m.pop("deleted", None)
                        m["attachments"] = [a for a in m["attachments"] if a not in lost]
                        if quotes:
                            m["reply"] = {}  # A reply quotes the message it answers.
                    for x in lost:
                        if x.get("file") in files:
                            await self.drive.remove(files[x["file"]])
                    changed.append(i)
                if changed:
                    await self.change(channel, at, messages, changed, purge=True)
            await self.settle(channel_id, channel)
            for key in due:
                del channel["deleted"][key]
            await self.save_record()
        await self.finish(new_counts(), everything=False)

    async def erase_starter(self, channel_id, thread):
        """A thread begins with a copy of the message it was started from."""
        if not thread["parts"]:
            return
        messages = json.loads(await self.drive.read(thread["parts"][0]["data"]))
        if messages[0].get("starter"):
            messages[0]["text"] = "The message this thread was started from has been deleted."
            await self.change(thread, 0, messages, [0], purge=True)
            await self.settle(channel_id, thread)

    async def save_attachment(self, channel, a, source, already, counts):
        url = a.pop("url")
        name = f"{a['id']}-{safe_name(a['name'], 40 if channel.get('parent') else 80)}"
        if name in already:
            a["file"] = name
            return
        try:
            async with source.open(url) as (size, pieces, _):
                await self.drive.stream(name, await self.files(channel), size, pieces, a.get("type") or "application/octet-stream")
        except (SourceError, IncompleteFile) as problem:
            a["problem"] = str(problem)
            counts["failed"] += 1
        else:
            a["file"] = name
            counts["files"] += 1

    async def save_previews(self, channel, m, source, already, counts):
        """Saves the pictures and short clips of a message's link previews, from Discord's own copies."""
        media = [x for e in m.get("embeds", []) for x in e.get("media", [])]
        for number, x in enumerate(media, 1):
            url, stem = x.pop("url"), f"{m['id']}-preview-{number}."
            name = next((n for n in already if n.startswith(stem)), None) if already else None
            try:
                if not name:
                    async with source.open(url) as (size, pieces, kind):
                        if kind not in PICTURES:
                            raise SourceError("Discord did not send a picture")
                        name = stem + PICTURES[kind]
                        await self.drive.stream(name, await self.files(channel), size, pieces, kind)
                    counts["previews"] += 1
            except (SourceError, IncompleteFile) as problem:
                x["problem"] = str(problem)
            else:
                x["file"] = name

    async def update_previews(self, channel, messages, source, already, counts):
        """Asks Discord again for the link previews of saved messages. Those Discord no longer has stay as they are."""
        wanted = [m for m in messages if m.get("embeds") or "http" in (m.get("text") or "") + (m.get("forwarded") or "")]
        found = await source.previews(int(wanted[0]["id"]), int(wanted[-1]["id"])) if wanted and source else {}
        for m in wanted:
            if m["id"] in found:
                m["embeds"] = found[m["id"]]
                await self.save_previews(channel, m, source, already, counts)
        return bool(found)

    async def wait_for_previews(self, channel, messages, source, already, counts):
        """Discord adds a link preview a moment after the message, so the newest messages get a second look."""
        def age(m):
            return time.time() - datetime.fromisoformat(m["time"]).timestamp()

        new = [m for m in messages if age(m) < SETTLE and not m.get("embeds") and "http" in (m.get("text") or "")]
        if new:
            await asyncio.sleep(max(0, SETTLE - age(new[-1])))
            await self.update_previews(channel, new, source, already, counts)

    async def save_part(self, channel, part, messages, following):
        at = channel["parts"].index(part)
        previous = channel["parts"][at - 1] if at else None
        part["count"] = len(messages)
        name = render.page_name(part)
        part["data"] = await self.drive.write(name.replace(".html", ".json"), channel["data_id"], as_json(messages),
                                              "application/json", part.get("data"))
        part["page"] = await self.drive.write(name, channel["folder_id"],
                                              render.channel_page(channel, part, messages, previous, following),
                                              "text/html", part.get("page"))
        await self.save_record()

    async def refresh(self, channel_id, channel, source, counts):
        """Makes the pages of a channel again from its saved data, after the look of the pages has changed.

        Older versions saved less about link previews, so those are read from Discord again.
        """
        parts, already = channel["parts"], await self.drive.list(channel["files_id"]) if "files_id" in channel else {}
        for at, part in enumerate(parts):
            if part.get("look") == render.LOOK:
                continue
            messages = json.loads(await self.drive.read(part["data"]))
            if await self.update_previews(channel, messages, source, already, counts):
                await self.drive.write(None, None, as_json(messages), "application/json", part["data"])
            page = render.channel_page(channel, part, messages,
                                       parts[at - 1] if at else None, parts[at + 1] if at + 1 < len(parts) else None)
            part["page"] = await self.drive.write(render.page_name(part), channel["folder_id"], page, "text/html", part["page"])
            part["look"] = render.LOOK
            await self.save_record()
        channel["pages"] = []
        await self.save_pages(channel_id, channel)
        channel["look"], channel["unfinished"] = render.LOOK, False
        self.mark(channel)
        await self.save_record()

    async def save_pages(self, channel_id, channel):
        """Adds to the pages of all-messages.html and their search data, holding a few hundred messages at a time.

        Full pages never change. Work starts again from the last page, which may have room left.
        """
        pages = channel.setdefault("pages", [])
        if "pages_id" not in channel:
            channel["pages_id"] = await self.drive.folder("pages", channel["folder_id"])
        already = await self.drive.list(channel["pages_id"])
        number = max(len(pages), 1)
        skip, waiting = sum(p["count"] for p in pages[:number - 1]), []
        for part in channel["parts"]:
            if skip >= part["count"]:
                skip -= part["count"]
                continue
            waiting += json.loads(await self.drive.read(part["data"]))[skip:]
            skip = 0
            while len(waiting) >= PAGE_SIZE or (part is channel["parts"][-1] and waiting):
                batch, waiting = waiting[:PAGE_SIZE], waiting[PAGE_SIZE:]
                for name, data in self.page_files(channel_id, number, batch):
                    await self.drive.write(name, channel["pages_id"], data, "text/javascript", already.get(name), look=False)
                pages[number - 1:] = [{"from": batch[0]["id"], "day": batch[0]["time"][:10], "count": len(batch)}]
                number += 1
                if number % 20 == 0:
                    await self.save_record()

    async def save_indexes(self, changed):
        root, record = self.place["drive"]["root"], self.record
        channels = record["channels"]
        for channel_id, c in changed:
            threads = [t for t in channels.values() if str(t.get("parent")) == channel_id]
            for name, key, data in (("index.html", "index", render.channel_index(self.server_name, c, threads)),
                                    (render.ALL_PAGE, "all", render.all_page(c, channel_id) if c.get("pages") else None)):
                if data:
                    c[key] = await self.drive.write(name, c["folder_id"], data, "text/html", c.get(key))
        app = record["app_id"] = record.get("app_id") or await self.drive.folder("app", root)
        ids = record.setdefault("app", {})
        record.pop("index", None)
        for name, folder, data, mime in (
                ("archive.js", app, render.APP, "text/javascript"),
                ("list.js", app, render.list_script(channels), "text/javascript"),
                ("search.html", root, render.search_page(self.server_name), "text/html"),
                ("index.html", root, render.server_index(self.server_name, channels), "text/html")):
            ids[name] = await self.drive.write(name, folder, data, mime, ids.get(name))
