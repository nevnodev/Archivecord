"""Works through the channels and threads of a whole server, one at a time."""
import logging
from dataclasses import dataclass, field

import aiohttp
import discord

from .crawl import ArchiveError, new_counts
from .drive import DriveError
from .source import ChannelSource

log = logging.getLogger(__name__)
KINDS = {discord.ChannelType.text: "text", discord.ChannelType.news: "text", discord.ChannelType.voice: "voice",
         discord.ChannelType.stage_voice: "voice", discord.ChannelType.forum: "forum", discord.ChannelType.media: "forum"}
GIVE_UP = 3  # Channels in a row that fail before the connection is taken to be down.


def is_wanted(place, channel_id):
    """What the owner chose: the whole server except some channels, or only some channels. Never the archiver channel."""
    if channel_id == place.get("control_channel"):
        return False
    if place.get("whole"):
        return channel_id not in place.get("left_out", [])
    return channel_id in chosen(place)


def chosen(place):
    """The listed channels. Settings from the one-channel trial hold a single channel."""
    return place.get("channels") or ([place["channel"]] if place.get("channel") else [])


def can_read(channel, me):
    allowed = channel.permissions_for(me)
    return allowed.view_channel and allowed.read_message_history and (KINDS[channel.type] != "voice" or allowed.connect)


class ConnectionDown(ArchiveError):
    """Trying again later may help."""


@dataclass
class Target:
    """A channel or thread to save. `newest` is its last message ID, or None if that is not known for certain."""
    id: int
    name: str
    newest: int | None
    source: object
    about: dict


@dataclass
class Report:
    counts: dict = field(default_factory=new_counts)
    unreadable: list = field(default_factory=list)
    failed: list = field(default_factory=list)
    channels: int = 0


class ServerSource:
    """Lists what can be read in one Discord server."""
    def __init__(self, guild, http):
        self.guild, self.http, self.active = guild, http, {}

    def target(self, channel, about, newest):
        return Target(channel.id, channel.name, newest, ChannelSource(channel, self.http), about)

    async def channels(self, place):
        """Gives the wanted channels in Discord's order, and the names of those the bot cannot read."""
        fresh = True
        try:
            # The library's own copies do not learn about new messages, so the list is read anew.
            found = await self.guild.fetch_channels()
        except discord.InvalidData:  # A kind of channel this version of the library does not know.
            found, fresh = self.guild.channels, False
        targets, unreadable = [], []
        for c in found:
            if c.type not in KINDS or not is_wanted(place, c.id):
                continue
            if not can_read(c, self.guild.me):
                unreadable.append(c.name)
                continue
            kind, category = KINDS[c.type], c.category
            about = {"kind": kind, "category": category.name if category else None,
                     "place": [category.position + 1 if category else 0, category.id if category else 0, kind == "voice", c.position, c.id]}
            targets.append(self.target(c, about, (c.last_message_id or 0) if fresh else None))
        self.active = {}
        for t in await self.guild.active_threads():
            self.active.setdefault(t.parent_id, []).append(t)
        return sorted(targets, key=lambda t: t.about["place"]), unreadable

    async def threads(self, target):
        """Every thread or forum post of a channel that the bot may read, oldest first."""
        channel, found = target.source.channel, {t.id: t for t in self.active.get(target.id, [])}
        if target.about["kind"] != "voice":
            async for t in channel.archived_threads(limit=None):
                found.setdefault(t.id, t)
        if channel.type is discord.ChannelType.text:
            # Without Manage Threads, Discord only shows the private threads that the bot was added to.
            joined = not channel.permissions_for(self.guild.me).manage_threads
            async for t in channel.archived_threads(private=True, joined=joined, limit=None):
                found.setdefault(t.id, t)
        tags = {t.id: t.name for t in getattr(channel, "available_tags", [])}
        return [self.target(t, {"kind": "thread", "parent": str(target.id),
                                "tags": [tags[i] for i in getattr(t, "_applied_tags", []) if i in tags]}, t.last_message_id or 0)
                for t in sorted(found.values(), key=lambda t: t.id)]


async def archive_server(archive, server, place, on_channel=lambda name: None):
    """Saves everything new. A channel that fails is left for the next run and the others carry on."""
    report, in_a_row = Report(), 0

    async def attempt(name, work):
        """Runs one step. Returns its result, or None if Discord did not allow it or it failed."""
        nonlocal in_a_row
        try:
            result = await work
        except (DriveError, ArchiveError):
            raise  # Nothing can be saved, so the whole run ends.
        except discord.NotFound:
            pass  # Deleted since the list was read.
        except discord.Forbidden:
            report.unreadable.append(name)
        except Exception as problem:
            if isinstance(problem, (discord.HTTPException, aiohttp.ClientError, TimeoutError)):
                log.warning("A channel could not be read. %s", type(problem).__name__)
            else:
                log.exception("A channel could not be saved")
            report.failed.append(name)
            in_a_row += 1
            if in_a_row >= GIVE_UP:
                raise ConnectionDown("Several channels in a row failed, so the connection to Discord may be down. "
                                     "The next run carries on from there.") from problem
        else:
            in_a_row = 0
            return result
        await archive.reload()  # Forgets whatever was not fully saved.
        return None

    async def save(target, above=None):
        known, steps = str(target.id) in archive.record["channels"], []
        if archive.has_all(target.id, target.newest):
            archive.note(target.id, target.name, target.about)
        else:
            steps.append(lambda counts: archive.save_channel(target.id, target.name, target.source, counts, above, **target.about))
        if known:  # What was saved a moment ago needs no comparing.
            steps.append(lambda counts: archive.recheck(target.id, target.source, counts))
        for step in steps:
            counts = new_counts()
            if not await attempt(target.name, step(counts)):
                return
            for key, number in counts.items():
                report.counts[key] += number

    targets, report.unreadable = await server.channels(place)
    for target in targets:
        on_channel(target.name)
        report.channels += 1
        if target.about["kind"] != "forum":
            await save(target)
        else:
            archive.note(target.id, target.name, target.about)
        for thread in await attempt(f"the threads of {target.name}", server.threads(target)) or []:
            await save(thread, target)
        await archive.finish(report.counts, everything=False)
    await archive.finish(report.counts)
    return report
