"""Reads one Discord channel and turns messages into plain, saveable data."""
from contextlib import asynccontextmanager
from datetime import timezone
from urllib.parse import urlsplit

import aiohttp
import discord

from .crawl import SourceError

UNKNOWN_LIMIT = 16 * 1024 * 1024


def short(text, limit=100):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


def discord_copy(media):
    """The address of Discord's own copy of a preview picture or clip. Other sites are never contacted."""
    url = media.proxy_url or ""
    host = urlsplit(url).hostname or ""
    return url if url.startswith("https://") and host.endswith((".discordapp.net", ".discordapp.com")) else None


def previews(m):
    """The link previews and bot cards that Discord keeps with a message."""
    out = []
    for e in [*m.embeds, *(x for s in m.message_snapshots for x in s.embeds)]:
        if e.type == "poll_result":
            continue
        # Discord sends the clip of an animated picture. A video such as YouTube's has no copy, only a picture.
        clip = discord_copy(e.video) if e.type == "gifv" else None
        media = [{"url": clip}] if clip else [{"url": u} for u in map(discord_copy, (e.image, e.thumbnail)) if u]
        # Several pictures of one post arrive as extra embeds that hold only a picture.
        if out and media and e.url and e.url == out[-1].get("url") and not (e.title or e.description or e.fields):
            out[-1]["media"] = out[-1].get("media", []) + media
            continue
        found = {"type": e.type, "title": e.title, "url": e.url, "description": e.description, "site": e.provider.name,
                 "author": e.author.name, "author_url": e.author.url, "footer": e.footer.text, "media": media,
                 "color": e.color.value if e.color else None, "time": e.timestamp.astimezone(timezone.utc).isoformat() if e.timestamp else None,
                 "fields": [{"name": f.name or "", "value": f.value or ""} for f in e.fields]}
        out.append({k: v for k, v in found.items() if v})
    return out


def convert(m):
    out = {
        "id": str(m.id),
        "time": m.created_at.astimezone(timezone.utc).isoformat(),
        "author": {"id": str(m.author.id), "name": m.author.display_name, "bot": m.author.bot},
        "text": m.clean_content if m.type in (discord.MessageType.default, discord.MessageType.reply) else m.system_content,
        "attachments": [{
            "id": str(a.id), "name": a.filename, "size": a.size, "type": (a.content_type or "").split(";")[0],
            "description": a.description, "url": a.url,
        } for a in m.attachments],
    }
    if m.edited_at:
        out["edited"] = m.edited_at.astimezone(timezone.utc).isoformat()
    if m.type is discord.MessageType.thread_starter_message:
        out["starter"] = True  # Its text is a copy of a message in the channel above.
    if m.pinned:
        out["pinned"] = True
    if m.type is discord.MessageType.reply:
        r = m.reference.resolved if m.reference else None
        out["reply"] = {}
        if isinstance(r, discord.Message):
            out["reply"] = {"id": str(r.id), "name": r.author.display_name, "text": short(r.clean_content) or "a message without text"}
    if m.message_snapshots:
        forwarded = m.message_snapshots[0]
        out["forwarded"] = forwarded.content
        out["attachments"] += [{
            "id": str(a.id), "name": a.filename, "size": a.size, "type": (a.content_type or "").split(";")[0],
            "description": a.description, "url": a.url,
        } for a in forwarded.attachments]
    embeds = previews(m)
    if embeds:
        out["embeds"] = embeds
    if m.stickers:
        out["stickers"] = [s.name for s in m.stickers]
    if m.reactions:
        out["reactions"] = [{"emoji": r.emoji if isinstance(r.emoji, str) else r.emoji.name, "count": r.count} for r in m.reactions]
    if m.poll:
        out["poll"] = {"question": m.poll.question or "",
                       "answers": [{"text": a.text or "", "votes": a.vote_count} for a in m.poll.answers]}
    return out


async def once(data):
    yield data


class ChannelSource:
    def __init__(self, channel, http):
        self.channel, self.http = channel, http

    async def messages(self, after):
        async for m in self.channel.history(limit=None, after=discord.Object(id=after), oldest_first=True):
            yield convert(m)

    async def between(self, first, last):
        """Everything Discord still has from one message to another."""
        async for m in self.channel.history(limit=None, after=discord.Object(id=first - 1), before=discord.Object(id=last + 1), oldest_first=True):
            yield convert(m)

    async def previews(self, first, last):
        """Reads the link previews of messages that are already saved. Returns {message ID: previews}."""
        found = {}
        try:
            async for m in self.channel.history(limit=None, after=discord.Object(id=first - 1), before=discord.Object(id=last + 1), oldest_first=True):
                if embeds := previews(m):
                    found[str(m.id)] = embeds
        except (discord.Forbidden, discord.NotFound):
            pass  # The bot can no longer read this channel, so what is saved stays as it is.
        return found

    @asynccontextmanager
    async def open(self, url):
        """Gives the size, the pieces and the type of a file."""
        try:
            response = await self.http.get(url, headers={"Accept-Encoding": "identity"})
        except aiohttp.ClientError:
            raise SourceError("Discord could not be reached") from None
        try:
            if response.status != 200:
                raise SourceError(f"Discord answered with error {response.status}")
            size, pieces = response.content_length, self.pieces(response)
            if size is None:  # Some preview pictures. They are small enough to hold in memory.
                data = b""
                async for piece in pieces:
                    data += piece
                    if len(data) > UNKNOWN_LIMIT:
                        raise SourceError("Discord did not say how large the file is")
                size, pieces = len(data), once(data)
            yield size, pieces, response.content_type
        finally:
            response.close()

    @staticmethod
    async def pieces(response):
        try:
            async for piece in response.content.iter_chunked(256 * 1024):
                yield piece
        except (aiohttp.ClientError, TimeoutError):
            raise SourceError("The download from Discord was cut off") from None
