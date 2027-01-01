import asyncio
import json
import posixpath
import re
from types import SimpleNamespace as NS
from urllib.parse import unquote

import aiohttp
import html5lib
import pytest
from aiohttp.test_utils import TestServer
from cryptography.fernet import Fernet

import archiver.crawl as crawl
import archiver.drive as drive_module
from archiver import render
from archiver.bot import Refused, check_caller, finished
from archiver.crawl import Archive, ArchiveError, safe_name
from archiver.drive import CHUNK, Drive, DriveDisconnected, DriveError, DriveFull, Google, SignInFailed
from archiver.server import ServerSource, Target, archive_server
from archiver.settings import Settings, SettingsError
from tests.fakes import FakeGoogle, FakeSource, att, msg


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    real = asyncio.sleep
    monkeypatch.setattr(drive_module.asyncio, "sleep", lambda s: real(0))
    monkeypatch.setattr(crawl, "PART_SIZE", 3)
    monkeypatch.setattr(crawl, "clock", lambda: NOW)


NOW = 1_800_000_000  # 15 January 2027.
DAY = 86400


def with_google(test):
    async def go():
        fake = FakeGoogle()
        async with TestServer(fake.app()) as server, aiohttp.ClientSession() as http:
            address = str(server.make_url("")).rstrip("/")
            await test(fake, Google(http, "1-a.apps.googleusercontent.com", "secret", address, address))
    asyncio.run(go())


BIG = bytes(range(256)) * 80_000  # About 20 MB, so three chunks.
FILES = {"u100": b"12345", "u101": BIG, "u103": b""}
MESSAGES = [
    msg(10, "2026-11-30T23:59:00", "first"),
    msg(11, "2026-12-01T00:01:00", "picture", attachments=[att(100, "cat #1?.png", description="A cat & a hat")]),
    msg(12, "2026-12-01T10:00:00", attachments=[att(101, "clip.mp4", type="video/mp4", size=len(BIG)), att(102, "gone.png"), att(103, "empty.txt", type="text/plain")]),
    msg(13, "2026-12-02T10:00:00", reply={"name": "Bo", "text": "x"}, edited="2026-12-03T10:00:00+00:00"),
    msg(14, "2026-12-02T11:00:00"),
    msg(15, "2026-12-04T11:00:00"),
]


async def run(google, place, messages=MESSAGES, name="general"):
    archive = Archive(Drive(google, "R"), place, "Test/Server", 77)
    await archive.open()
    return await archive.update(5, name, FakeSource(messages, FILES))


def check_offline(tree):
    """Every link and picture must lead to a file inside the downloaded folder."""
    for path, data in tree.items():
        if path.endswith(".html"):
            doc = html5lib.HTMLParser(strict=True, namespaceHTMLElements=False).parse(data)
            for tag, attribute in (("a", "href"), ("img", "src"), ("video", "src"), ("script", "src")):
                for e in doc.iter(tag):
                    if not e.get(attribute).startswith("http"):
                        target = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(e.get(attribute))))
                        assert target in tree, (path, target)
            assert len(list(doc.iter("h1"))) == 1


def test_full_run_then_only_new():
    async def t(fake, google):
        place = {}
        assert await run(google, place) == {"messages": 6, "files": 3, "failed": 1, "previews": 0, "changed": 0, "deleted": 0}
        tree = fake.tree(place["drive"]["root"])
        check_offline(tree)
        assert {"index.html", "Read me first.txt", "Data/record.json", "general/index.html", "general/2026-11.html",
                "general/2026-12.html", "general/2026-12-part-2.html"} <= tree.keys()
        assert tree["general/files/101-clip.mp4"] == BIG
        page = tree["general/2026-12.html"].decode()
        assert 'alt="A cat &amp; a hat"' in page and "Attachment not saved: gone.png" in page
        assert "Next page: December 2026, part 2" in page and "Previous page: November 2026" in page
        assert "<h2>Tuesday 1 December 2026</h2>" in page and "Ann &lt;b&gt;" in page
        # Nothing new: only reads.
        before = dict(tree)
        assert (await run(google, place))["messages"] == 0
        assert fake.tree(place["drive"]["root"]) == before
        # Two more messages extend the last page and start another month.
        more = MESSAGES + [msg(16, "2026-12-05T11:00:00", "sixteen"), msg(17, "2027-01-01T00:00:00")]
        assert await run(google, place, more) == {"messages": 2, "files": 0, "failed": 0, "previews": 0, "changed": 0, "deleted": 0}
        tree = fake.tree(place["drive"]["root"])
        check_offline(tree)
        assert "sixteen" in tree["general/2026-12-part-2.html"].decode()
        assert "Next page: January 2027" in tree["general/2026-12-part-2.html"].decode()
    with_google(t)


def test_cut_off_anywhere_then_repeated_gives_the_same_archive():
    async def whole(fake, google):
        place = {}
        await run(google, place)
        whole.tree, whole.calls = fake.tree(place["drive"]["root"]), fake.calls

    with_google(whole)
    assert whole.calls > 30
    pages = {k: v for k, v in whole.tree.items() if not k.endswith("record.json")}
    for stop in range(1, whole.calls):
        async def t(fake, google):
            place = {}
            fake.fail_from = stop
            with pytest.raises(DriveError):
                await run(google, place)
                raise AssertionError(f"request {stop} was never reached")
            fake.fail_from = None
            await run(google, place)
            tree = fake.tree(place["drive"]["root"])
            assert {k: v for k, v in tree.items() if not k.endswith("record.json")} == pages, stop
            assert [f["name"] for f in fake.files.values() if not f["parents"]] == ["Discord archives"], stop
        with_google(t)


def script(data):
    """What a data file hands to the page."""
    return json.loads("[" + data.decode().removeprefix("ARCHIVE_DATA(").removesuffix(");\n") + "]")


def test_numbered_pages_and_search_data(monkeypatch):
    monkeypatch.setattr(crawl, "PAGE_SIZE", 4)

    async def t(fake, google):
        place = {}
        await run(google, place)
        root = place["drive"]["root"]
        tree = fake.tree(root)
        key, html = script(tree["general/pages/1.js"])
        assert key == "page 5 1" and re.findall(r'id="m(\d+)"', html) == ["10", "11", "12", "13"]
        rows = script(tree["general/pages/1-search.js"])[1]
        assert rows[1] == ["11", "2026-12-01T00:01", "Ann <b>", "picture A cat & a hat", "if", ["cat #1?.png"]]
        assert script(tree["app/list.js"])[1] == [{"id": "5", "name": "general", "folder": "general", "parent": "",
                                                   "pages": [["10", "2026-11-30"], ["14", "2026-12-02"]]}]
        # New messages fill the last page and start another. The full page stays as it was.
        more = MESSAGES + [msg(i, "2027-01-01T00:00:00", "https://x.org <:cat:123>\u2028") for i in (16, 17, 18)]
        await run(google, place, more)
        grown = fake.tree(root)
        assert grown["general/pages/1.js"] == tree["general/pages/1.js"]
        ids = [r[0] for n in (1, 2, 3) for r in script(grown[f"general/pages/{n}-search.js"])[1]]
        assert ids == [m["id"] for m in more] and "general/pages/4.js" not in grown
        assert "\u2028" not in grown["general/pages/3.js"].decode()
        assert script(grown["general/pages/3-search.js"])[1][0][3:5] == ["https://x.org :cat:\u2028", "l"]
        # An archive made before these pages existed gets them without any new messages.
        record = json.loads(fake.files[place["drive"]["record"]]["data"])
        for name in ("pages", "pages_id", "all"):
            del record["channels"]["5"][name]
        del record["app"], record["app_id"]
        for i in [i for i, f in fake.files.items() if f["name"].endswith((".js", "all-messages.html"))]:
            del fake.files[i]
        fake.files[place["drive"]["record"]]["data"] = json.dumps(record).encode()
        assert (await run(google, place, more))["messages"] == 0
        assert {k: v for k, v in fake.tree(root).items() if k != "Data/record.json"} == {k: v for k, v in grown.items() if k != "Data/record.json"}
    with_google(t)


def test_old_pages_are_refreshed_once(monkeypatch):
    async def t(fake, google):
        place = {}
        monkeypatch.setattr(render, "LOOK", 1)
        monkeypatch.setattr(render, "date_time", lambda t: "old")
        await run(google, place)
        archive = Archive(Drive(google, "R"), place, "Test/Server", 77)
        await archive.open()
        await archive.update(6, "side", FakeSource(MESSAGES[:1], {}))
        monkeypatch.undo()
        monkeypatch.setattr(crawl, "PART_SIZE", 3)
        root, files = place["drive"]["root"], len(fake.files)
        assert b">old<" in fake.tree(root)["side/2026-11.html"]
        assert await run(google, place) == {"messages": 0, "files": 0, "failed": 0, "previews": 0, "changed": 0, "deleted": 0}
        tree = fake.tree(root)
        check_offline(tree)
        assert len(fake.files) == files and not any(b">old<" in d or b">old</time>" in d for d in tree.values())
        assert ">1 December 2026 at 00:01</time>" in tree["general/2026-12.html"].decode()
        assert "Next page: December 2026, part 2" in tree["general/2026-12.html"].decode()
        calls = fake.calls
        await run(google, place)
        assert fake.calls - calls < 8
    with_google(t)


CARD = {"type": "video", "title": "A song", "url": "https://v.example/1", "site": "VideoSite", "author": "Band", "description": "Live " * 60,
        "media": [{"url": "pic1"}], "color": 255}
GIF = {"type": "gifv", "url": "https://gif.example/cat", "site": "Gifs", "media": [{"url": "clip1"}]}


def test_link_previews():
    async def t(fake, google):
        files = {"pic1": b"PNG", "clip1": b"MP4"}
        messages = [msg(10, "2026-12-01T10:00:00", "https://v.example/1", embeds=[CARD, GIF]),
                    msg(11, "2026-12-01T10:01:00", "https://x.example", embeds=[{**CARD, "type": "rich", "media": [{"url": "lost"}]}])]
        place = {}

        async def go(source, channel=5):
            archive = Archive(Drive(google, "R"), place, "S", 77, lambda i: others.get(i))
            await archive.open()
            return await archive.update(channel, f"c{channel}", source)

        others = {}
        assert (await go(FakeSource(messages, files)))["previews"] == 2
        root = place["drive"]["root"]
        tree = fake.tree(root)
        check_offline(tree)
        assert tree["c5/files/10-preview-1.png"] == b"PNG" and tree["c5/files/10-preview-2.mp4"] == b"MP4"
        page = tree["c5/2026-12.html"].decode()
        assert 'href="https://v.example/1">A song</a>' in page and "border-color:#0000ff" in page and "could not be saved" in page
        assert ('data-say="Link preview from VideoSite: A song. Band. Live' in page and "With a picture. The video plays online." in page
                and 'data-say="Link preview from Gifs: https://gif.example/cat. With a clip."' in page)
        assert "VideoSite Band A song" in script(tree["c5/pages/1-search.js"])[1][0][3]
        # A channel saved by an older version, which kept only titles. Another channel's run brings it up to date.
        record = json.loads(fake.files[place["drive"]["record"]]["data"])
        c = record["channels"]["5"]
        c["look"] = 2
        part = c["parts"][0]
        del part["look"]
        old = [{**m, "embeds": [{"title": "A song", "url": "https://v.example/1"}]} for m in messages]
        fake.files[part["data"]]["data"] = json.dumps([*old, msg(12, "2026-12-01T11:00:00", "no link")]).encode()
        fake.files[place["drive"]["record"]]["data"] = json.dumps(record).encode()
        others[5] = FakeSource(messages[:1], files)  # Message 11 has been deleted since.
        assert (await go(FakeSource(messages[:1], files), 6))["previews"] == 2
        assert others[5].asked == [(10, 11)]
        fresh = fake.tree(root)
        assert len([n for n in fresh if n.startswith("c5/files/")]) == 2
        saved = json.loads(fresh["Data/5/2026-12.json"])
        assert saved[0]["embeds"][0]["site"] == "VideoSite" and saved[1]["embeds"] == old[1]["embeds"]
    with_google(t)


def test_a_late_link_preview_is_waited_for():
    from datetime import datetime, timezone

    async def t(fake, google):
        place, now = {}, datetime.now(timezone.utc).isoformat()[:19]
        source = FakeSource([msg(10, now, "https://v.example/1", embeds=[CARD])], {"pic1": b"PNG"})
        early = [msg(10, now, "https://v.example/1")]

        async def messages(after):
            for m in early:
                yield m
        source.messages = messages
        archive = Archive(Drive(google, "R"), place, "S", 77)
        await archive.open()
        assert (await archive.update(5, "general", source))["previews"] == 1
    with_google(t)


def test_one_folder_holds_every_archive_and_moving_things_is_safe():
    async def t(fake, google):
        first, second = {}, {}
        await run(google, first)
        other = Archive(Drive(google, "R"), second, "Test/Server", 88)  # Another server with the same name.
        await other.open()
        home = first["drive"]["home"]
        assert second["drive"]["home"] == home and second["drive"]["root"] != first["drive"]["root"]
        assert fake.files[home]["name"] == "Discord archives"
        # The person moves and renames both folders. The next run carries on, and so does a bot that lost its settings.
        root, files = fake.files[first["drive"]["root"]], len(fake.files)
        root.update(name="My server", parents=["elsewhere"])
        fake.files[home]["name"] = "Old chats"
        before = fake.tree(first["drive"]["root"])
        for place in (first, {}):
            assert (await run(google, place))["messages"] == 0
            assert place["drive"] == first["drive"] and len(fake.files) == files
            assert root["parents"] == ["elsewhere"] and fake.tree(first["drive"]["root"]) == before
        # An archive from before the shared folder is moved into it once, and nothing is saved again.
        del first["drive"]["home"]
        for i in first["drive"].values():
            fake.files[i]["label"] = None
        assert (await run(google, first))["messages"] == 0
        assert root["parents"] == [home] and first["drive"]["home"] == home and len(fake.files) == files
        assert fake.tree(first["drive"]["root"]) == before
        root["parents"] = ["elsewhere"]
        await run(google, first)
        assert root["parents"] == ["elsewhere"]
    with_google(t)


def test_busy_google_is_retried():
    async def t(fake, google):
        fake.hiccups = set(range(2, 200, 3))
        place = {}
        await run(google, place)
        tree = fake.tree(place["drive"]["root"])
        check_offline(tree)
        assert tree["general/files/101-clip.mp4"] == BIG
    with_google(t)


def test_drive_problems_are_explained():
    async def t(fake, google):
        place = {}
        await run(google, place)
        fake.full = True
        with pytest.raises(DriveFull):
            await run(google, place, MESSAGES + [msg(20, "2027-01-01T00:00:00")])
        fake.full = False
        fake.files[place["drive"]["root"]]["trashed"] = True
        with pytest.raises(ArchiveError, match="bin"):
            await run(google, place)
        fake.revoked = True
        with pytest.raises(DriveDisconnected):
            await run(google, place)
    with_google(t)


def test_channels_with_the_same_name_stay_apart():
    async def t(fake, google):
        place = {}
        archive = Archive(Drive(google, "R"), place, "S", 77)
        await archive.open()
        await archive.update(5, "general", FakeSource(MESSAGES[:1], {}))
        await archive.update(6, "General", FakeSource(MESSAGES[:1], {}))
        tree = fake.tree(place["drive"]["root"])
        assert "General 6/2026-11.html" in tree
        check_offline(tree)
    with_google(t)


@pytest.mark.parametrize("steps,expected", [(["pending", "ok"], "R"), (["denied"], "refused"), (["no scope"], "not ticked")])
def test_sign_in(steps, expected):
    async def t(fake, google):
        fake.sign_in = ["pending"] + steps
        started = await google.start_sign_in()
        if expected == "R":
            assert await google.wait_for_sign_in(started, 60) == "R"
        else:
            with pytest.raises(SignInFailed, match=expected):
                await google.wait_for_sign_in(started, 60)
        with pytest.raises(SignInFailed, match="in time"):
            await google.wait_for_sign_in(started, 0)
    with_google(t)


def test_wrong_google_settings_are_named_before_a_code_is_shown():
    async def t(fake, google):
        async def said():
            with pytest.raises(SignInFailed) as problem:
                await google.start_sign_in()
            return str(problem.value)

        fake.bad_client = "The OAuth client was not found."
        assert "GOOGLE_CLIENT_ID line" in await said()
        fake.bad_client = "Invalid client type."
        assert "wrong type" in await said()
        fake.bad_client, fake.bad_secret = None, True
        assert "GOOGLE_CLIENT_SECRET line" in await said()
        with pytest.raises(DriveError, match="GOOGLE_CLIENT_SECRET line"):
            await Drive(google, "R")._headers()
        good = google.client_id
        google.client_id = "http://" + good + good
        assert "GOOGLE_CLIENT_ID line" in await said()
        google.client_id, google.client_secret = "secret", good
        assert "holds a client ID" in await said()
    with_google(t)


def test_connect_explains_before_it_deletes_the_code(tmp_path):
    from unittest.mock import AsyncMock, MagicMock
    from archiver.bot import ArchiveCommands

    async def t(fake, google):
        fake.sign_in, order = ["pending", "denied"], []
        interaction, shown = MagicMock(guild_id=9), MagicMock()
        interaction.response.defer = AsyncMock()
        shown.delete = AsyncMock(side_effect=lambda: order.append("deleted"))

        async def send(text, **_):
            order.append(text)
            return shown

        interaction.followup.send = send
        bot = NS(settings=Settings(tmp_path, Fernet.generate_key().decode()), running={}, google=google)
        commands = ArchiveCommands(bot)
        await commands.connect.callback(commands, interaction)
        assert "ABCD-EFGH" in order[0] and "refused" in order[1] and order[2:] == ["deleted"]
        order.clear()
        fake.bad_secret = True
        await commands.connect.callback(commands, interaction)
        assert len(order) == 1 and "GOOGLE_CLIENT_SECRET" in order[0]
    with_google(t)


def test_message_text_cannot_become_html():
    out = render.rich('<script>alert(1)</script> **bold** ||secret|| `<i>` https://x.com/a_b_c?q="><img> javascript:alert(1)')
    assert "<script" not in out and "<img" not in out and "<strong>bold</strong>" in out
    assert "(spoiler: secret)" in out and "<code>&lt;i&gt;</code>" in out
    assert re.findall(r"<a href=\"([^\"]*)\"", out) == ["https://x.com/a_b_c?q="]
    assert render.rich("```py\nx = '<b>'\n```") == "<pre><code>x = &#x27;&lt;b&gt;&#x27;</code></pre>"
    assert render.rich("> said\nyes") == "<blockquote>\n<p>said</p>\n</blockquote>\n<p>yes</p>"
    assert render.emoji_words("👍") == "thumbs up sign"
    html5lib.HTMLParser(strict=True).parse(render.document("t", out))


def test_file_names_are_safe():
    assert safe_name('a<b>:"/\\|?*.png') == "a_b________.png"
    assert safe_name("x" * 200 + ".jpeg").endswith(".jpeg") and len(safe_name("x" * 200 + ".jpeg")) == 80
    assert safe_name("...") == "file"


def test_only_trusted_people_get_in():
    guild = NS(id=9, owner_id=100)
    place = {"control_channel": 50, "people": {"7": "bo"}}

    def allowed(user_id, channel=50, approved=(9,), place=place, command="run"):
        try:
            check_caller(guild, NS(id=user_id), channel, approved, place, command)
            return True
        except Refused:
            return False

    assert allowed(100) and allowed(7) and not allowed(1)
    assert allowed(100, channel=1, place={}, command="setup") and not allowed(100, place={})
    assert not allowed(100, channel=51) and not allowed(100, approved=())
    for command in ("setup", "add", "leave-out", "allow", "remove"):
        assert allowed(100, command=command) and not allowed(7, command=command)


def test_setup_and_trusted_people(tmp_path):
    from unittest.mock import AsyncMock, MagicMock
    import discord
    from archiver.bot import ArchiveCommands
    bot = NS(settings=Settings(tmp_path, Fernet.generate_key().decode()), running={})
    guild = MagicMock(id=9)
    here = MagicMock(spec=discord.TextChannel, id=50)
    here.permissions_for.side_effect = lambda who: NS(view_channel=who is guild.me, send_messages=True)
    target = MagicMock(id=60, type=discord.ChannelType.text)
    target.name = "general"
    interaction = MagicMock(guild=guild, guild_id=9, channel=here)
    interaction.response.send_message = AsyncMock()
    commands = ArchiveCommands(bot)

    def say(command, *args):
        asyncio.run(getattr(commands, command).callback(commands, interaction, *args))
        return interaction.response.send_message.call_args.args[0]

    side = MagicMock(id=61, type=discord.ChannelType.text)
    side.name = "side"
    guild.channels = []
    guild.get_channel.side_effect = {50: here, 60: target, 61: side}.get
    place = bot.settings.get(9)
    # One channel, then a list. Settings from the trial, with a single channel, can be added to as well.
    assert say("setup", target).startswith("Setup is finished. Channels to archive, with their threads: general.")
    assert place == {"control_channel": 50, "whole": False, "channels": [60]}
    del place["channels"], place["whole"]
    place["channel"] = 60
    assert "general." in say("channels")
    assert "will be archived" in say("add", side) and "already" in say("add", side)
    assert place["channels"] == [60, 61] and "channel" not in place and "general, side" in say("channels")
    assert "archiver channel itself" in say("add", here)
    assert "left out" in say("leave_out", target) and "already left out" in say("leave_out", target)
    # The whole server, except some channels.
    assert "The whole server" in say("setup")
    assert "will be left out" in say("leave_out", side) and place["left_out"] == [61]
    assert "Left out: this archiver channel, side." in say("channels") and "side" in say("status")
    assert "will be archived" in say("add", side) and place["left_out"] == []
    target.permissions_for.return_value.view_channel = False
    target.name = "secret"
    assert "cannot read secret" in say("setup", target) and place["whole"]
    place.clear()
    place["control_channel"] = 50
    assert "No channels are chosen" in say("status")
    person = NS(id=7, name="bo", bot=False)
    assert "Nobody else" in say("people")
    say("allow", person)
    assert bot.settings.get(9)["people"] == {"7": "bo"} and "bo" in say("people")
    assert "Choose a person" in say("allow", NS(id=8, name="x", bot=True))
    assert "no longer" in say("remove", person) and "was not" in say("remove", person)
    assert "Nobody else" in say("people")


def test_settings_are_encrypted(tmp_path):
    key = Fernet.generate_key().decode()
    s = Settings(tmp_path, key)
    s.get(9)["google"] = "TOKEN"
    s.save()
    assert b"TOKEN" not in (tmp_path / "settings.enc").read_bytes()
    assert Settings(tmp_path, key).get(9) == {"google": "TOKEN"}
    with pytest.raises(SettingsError):
        Settings(tmp_path, Fernet.generate_key().decode())


def test_discord_message_conversion():
    import discord
    from unittest.mock import MagicMock
    from archiver.source import convert
    state = MagicMock()
    state._get_guild.return_value = None
    channel = MagicMock(spec=discord.TextChannel, id=5, guild=MagicMock(id=9))
    channel.guild.get_member.return_value = None
    channel.guild._resolve_channel.return_value = None
    state.store_user.side_effect = lambda d, **k: discord.User(state=state, data=d)
    state.get_emoji_from_partial_payload.side_effect = lambda d: d["name"]
    user = {"id": "1", "username": "ann", "discriminator": "0", "avatar": None, "global_name": "Ann"}
    other = {**user, "id": "200000000000000002", "username": "bo", "global_name": "Bo"}
    base = {"author": user, "channel_id": "5", "timestamp": "2026-12-01T10:00:00+00:00", "edited_timestamp": None, "tts": False,
            "mention_everyone": False, "mentions": [], "mention_roles": [], "attachments": [], "embeds": [], "pinned": False}
    data = {**base, "id": "20", "type": 19, "content": "hi <@200000000000000002>", "mentions": [other],
            "message_reference": {"message_id": "10", "channel_id": "5"},
            "referenced_message": {**base, "id": "10", "type": 0, "content": "earlier", "author": other},
            "attachments": [{"id": "7", "filename": "a.png", "size": 3, "url": "https://cdn/a", "proxy_url": "p", "content_type": "image/png", "description": "alt"}],
            "reactions": [{"count": 2, "me": False, "emoji": {"id": None, "name": "👍"}, "count_details": {}, "burst_colors": [], "me_burst": False}],
            "embeds": [{"type": "rich", "title": "T", "fields": [{"name": "n", "value": "v", "inline": False}]},
                       {"type": "video", "url": "https://y/1", "title": "V", "provider": {"name": "Y"}, "video": {"url": "https://y/e"},
                        "thumbnail": {"url": "https://y/t", "proxy_url": "https://images-ext-1.discordapp.net/external/t"}},
                       {"type": "rich", "url": "https://y/1", "image": {"url": "https://y/2", "proxy_url": "https://media.discordapp.net/2"}},
                       {"type": "gifv", "url": "https://g/1", "video": {"url": "https://g/1.mp4", "proxy_url": "https://images-ext-1.discordapp.net/c"},
                        "thumbnail": {"url": "https://g/t", "proxy_url": "https://images-ext-1.discordapp.net/g"}},
                       {"type": "image", "url": "https://z/1", "thumbnail": {"url": "https://z/1", "proxy_url": "http://10.0.0.1/a"}}]}
    out = convert(discord.Message(state=state, channel=channel, data=data))
    assert out["text"] == "hi @Bo" and out["reply"] == {"id": "10", "name": "Bo", "text": "earlier"}
    assert out["attachments"][0]["description"] == "alt" and out["reactions"] == [{"emoji": "👍", "count": 2}]
    card, video, clip, image = out["embeds"]
    assert card == {"type": "rich", "title": "T", "fields": [{"name": "n", "value": "v"}]}
    assert video["site"] == "Y" and [m["url"] for m in video["media"]] == ["https://images-ext-1.discordapp.net/external/t", "https://media.discordapp.net/2"]
    assert clip["media"] == [{"url": "https://images-ext-1.discordapp.net/c"}] and "media" not in image  # Only Discord's own copies.
    assert render.message(out)


class FakeServer:
    """A server with two ordinary channels, a forum, and a channel where people only talk in threads."""
    def __init__(self):
        def m(i, text="hello", **extra):
            return msg(i, f"2026-12-{i // 10:02d}T10:00:00", text, **extra)

        self.messages = {1: [m(10), m(20, attachments=[att(100, "cat.png")])], 2: [m(30)], 3: [], 4: [], 5: [],
                         11: [m(40, "in a thread", attachments=[att(100, "cat.png")])], 31: [m(50, "first post")], 32: [m(60), m(70)], 41: [m(80)], 51: []}
        category = {"category": "Text & chat"}
        self.list = [(1, "general", {"kind": "text", "category": None, "place": [0, 0]}), (2, "app", {"kind": "text", "place": [1, 1], **category}),
                     (3, "help", {"kind": "forum", "place": [1, 2], **category}), (4, "quiet", {"kind": "text", "place": [1, 3], **category}),
                     (5, "empty", {"kind": "text", "place": [1, 4], **category})]
        self.inside = {1: [(11, "Thread / one", [])], 3: [(31, "Question", ["Solved"]), (32, "question", [])], 4: [(41, "Only here", [])], 5: [(51, "silent", [])]}
        self.broken, self.read = {}, []

    def target(self, i, name, about):
        source = FakeSource(self.messages[i], FILES)
        plain = source.messages

        async def messages(after):
            self.read.append(i)
            number = 0
            async for m in plain(after):
                if i in self.broken and number:
                    raise self.broken[i]
                number += 1
                yield m
            if i in self.broken:
                raise self.broken[i]
        source.messages = messages
        return Target(i, name, max([int(m["id"]) for m in self.messages[i]], default=0), source, about)

    async def channels(self, place):
        return [self.target(*c) for c in self.list], ["hidden"]

    async def threads(self, target):
        return [self.target(i, name, {"kind": "thread", "parent": str(target.id), "tags": tags}) for i, name, tags in self.inside.get(target.id, [])]


async def run_server(google, place, server):
    archive = Archive(Drive(google, "R"), place, "Big", 77)
    await archive.open()
    return await archive_server(archive, server, place)


def without_record(tree):
    return {k: v for k, v in tree.items() if k != "Data/record.json"}


def test_whole_server():
    async def t(fake, google):
        place, server = {}, FakeServer()
        report = await run_server(google, place, server)
        assert report.counts == {"messages": 8, "files": 2, "failed": 0, "previews": 0, "changed": 0, "deleted": 0} and report.channels == 5
        assert report.unreadable == ["hidden"] and "hidden" in finished(report)
        root = place["drive"]["root"]
        tree = fake.tree(root)
        check_offline(tree)
        assert {"general/threads/Thread _ one/files/100-cat.png", "general/threads/Thread _ one/all-messages.html", "app 2/index.html",
                "help/threads/Question/index.html", "help/threads/question 32/index.html", "quiet/threads/Only here/2026-12.html"} <= tree.keys()
        assert not any("empty" in k or "silent" in k or k.startswith("help/threads/Question/files") for k in tree)
        index = tree["index.html"].decode()
        assert re.findall("<h2>(.*?)</h2>", index) == ["Channels without a category", "Text &amp; chat"]
        assert re.findall("<li>.*?>([^<]*)</a>, (.*?)</li>", index) == [
            ("general", "2 messages, 1 thread with 1 message"), ("app", "1 message"), ("help", "2 posts with 3 messages"), ("quiet", "1 thread with 1 message")]
        posts = tree["help/index.html"].decode()
        assert posts.index(">question<") < posts.index(">Question<") and "Posts, most recently active first" in posts
        assert "Tags: Solved." in tree["help/threads/Question/index.html"].decode()
        assert [c["name"] for c in script(tree["app/list.js"])[1]] == [
            "general", "Thread / one, thread in general", "app", "help", "Question, thread in help", "question, thread in help", "quiet", "Only here, thread in quiet"]
        # Nothing new: no message list is read from Discord again except those of empty channels, and Drive is hardly used.
        calls, server.read = fake.calls, []
        assert (await run_server(google, place, server)).counts["messages"] == 0
        assert server.read == [5, 51] and fake.calls - calls <= 12 and fake.tree(root) == tree
        # A renamed channel, one more message in a thread, a new channel, and a thread that was deleted.
        server.list[0] = (1, "main", server.list[0][2])
        server.messages[11].append(msg(90, "2026-12-09T10:00:00", "late"))
        server.messages[6] = [msg(95, "2026-12-09T10:00:00")]
        server.list.append((6, "brand-new", {"kind": "voice", "category": None, "place": [0, 1]}))
        server.inside[4] = []
        assert (await run_server(google, place, server)).counts["messages"] == 2
        grown = fake.tree(root)
        check_offline(grown)
        index = grown["index.html"].decode()
        assert '<a href="general/index.html">main</a>, 2 messages, 1 thread with 2 messages' in index and "1 thread with 1 message" in index
        assert index.index("brand-new") < index.index("app</a>") and "late" in grown["general/threads/Thread _ one/2026-12.html"].decode()
        assert "main on Big" in grown["general/index.html"].decode()
    with_google(t)


def test_whole_server_cut_off_anywhere_then_repeated_gives_the_same_archive():
    async def whole(fake, google):
        place = {}
        await run_server(google, place, FakeServer())
        whole.tree, whole.calls = without_record(fake.tree(place["drive"]["root"])), fake.calls

    with_google(whole)

    async def t(fake, google):
        for stop in range(1, whole.calls):
            fake.files, fake.sessions, fake.calls, fake.fail_from, place = {}, {}, 0, stop, {}
            with pytest.raises(DriveError):
                await run_server(google, place, FakeServer())
                raise AssertionError(f"request {stop} was never reached")
            fake.fail_from = None
            await run_server(google, place, FakeServer())
            tree = fake.tree(place["drive"]["root"])
            now = without_record(tree)
            assert now.keys() == whole.tree.keys(), stop
            for k in now:
                assert now[k] == whole.tree[k], (stop, k)
    with_google(t)


def test_a_failing_channel_does_not_stop_the_others():
    import discord

    async def t(fake, google):
        place, server = {}, FakeServer()
        refused = discord.Forbidden(NS(status=403, reason=""), "")
        server.broken = {1: TimeoutError(), 31: refused, 4: ValueError()}
        report = await run_server(google, place, server)
        assert report.failed == ["general", "quiet"] and report.unreadable == ["hidden", "Question"]
        assert "tried again" in finished(report) and len(finished(report)) < 2000
        root = place["drive"]["root"]
        check_offline(fake.tree(root))
        # The next run misses nothing and repeats nothing.
        server.broken = {}
        await run_server(google, place, server)
        tree = fake.tree(root)
        check_offline(tree)
        assert [m["id"] for m in json.loads(tree["Data/1/2026-12.json"])] == ["10", "20"]
        assert [m["id"] for m in json.loads(tree["Data/31/2026-12.json"])] == ["50"]
        # When everything fails, the run stops instead of trying each channel.
        for messages in server.messages.values():
            messages.append(msg(99, "2026-12-09T10:00:00"))
        server.broken = dict.fromkeys(server.messages, TimeoutError())
        with pytest.raises(ArchiveError, match="in a row"):
            await run_server(google, place, server)
    with_google(t)


def test_what_is_read_from_discord():
    import discord
    from unittest.mock import AsyncMock, MagicMock
    kinds = discord.ChannelType
    me = object()

    def channel(i, kind, position, closed=False, category=None, **rights):
        c = MagicMock(id=i, type=kind, position=position, category=category, last_message_id=i * 10, available_tags=[])
        c.name = f"c{i}"
        allowed = {"view_channel": not closed, "read_message_history": True, "connect": True, "manage_threads": False, **rights}
        c.permissions_for.side_effect = lambda who: NS(**allowed)
        c.asked = []

        async def archived(limit, private=False, joined=False):
            c.asked.append((private, joined))
            for n in (3, 1) if not private else (2,):
                yield thread(i * 100 + n, i)
        c.archived_threads = archived
        return c

    def thread(i, parent):
        t = NS(id=i, name=f"t{i}", parent_id=parent, last_message_id=None, _applied_tags=[])
        return t

    category = MagicMock(id=90, position=0, type=kinds.category)
    category.name = "Cat"
    found = [category, channel(1, kinds.text, 5), channel(2, kinds.voice, 0), channel(3, kinds.forum, 1, category=category),
             channel(4, kinds.news, 0, category=category), channel(5, kinds.text, 1, closed=True), channel(6, kinds.text, 0),
             channel(7, kinds.text, 0), channel(8, kinds.voice, 1, connect=False), channel(9, kinds.text, 9, manage_threads=True)]
    guild = MagicMock(me=me)
    guild.fetch_channels = AsyncMock(return_value=found)
    guild.active_threads = AsyncMock(return_value=[thread(103, 1), thread(105, 1), thread(205, 2)])

    async def t():
        server = ServerSource(guild, None)
        targets, unreadable = await server.channels({"control_channel": 6, "whole": True, "left_out": [7]})
        assert [x.id for x in targets] == [1, 9, 2, 4, 3] and unreadable == ["c5", "c8"]
        assert targets[0].newest == 10 and targets[3].about["category"] == "Cat"
        inside = {x.id: [y.id for y in await server.threads(x)] for x in targets}
        assert inside == {1: [101, 102, 103, 105], 9: [901, 902, 903], 2: [205], 4: [401, 403], 3: [301, 303]}
        assert found[1].asked == [(False, False), (True, True)] and found[9].asked == [(False, False), (True, False)]
        assert [x.id for x in (await server.channels({"control_channel": 6, "channel": 3}))[0]] == [3]
        # With an unknown kind of channel in the server, the library's own list is used, but not its message numbers.
        guild.fetch_channels.side_effect, guild.channels = discord.InvalidData(), found
        assert (await server.channels({"channels": [1]}))[0][0].newest is None
    asyncio.run(t())


def test_commands_are_ones_discord_accepts():
    import discord
    from archiver.bot import ArchiveCommands
    tree = discord.app_commands.CommandTree(discord.Client(intents=discord.Intents.none()))
    options = {o["name"]: o for o in ArchiveCommands(NS()).to_dict(tree)["options"]}
    assert set(options) == {"setup", "add", "leave-out", "channels", "allow", "remove", "people", "connect", "run", "automatic", "status", "disconnect"}
    assert sorted(options["add"]["options"][0]["channel_types"]) == [0, 2, 5, 13, 15, 16] and options["add"]["options"][0]["required"]
    assert not options["setup"]["options"][0]["required"]
    assert all(len(o["description"]) <= 100 for o in options.values())


def test_automatic_backups(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from archiver import auto, bot as bot_module
    from archiver.bot import ArchiveCommands, Bot
    HOUR, clock, outcome, started = 3600, [1_800_000_000], [None], []

    async def fake_server(*_):
        started.append(clock[0])
        if isinstance(outcome[0], Exception):
            raise outcome[0]
        return outcome[0]

    monkeypatch.setattr(bot_module.time, "time", lambda: clock[0])
    monkeypatch.setattr(bot_module, "archive_server", fake_server)
    monkeypatch.setattr(bot_module, "ServerSource", MagicMock())
    monkeypatch.setattr(bot_module, "Archive", lambda *a: NS(open=AsyncMock(return_value=False)))
    control = MagicMock(send=AsyncMock())
    guild = MagicMock(id=9, unavailable=False)
    guild.get_channel.return_value = control
    key = Fernet.generate_key().decode()

    async def t():
        def make():
            b = Bot.__new__(Bot)  # Without a Discord connection.
            b.cfg, b.settings = NS(approved_servers=[9]), Settings(tmp_path, key)
            b.running, b.tasks, b.busy, b.google, b.http_client = {}, set(), asyncio.Lock(), None, None
            b.get_guild = lambda i: guild
            return b

        bot = make()
        place = bot.settings.get(9)
        place.update(control_channel=50, whole=True, google="R")

        async def after(seconds, result=None):
            """Moves the clock, lets the bot look at it, and returns (runs started, messages posted)."""
            clock[0] += seconds
            outcome[0] = result or NS(**{"counts": dict.fromkeys(("messages", "files", "failed", "previews", "changed", "deleted"), 0), "unreadable": [], "failed": [], "channels": 1})
            runs, said = len(started), control.send.call_count
            await bot.start_due_runs()
            await bot.start_due_runs()  # A run that is going is not started twice.
            while bot.tasks:
                await asyncio.gather(*bot.tasks)
                await asyncio.sleep(0)
            return len(started) - runs, control.send.call_count - said

        async def say(switch):
            interaction = MagicMock(guild=guild, guild_id=9)
            interaction.response.send_message = AsyncMock()
            commands = ArchiveCommands(bot)
            await commands.automatic.callback(commands, interaction, switch)
            return interaction.response.send_message.call_args.args[0]

        assert await after(0) == (0, 0)  # Off until someone switches them on.
        assert "within ten minutes" in await say("on")
        assert await after(0) == (1, 0) and await after(auto.WEEK - 1) == (0, 0)
        assert f"<t:{clock[0] + 1}:F>" in await say("on")
        # A restart keeps the plan.
        bot = make()
        place = bot.settings.get(9)
        assert await after(1) == (1, 0)
        # Passing trouble stays silent and is tried again. Lasting trouble is posted once a week.
        assert await after(auto.WEEK, TimeoutError()) == (1, 0) and await after(HOUR - 1) == (0, 0)
        assert await after(1, TimeoutError()) == (1, 0)
        assert await after(6 * HOUR, TimeoutError()) == (1, 1)
        assert "Automatic backup: " in control.send.call_args.args[0]
        for day in range(6):
            assert await after(24 * HOUR, TimeoutError()) == (1, 0)
        assert await after(24 * HOUR, TimeoutError()) == (1, 1)
        assert await after(24 * HOUR) == (1, 0) and place["auto"] == {"on": True}
        # A channel that failed means another try soon. A newly unreadable one is posted once.
        partly = NS(counts=dict.fromkeys(("messages", "files", "failed", "previews", "changed", "deleted"), 0), unreadable=[], failed=["general"], channels=1)
        assert await after(auto.WEEK, partly) == (1, 0) and await after(HOUR) == (1, 0)
        closed = NS(counts=partly.counts, unreadable=["secret"], failed=[], channels=1)
        assert await after(auto.WEEK, closed) == (1, 1) and await after(auto.WEEK, closed) == (1, 0)
        # Trouble only a person can solve is posted at once, and again each week until it is solved.
        assert await after(auto.WEEK, DriveFull("Full.")) == (1, 1) and await after(HOUR) == (1, 0)
        assert await after(auto.WEEK, DriveDisconnected("Gone.")) == (1, 1) and "google" not in place
        assert await after(HOUR) == (0, 0) and await after(auto.WEEK) == (0, 1)
        place["google"] = "R"
        assert await after(0) == (1, 0)
        # A run by command is announced and moves the next automatic one.
        clock[0] += auto.WEEK - 5
        said = control.send.call_count
        bot.start_run(control, guild)
        await asyncio.gather(*bot.tasks)
        assert control.send.call_count == said + 1 and await after(10) == (0, 0)
        assert "are off" in await say("off") and await after(5 * auto.WEEK) == (0, 0)
    asyncio.run(t())


def test_edits_and_deletions(monkeypatch):
    import discord
    monkeypatch.setattr(crawl, "PAGE_SIZE", 4)

    def at(days):
        monkeypatch.setattr(crawl, "clock", lambda: NOW + days * DAY)

    async def t(fake, google):
        place, server = {}, FakeServer()
        secret = {"id": "20", "name": "Ann", "text": "the secret"}
        main = server.messages[1]
        main[1]["text"] = "the secret"
        main[1]["embeds"] = [{"type": "link", "title": "Secret card", "url": "https://x.example", "media": [{"url": "pic1"}]}]
        main += [msg(i, f"2026-12-{i - 60}T10:00:00", f"number {i}") for i in range(70, 79)]
        main[3].update(reply=secret, attachments=[att(101, "clip.mp4", type="video/mp4")])
        server.messages[20] = [msg(21, "2026-12-03T10:00:00", "the secret", starter=True), msg(22, "2026-12-03T11:00:00", "answer")]
        server.inside[1].append((20, "A thread", []))
        monkeypatch.setitem(FILES, "pic1", b"PNG")
        try:
            await steps(fake, google, place, server, main)
        finally:
            del FILES["pic1"]

    async def steps(fake, google, place, server, main):
        async def go():
            counts = (await run_server(google, place, server)).counts
            return counts["changed"], counts["deleted"]

        async def erase(there=lambda c, m: False, stop=None):
            async def still(c, m):
                return there(c, m)
            archive = Archive(Drive(google, "R"), place, "Big", 77)
            await archive.open()
            await archive.erase(still)
            return archive.next_erase()

        def page(name):
            return tree[name].decode()

        assert await go() == (0, 0)
        root = place["drive"]["root"]
        before = fake.tree(root)
        assert {"general/files/100-cat.png", "general/files/20-preview-1.png", "general/files/101-clip.mp4"} <= before.keys()
        # An edit, a pin, a renamed person, a deleted message and a removed attachment.
        main[0].update(text="better", edited="2027-01-02T10:00:00+00:00", pinned=True)
        main[4]["text"] = "number 72 with a renamed mention"
        gone = main.pop(1)
        main[2]["attachments"] = []
        assert main[2]["id"] == "71"
        assert await go() == (2, 1)
        tree = fake.tree(root)
        check_offline(tree)
        assert "better" in page("general/2026-12.html") and "Pinned." in page("general/2026-12.html") and "Edited" in page("general/pages/1.js")
        assert "renamed mention" not in "".join(map(str, tree.values()))
        assert "the secret" in page("general/2026-12.html") and "Deleted in Discord. The bot noticed on" in page("general/pages/1.js")
        assert "removed in Discord" in page("general/pages/1.js") and "general/files/101-clip.mp4" in tree
        assert await go() == (0, 0) and without_record(fake.tree(root)) == without_record(tree)
        # A message that turns out to be there after all loses its mark.
        main.insert(1, gone)
        assert (await go())[0] == 1 and "Deleted in Discord" not in "".join(map(str, fake.tree(root).values()))
        del main[1]
        assert await go() == (0, 1)
        # Nothing is erased early, nor if Discord still has the message or will not say.
        at(29.9)
        assert await erase() == NOW + 30 * DAY and b"the secret" in fake.tree(root)["general/2026-12.html"]
        at(30)
        assert await erase(lambda c, m: None) and b"the secret" in fake.tree(root)["general/2026-12.html"]

        snapshot = json.dumps({i: {**f, "data": f["data"].hex(), "versions": [(n, v.hex()) for n, v in f.get("versions", [])]} for i, f in fake.files.items()})

        def go_back():
            fake.files = {i: {**f, "data": bytes.fromhex(f["data"]), "versions": [(n, bytes.fromhex(v)) for n, v in f["versions"]]} for i, f in json.loads(snapshot).items()}

        # Erased everywhere: text, files, the quote in a reply, the copy that starts a thread, and older versions.
        kept = [v for f in fake.files.values() for v in f.get("versions", [])]
        assert any(b"the secret" in v[1] for v in kept)
        start = fake.calls
        assert await erase() is None
        used, tree = fake.calls - start, fake.tree(root)
        check_offline(tree)

        def leftovers():
            return [f["name"] for f in fake.files.values() for data in [f["data"], *(v[1] for v in f.get("versions", []))]
                    if b"the secret" in data or b"Secret card" in data or b"PNG" in data]

        assert leftovers() == [] and not {"general/files/100-cat.png", "general/files/20-preview-1.png", "general/files/101-clip.mp4"} & tree.keys()
        assert "no longer available" in page("general/pages/1.js") and "started from has been deleted" in page("general/threads/A thread/2026-12.html")
        assert "answer" in page("general/threads/A thread/pages/1.js") and "10 messages" in page("general/index.html")
        assert [r[0] for r in script(tree["general/pages/1-search.js"])[1]] == ["10", "70", "71"]
        assert await go() == (0, 0)
        # Cut off at any request and repeated, it ends the same.
        for stop in range(2, used + 1):
            go_back()
            fake.fail_from = fake.calls + stop
            with pytest.raises(DriveError):
                await erase()
            fake.fail_from = None
            assert await erase() is None
            assert leftovers() == [] and without_record(fake.tree(root)) == without_record(tree), stop
        # A page of which nothing is left still opens. Old messages are compared about once a month.
        main[3:7], kept = [], main[3:7]
        assert [m["id"] for m in kept] == ["72", "73", "74", "75"]
        at(60)
        assert await go() == (0, 4)
        main.pop()
        at(67)
        assert await go() == (0, 0)
        at(90)
        assert await go() == (0, 1)
        await erase()
        tree = fake.tree(root)
        check_offline(tree)
        assert "Nothing left on this page" in page("general/pages/2.js") and "number 72" not in "".join(map(str, tree.values()))
    with_google(t)


def test_erasing_runs_by_itself(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from archiver import bot as bot_module
    from archiver.bot import Bot
    erased, following = [], [None]

    async def erase(still_there):
        erased.append(1)

    monkeypatch.setattr(bot_module.time, "time", lambda: NOW)
    monkeypatch.setattr(bot_module, "Archive", lambda *a: NS(open=AsyncMock(), erase=erase, next_erase=lambda: following[0]))

    async def t():
        b = Bot.__new__(Bot)
        b.cfg, b.settings = NS(approved_servers=[9]), Settings(tmp_path, Fernet.generate_key().decode())
        b.running, b.tasks, b.busy, b.google = {}, set(), asyncio.Lock(), None
        b.get_guild = lambda i: MagicMock(id=9, unavailable=False)
        place = b.settings.get(9)
        place.update(control_channel=50, whole=True, google="R", drive={}, erase_at=NOW + 1)

        async def tick():
            await b.start_due_runs()
            await asyncio.gather(*b.tasks)
            await asyncio.sleep(0)
            return len(erased)

        assert await tick() == 0
        place["erase_at"], following[0] = NOW, NOW - 5
        assert await tick() == 0  # No archive yet.
        place["drive"] = {"root": "x"}
        assert await tick() == 1 and place["erase_at"] == NOW + 6 * 3600 and not b.running
        place["erase_at"], following[0] = NOW, None
        assert await tick() == 2 and place["erase_at"] is None and await tick() == 2
    asyncio.run(t())
