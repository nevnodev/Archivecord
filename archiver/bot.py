"""The Discord side: slash commands for trusted people, with plain text replies."""
import asyncio
import logging
import sys
import time
from typing import Literal, Optional, Union

import aiohttp
import discord
from discord import app_commands

from . import auto, config
from .crawl import Archive, ArchiveError
from .drive import Drive, DriveDisconnected, DriveError, DriveFull, Google, SignInFailed
from .server import ConnectionDown, KINDS, ServerSource, archive_server, can_read, chosen, is_wanted
from .settings import Settings, SettingsError
from .source import ChannelSource

log = logging.getLogger("archiver")
CHECK_EVERY = 10 * 60
SIGN_IN_SECONDS = 14 * 60  # Discord lets the bot remove a private reply for 15 minutes.


class Refused(app_commands.CheckFailure):
    pass


OWNER_ONLY = ("setup", "add", "leave-out", "allow", "remove")


def check_caller(guild, user, channel_id, approved, place, command=""):
    """Raises Refused unless this person may use the command here.

    Only the server's actual owner and people the owner added by name may. Roles count for nothing.
    """
    if guild is None or guild.id not in approved:
        raise Refused("This server is not on the bot's approved list.")
    is_owner = user.id == guild.owner_id
    if command in OWNER_ONLY and not is_owner:
        raise Refused("Only the actual owner of this server can use that command.")
    if command == "setup":
        return
    if not place.get("control_channel"):
        raise Refused("The archiver is not set up yet. The server's owner needs to run /archive setup.")
    if not is_owner and str(user.id) not in place.get("people", {}):
        raise Refused("You are not on this server's list of people who can use the archiver.")
    if channel_id != place["control_channel"]:
        raise Refused("Archive commands only work in the archiver channel.")


class Bot(discord.Client):
    def __init__(self, cfg, settings):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.message_content = True
        super().__init__(intents=intents, max_messages=None, member_cache_flags=discord.MemberCacheFlags.none(),
                         chunk_guilds_at_startup=False, allowed_mentions=discord.AllowedMentions.none())
        self.cfg, self.settings = cfg, settings
        self.tree = app_commands.CommandTree(self)
        self.tree.add_command(ArchiveCommands(self))
        self.tree.error(self.on_command_error)
        self.http_client = self.google = None
        self.busy = asyncio.Lock()  # One archive at a time keeps memory low.
        self.running, self.tasks = {}, set()

    async def setup_hook(self):
        self.http_client = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=120))
        self.google = Google(self.http_client, self.cfg.google_client_id, self.cfg.google_client_secret)
        for server_id in self.cfg.approved_servers:
            guild = discord.Object(id=server_id)
            self.tree.copy_global_to(guild=guild)
            try:
                await self.tree.sync(guild=guild)
            except discord.Forbidden:
                log.warning("The bot has not been added to approved server %s yet. Add it, then restart the bot.", server_id)

        clock = asyncio.create_task(self.watch_clock())
        self.tasks.add(clock)

    async def on_ready(self):
        log.info("Connected to Discord as %s.", self.user)

    async def on_guild_join(self, guild):
        if guild.id not in self.cfg.approved_servers:
            log.info("Leaving server %s, which is not approved.", guild.id)
            await guild.leave()

    async def close(self):
        for task in self.tasks:
            task.cancel()
        if self.http_client:
            await self.http_client.close()
        await super().close()

    async def on_command_error(self, interaction, error):
        text = str(error) if isinstance(error, Refused) else "Something went wrong. Nothing in the archive was lost. Try again."
        if not isinstance(error, Refused):
            log.error("Command failed", exc_info=error)
        send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
        await send(text, ephemeral=True)

    async def report(self, channel, text):
        if not channel:
            return
        try:
            await channel.send(text)
        except discord.HTTPException:
            log.warning("Could not post in the archiver channel.")

    def start_run(self, control, guild, automatic=False):
        self.running[guild.id] = None  # Becomes the name of the channel being read.
        self.start_task(self.run_archive(control, guild, automatic))

    def start_task(self, work):
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def run_archive(self, control, guild, automatic=False):
        """Runs once. An automatic run says nothing unless something needs attention."""
        place = self.settings.get(guild.id)

        def sources(channel_id):
            found = guild.get_channel_or_thread(channel_id)
            return ChannelSource(found, self.http_client) if found else None

        def on_channel(name):
            self.running[guild.id] = name

        worked = needs_person = False
        try:
            async with self.busy:
                archive = Archive(Drive(self.google, place["google"]), place, guild.name, guild.id, sources)
                if await archive.open():
                    self.settings.save()
                report = await archive_server(archive, ServerSource(guild, self.http_client), place, on_channel)
                text, worked = finished(report), not report.failed
                place["erase_at"] = archive.next_erase()
        except DriveDisconnected as problem:
            place.pop("google", None)
            text, needs_person = str(problem), True
        except (DriveError, ArchiveError) as problem:
            text = f"The archive run stopped. {problem}"
            needs_person = isinstance(problem, (DriveFull, ArchiveError)) and not isinstance(problem, ConnectionDown)
        except (discord.HTTPException, aiohttp.ClientError, TimeoutError):
            text = "The archive run stopped because the connection failed. The next run carries on from there."
        except Exception:
            log.exception("Archive run failed")
            text = "The archive run stopped because of a fault in the bot. The details are in its log."
        finally:
            self.running.pop(guild.id, None)
        if worked:
            auto.succeeded(place, time.time())
            # A channel that has become unreadable is worth a message, but only the first time.
            closed = sorted(report.unreadable)
            say = not automatic or bool(set(closed) - set(place.get("closed", [])))
            place["closed"] = closed
        else:
            say = auto.failed(place, time.time(), needs_person, automatic)
        self.settings.save()
        if say:
            await self.report(control, f"Automatic backup: {text}" if automatic else text)

    async def watch_clock(self):
        """Starts automatic backups when they are due. A restart loses nothing, because the times are in the settings."""
        await self.wait_until_ready()
        while True:
            try:
                await self.start_due_runs()
            except Exception:
                log.exception("Automatic backups could not be checked")
            await asyncio.sleep(CHECK_EVERY)

    async def erase_due(self, control, guild):
        """Erases what was deleted 30 days ago. It says nothing unless Google Drive needs to be connected again."""
        place = self.settings.get(guild.id)

        async def still_there(channel_id, message_id):
            try:
                await self.get_partial_messageable(channel_id, guild_id=guild.id).fetch_message(message_id)
            except discord.NotFound:
                return False
            except discord.Forbidden:
                return None
            return True

        try:
            async with self.busy:
                archive = Archive(Drive(self.google, place["google"]), place, guild.name, guild.id)
                await archive.open()
                await archive.erase(still_there)
                following = archive.next_erase()
                place["erase_at"] = following and max(following, time.time() + 6 * 3600)
        except DriveDisconnected as problem:
            place.pop("google", None)
            await self.report(control, str(problem))
        except Exception as problem:
            log.warning("Deleted messages could not be erased yet. %s", type(problem).__name__)
            place["erase_at"] = time.time() + 3600
        finally:
            self.running.pop(guild.id, None)
            self.settings.save()

    async def start_due_runs(self):
        now = time.time()
        for server_id in self.cfg.approved_servers:
            guild, place = self.get_guild(server_id), self.settings.get(server_id)
            if server_id in self.running or not guild or guild.unavailable or not place.get("control_channel"):
                continue
            control, due = guild.get_channel(place["control_channel"]), auto.due(place)
            if place.get("google") and place.get("drive") and (place.get("erase_at") or now + 1) <= now:
                self.running[server_id] = "deleted messages that are due to be erased"
                self.start_task(self.erase_due(control, guild))
                continue
            if due is None or due > now or not control or not has_channels(guild, place):
                continue
            if place.get("google"):
                self.start_run(control, guild, automatic=True)
            elif auto.tell(place, now):
                self.settings.save()
                await self.report(control, "Automatic backups are waiting, because Google Drive is not connected. Run /archive connect.")


def when(seconds):
    """Discord shows this as a full date and time in each reader's own time zone."""
    return f"<t:{int(seconds)}:F>"


def has_channels(guild, place):
    return bool(place.get("whole") or any(map(guild.get_channel, chosen(place))))


def listed(names, most=12):
    """A list of names that fits in one Discord message."""
    names = [n if len(n) <= 50 else n[:50] + "..." for n in names]
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def finished(report):
    counts = report.counts
    text = (f"Finished archiving. Channels checked: {report.channels}. New messages saved: {counts['messages']}. "
            f"New attachments saved: {counts['files']}. Attachments that could not be saved: {counts['failed']}. "
            f"Pictures and clips from link previews saved: {counts['previews']}. Saved messages updated after a change in Discord: {counts['changed']}. "
            f"Newly noticed deletions: {counts['deleted']}.")
    if report.unreadable:
        text += (f"\nThe bot is not allowed to read these, so they are not in the archive: {listed(report.unreadable)}. "
                 "It needs View Channel and Read Message History, and Connect for voice channels. "
                 "The server's owner can also leave them out with /archive leave-out.")
    if report.failed:
        text += f"\nThese failed and will be tried again on the next run: {listed(report.failed)}."
    return text


AnyChannel = Union[discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.ForumChannel]


class ArchiveCommands(app_commands.Group):
    def __init__(self, bot):
        super().__init__(name="archive", description="Archive this server to Google Drive", guild_only=True,
                         default_permissions=None)
        self.bot = bot

    async def interaction_check(self, interaction):
        check_caller(interaction.guild, interaction.user, interaction.channel_id, self.bot.cfg.approved_servers,
                     self.bot.settings.get(interaction.guild_id) if interaction.guild_id in self.bot.cfg.approved_servers else {},
                     command=interaction.command.name)
        return True

    @app_commands.command(description="Archive the whole server, or only one channel. Run this in the archiver channel.")
    @app_commands.describe(channel="Only this channel. Leave it empty for the whole server")
    async def setup(self, interaction: discord.Interaction, channel: Optional[AnyChannel] = None):
        guild, here, problem = interaction.guild, interaction.channel, None
        if not isinstance(here, discord.TextChannel):
            problem = "Run setup in an ordinary text channel."
        if not problem and here.permissions_for(guild.default_role).view_channel:
            problem = "Everyone can see this channel. Make it private first, then run setup again."
        if not problem and not (here.permissions_for(guild.me).view_channel and here.permissions_for(guild.me).send_messages):
            problem = "The bot cannot post here. Give it View Channel and Send Messages in this channel, then run setup again."
        if not problem and channel:
            problem = self.unsuitable(guild, here.id, channel)
        if problem:
            await interaction.response.send_message("Setup is not finished. " + problem, ephemeral=True)
            return
        place = self.bot.settings.get(guild.id)
        place.pop("channel", None)
        place.update(control_channel=here.id, whole=channel is None, channels=[channel.id] if channel else [])
        self.bot.settings.save()
        following = "Run /archive run to start." if place.get("google") else "Next, run /archive connect to connect Google Drive."
        await interaction.response.send_message(
            f"Setup is finished. {self.scope(guild, place)} {following} "
            "You can let other people use the archiver with /archive allow.", ephemeral=True)

    @staticmethod
    def unsuitable(guild, control_id, channel):
        """Why this channel cannot be archived, or None."""
        if channel.id == control_id:
            return "The archiver channel itself is always left out. Choose a different channel."
        if not can_read(channel, guild.me):
            needs = "View Channel, Connect" if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)) else "View Channel"
            return f"The bot cannot read {channel.name}. Give it {needs} and Read Message History there, then try again."
        return None

    @staticmethod
    def scope(guild, place):
        """Says in words what is archived."""
        def names(ids):
            return listed([c.name if (c := guild.get_channel(i)) else "a deleted channel" for i in ids])

        if place.get("whole"):
            left = [i for i in place.get("left_out", []) if guild.get_channel(i)]
            return ("The whole server is archived, with its threads, forum posts and any channels made later. "
                    f"Left out: this archiver channel{', ' + names(left) if left else ''}.")
        ids = chosen(place)
        return f"Channels to archive, with their threads: {names(ids)}." if ids else "No channels are chosen. The server's owner can use /archive add or /archive setup."

    @app_commands.command(description="Add a channel to the archive. Only the server's owner can do this.")
    @app_commands.describe(channel="The channel to add")
    async def add(self, interaction: discord.Interaction, channel: AnyChannel):
        place = self.bot.settings.get(interaction.guild_id)
        text = self.unsuitable(interaction.guild, place["control_channel"], channel)
        if not text and is_wanted(place, channel.id):
            text = f"{channel.name} is already in the archive's list."
        if not text:
            if place.get("whole"):
                place["left_out"].remove(channel.id)
            else:
                place["channels"] = [*chosen(place), channel.id]
                place.pop("channel", None)
            self.bot.settings.save()
            text = f"{channel.name} will be archived from the next run."
        await interaction.response.send_message(text, ephemeral=True)

    @app_commands.command(name="leave-out", description="Stop archiving a channel. Only the server's owner can do this.")
    @app_commands.describe(channel="The channel to leave out")
    async def leave_out(self, interaction: discord.Interaction, channel: AnyChannel):
        place = self.bot.settings.get(interaction.guild_id)
        if not is_wanted(place, channel.id):
            text = f"{channel.name} is already left out."
        else:
            if place.get("whole"):
                place.setdefault("left_out", []).append(channel.id)
            else:
                place["channels"] = [i for i in chosen(place) if i != channel.id]
                place.pop("channel", None)
            self.bot.settings.save()
            text = f"{channel.name} will be left out from the next run. Anything already saved from it stays in the archive."
        await interaction.response.send_message(text, ephemeral=True)

    @app_commands.command(description="Hear which channels are archived")
    async def channels(self, interaction: discord.Interaction):
        guild, place = interaction.guild, self.bot.settings.get(interaction.guild_id)
        text = self.scope(guild, place)
        closed = [c.name for c in guild.channels if c.type in KINDS and is_wanted(place, c.id) and not can_read(c, guild.me)]
        if closed:
            text += f" The bot is not allowed to read: {listed(closed)}."
        await interaction.response.send_message(text, ephemeral=True)

    @app_commands.command(description="Let one person use the archiver. Only the server's owner can do this.")
    @app_commands.describe(person="The person to add")
    async def allow(self, interaction: discord.Interaction, person: discord.Member):
        if person.bot:
            text = "That is a bot. Choose a person."
        else:
            self.bot.settings.get(interaction.guild_id).setdefault("people", {})[str(person.id)] = person.name
            self.bot.settings.save()
            text = f"{person.name} can now use the archiver. Make sure they can also see this channel."
        await interaction.response.send_message(text, ephemeral=True)

    @app_commands.command(description="Stop one person using the archiver. Only the server's owner can do this.")
    @app_commands.describe(person="The person to remove")
    async def remove(self, interaction: discord.Interaction, person: discord.User):
        people = self.bot.settings.get(interaction.guild_id).get("people", {})
        if people.pop(str(person.id), None) is None:
            text = f"{person.name} was not on the list of people added by name."
        else:
            self.bot.settings.save()
            text = f"{person.name} can no longer use the archiver."
        await interaction.response.send_message(text, ephemeral=True)

    @app_commands.command(description="Hear who can use the archiver")
    async def people(self, interaction: discord.Interaction):
        names = self.bot.settings.get(interaction.guild_id).get("people", {}).values()
        text = "The server's owner can use the archiver. "
        text += f"People added by name: {', '.join(names)}." if names else "Nobody else has been added."
        await interaction.response.send_message(text, ephemeral=True)

    @app_commands.command(description="Connect your Google Drive")
    async def connect(self, interaction: discord.Interaction):
        bot, place = self.bot, self.bot.settings.get(interaction.guild_id)
        if interaction.guild_id in bot.running:
            await interaction.response.send_message("An archive run is in progress. Wait for it to finish, then connect.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        shown = None
        try:
            started = await bot.google.start_sign_in()
            shown = await interaction.followup.send(
                f"Open this page: <{started['verification_url']}>\nType this code: {started['user_code']}\n"
                "Then choose your Google account and allow access. You have 14 minutes. "
                "When you finish, a new message tells you the result and this one is deleted.", ephemeral=True, wait=True)
            token = await bot.google.wait_for_sign_in(started, SIGN_IN_SECONDS)
        except SignInFailed as problem:
            log.warning("Google sign-in failed. %s", problem)
            await interaction.followup.send(f"Google Drive is not connected. {problem} After that, run /archive connect to try again."
                                            if "settings file" in str(problem) else
                                            f"Google Drive is not connected. {problem} Run /archive connect to try again.", ephemeral=True)
            return
        finally:
            # The result is sent first, so the code never disappears without an explanation.
            if shown:
                try:
                    await shown.delete()
                except discord.HTTPException:
                    log.warning("A sign-in code message could not be deleted.")
        # A folder that is gone, or belongs to another account, cannot be continued.
        ids = place.get("drive")
        if ids and not await Drive(bot.google, token).exists(ids["root"]):
            place.pop("drive")
        place["google"] = token
        bot.settings.save()
        kept = "It will carry on with the existing archive." if place.get("drive") else "It will make a new archive folder."
        await interaction.followup.send(f"Google Drive is connected. {kept} Run /archive run to start.", ephemeral=True)

    @app_commands.command(description="Save everything new from the chosen channels")
    async def run(self, interaction: discord.Interaction):
        bot, place, guild = self.bot, self.bot.settings.get(interaction.guild_id), interaction.guild
        control = guild.get_channel(place["control_channel"])
        if not place.get("google"):
            text = "Google Drive is not connected. Run /archive connect first."
        elif not has_channels(guild, place):
            text = "There is no channel to archive. The server's owner can choose with /archive add or /archive setup."
        elif guild.id in bot.running:
            text = "An archive run is already in progress. A message will be posted here when it finishes."
        else:
            bot.start_run(control, guild)
            text = "Archiving has started. A message will be posted here when it finishes. /archive status says which channel it is on."
        await interaction.response.send_message(text, ephemeral=True)

    @staticmethod
    def automatic_state(place):
        due = auto.due(place)
        if due is None:
            return "Automatic backups are off."
        if not place.get("google"):
            return "Automatic backups are on, but wait until Google Drive is connected with /archive connect."
        return f"Automatic backups are on. The next one starts {'within ten minutes' if due <= time.time() else when(due)}."

    @app_commands.command(description="Switch automatic backups on or off. They run every seven days.")
    @app_commands.describe(switch="On or off")
    async def automatic(self, interaction: discord.Interaction, switch: Literal["on", "off"]):
        place = self.bot.settings.get(interaction.guild_id)
        if switch == "off":
            place.pop("auto", None)
            text = "Automatic backups are off. You can still use /archive run."
        else:
            place.setdefault("auto", {"on": True})
            text = (f"{self.automatic_state(place)} They run seven days after the last complete backup and say nothing when they work. "
                    "A message is posted here if something needs your attention.")
        self.bot.settings.save()
        await interaction.response.send_message(text, ephemeral=True)

    @app_commands.command(description="Hear what is set up and whether a run is in progress")
    async def status(self, interaction: discord.Interaction):
        bot, place, guild = self.bot, self.bot.settings.get(interaction.guild_id), interaction.guild
        run = "No run is in progress."
        if guild.id in bot.running:
            name = bot.running[guild.id]
            run = f"A run is in progress, now on {name}." if name else "A run is about to start. It may be waiting for another server's run."
        last = f"Last complete backup: {when(place['last_run'])}. " if place.get("last_run") else ""
        await interaction.response.send_message(
            f"{self.scope(guild, place)} "
            f"Google Drive: {'connected' if place.get('google') else 'not connected'}. "
            f"{self.automatic_state(place)} {last}{run}", ephemeral=True)

    @app_commands.command(description="Make the bot forget your Google sign-in. The archive stays in your Drive.")
    async def disconnect(self, interaction: discord.Interaction):
        bot, place = self.bot, self.bot.settings.get(interaction.guild_id)
        if interaction.guild_id in bot.running:
            text = "An archive run is in progress. Wait for it to finish, then disconnect."
        else:
            place.pop("google", None)
            bot.settings.save()
            text = "The bot has forgotten your Google sign-in. The archive is still in your Google Drive."
        await interaction.response.send_message(text, ephemeral=True)


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        if len(sys.argv) > 1:
            config.read_env_file(sys.argv[1])
        cfg = config.load()
        settings = Settings(cfg.state_dir, cfg.settings_key)
    except (config.ConfigError, SettingsError, OSError) as problem:
        sys.exit(f"The bot did not start. {problem}")
    try:
        Bot(cfg, settings).run(cfg.discord_token, log_handler=None)
    except discord.LoginFailure:
        sys.exit("The bot did not start. Discord did not accept DISCORD_TOKEN.")
    except discord.PrivilegedIntentsRequired:
        sys.exit("The bot did not start. Turn on Message Content Intent for the bot in Discord's developer portal.")
