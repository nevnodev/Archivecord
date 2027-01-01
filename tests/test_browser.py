"""Opens a finished archive from a folder in a real browser and uses it with the keyboard only."""
import asyncio
import os
import shutil
from pathlib import Path

import pytest
from aiohttp import ClientSession
from aiohttp.test_utils import TestServer

import archiver.crawl as crawl
from archiver.crawl import Archive
from archiver.drive import Drive, Google
from tests.fakes import FakeGoogle, FakeSource, att, msg

playwright = pytest.importorskip("playwright.sync_api")
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")


def day(i):
    return f"2026-{1 + i // 28:02}-{1 + i % 28:02}T10:00:00"


@pytest.fixture(scope="module")
def folder(tmp_path_factory):
    out = tmp_path_factory.mktemp("Discord archive & more #1")
    general = [msg(1000 + i, day(i), f"message {i}") for i in range(125)]
    general[60]["attachments"] = [att(1, "cat.png", description="A sleeping cat"), att(2, "talk.mp3", type="audio/mpeg")]
    general[60]["reply"] = {"name": "Bo", "text": "show me"}
    general[80].update(text="https://v.example/1", embeds=[{"type": "video", "title": "A song", "url": "https://v.example/1", "site": "VideoSite",
                                                            "description": "Live", "media": [{"url": "pic"}]}])
    general[70].update(text="Hello @Bo <script>document.title='broken'</script> see https://example.org", author={"id": "2", "name": "Zoë", "bot": False})
    side = [msg(5000 + i, day(i), f"side {i}") for i in range(3)]

    async def build():
        fake, place = FakeGoogle(), {}
        async with TestServer(fake.app()) as server, ClientSession() as http:
            url = str(server.make_url("")).rstrip("/")
            archive = Archive(Drive(Google(http, "i", "s", url, url), "R"), place, "Test", 77)
            await archive.open()
            await archive.update(5, "general", FakeSource(general, {"u1": PNG, "u2": b"x", "pic": PNG}))
            await archive.update(6, "side talk", FakeSource(side, {}))
            await archive.update(7, "Trip #2", FakeSource([msg(6000, "2026-02-10T10:00:00", "packing list")], {}), kind="thread", parent="6")
        for path, data in fake.tree(place["drive"]["root"]).items():
            target = out / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

    before, crawl.PAGE_SIZE = crawl.PAGE_SIZE, 10
    try:
        asyncio.run(build())
    finally:
        crawl.PAGE_SIZE = before
    return out


@pytest.fixture(scope="module")
def browser():
    found = os.environ.get("CHROMIUM") or next(map(str, Path("/opt/pw-browsers").glob("chromium-*/chrome-linux*/chrome")), None) or shutil.which("chromium")
    with playwright.sync_playwright() as p:
        b = p.chromium.launch(executable_path=found)
        yield b
        b.close()


@pytest.fixture
def page(browser):
    p = browser.new_page(timezone_id="America/New_York")
    p.set_default_timeout(5000)
    problems = []
    p.on("pageerror", lambda e: problems.append(str(e)))
    yield p
    p.close()
    assert not problems


def at(page, element_id):
    page.wait_for_function("id => document.activeElement.id === id", arg=element_id)


def spoken(page):
    """The name a screen reader is given for the element in focus."""
    tree = page.context.new_cdp_session(page).send("Accessibility.getFullAXTree")["nodes"]
    return next(n["name"]["value"] for n in reversed(tree) if any(p["name"] == "focused" and p["value"].get("value") for p in n.get("properties", [])))


def press(page, *keys):
    for k in keys:
        page.keyboard.press(k)


def test_messages_by_keyboard(folder, page):
    page.goto((folder / "general/index.html").as_uri())
    page.get_by_role("link", name="All messages").click()
    at(page, "m1124")  # The newest message of the newest page.
    assert spoken(page) == "Page 13 of 13. Ann <b>. message 124. 13 May 2026 at 06:00."
    press(page, "ArrowDown")
    assert page.inner_text("#status") == "This is the newest message."
    press(page, "ArrowUp")
    at(page, "m1123")
    assert spoken(page) == "Ann <b>. message 123. 12 May 2026 at 06:00."  # The page number is not repeated.
    press(page, "ArrowUp", "ArrowUp", "ArrowUp")
    at(page, "m1120")
    press(page, "ArrowUp")  # Carries on into the older page, at its newest message.
    at(page, "m1119")
    assert spoken(page).startswith("Page 12 of 13. ")
    press(page, "ArrowDown")
    at(page, "m1120")
    press(page, "PageUp")
    at(page, "m1119")
    press(page, "Home")
    at(page, "m1000")
    press(page, "PageUp")
    assert page.inner_text("#status") == "This is the oldest message."
    press(page, "PageDown")
    at(page, "m1010")
    press(page, "End")
    at(page, "m1124")
    assert page.locator("#messages h2").count() == 5 and page.locator("#messages h3").count() == 5  # Browse mode headings.


def test_tab_stays_with_the_message_in_focus(folder, page):
    page.goto((folder / "general/all-messages.html").as_uri() + "#m1060")
    at(page, "m1060")
    assert spoken(page) == ("Page 7 of 13. Ann <b>. message 60. In reply to Bo: show me. Image: A sleeping cat. Audio: talk.mp3. "
                            "5 March 2026 at 05:00.")
    assert page.locator("[aria-labelledby]").count() == 0  # Firefox ignores a message that is labelled by itself.
    focused = "document.activeElement.getAttribute('href') || document.activeElement.tagName"
    press(page, "Tab")
    assert page.evaluate(focused) == "files/1-cat.png"
    press(page, "Tab")
    assert page.evaluate(focused) == "AUDIO"
    press(page, "ArrowDown", "ArrowUp")  # These belong to the player.
    assert page.evaluate(focused) == "AUDIO"
    page.locator("#m1060 a").last.focus()
    press(page, "ArrowDown")
    at(page, "m1061")
    press(page, "Tab")  # No links in this message, so Tab leaves the list instead of jumping to another message.
    assert page.evaluate("!!document.activeElement.closest('nav')")
    page.goto((folder / "general/all-messages.html").as_uri() + "#m1070")
    at(page, "m1070")
    assert "<script>" in page.inner_text("#m1070") and page.title() == "general, all messages"


def test_link_preview_card(folder, page):
    page.goto((folder / "general/all-messages.html").as_uri() + "#m1080")
    at(page, "m1080")
    assert spoken(page).startswith("Page 9 of 13. Ann <b>. https://v.example/1. Link preview from VideoSite: A song. Live. With a picture. The video plays online. ")
    press(page, "Tab", "Tab")
    assert page.evaluate("document.activeElement.textContent") == "A song"
    assert page.locator("#m1080 img").evaluate("async i => { i.loading = 'eager'; await i.decode(); return i.naturalWidth; }") == 1


def test_days_follow_local_time(folder, browser):
    context = browser.new_context(timezone_id="Pacific/Auckland")
    p = context.new_page()
    p.goto((folder / "general/2026-01.html").as_uri())
    assert p.locator("h2").first.inner_text() == "Thursday 1 January 2026" and "1 January 2026 at 23:00" in p.inner_text("#m1000")
    context.close()
    context = browser.new_context(timezone_id="Pacific/Kiritimati")  # 14 hours ahead, so 10:00 UTC is the next day.
    p = context.new_page()
    p.goto((folder / "general/2026-01.html").as_uri())
    assert p.locator("h2").first.inner_text() == "Friday 2 January 2026"
    p.goto((folder / "search.html").as_uri() + "?words=on:2026-01-02")
    p.wait_for_function("document.activeElement.id === 'r1'")
    assert "2 messages found" in p.inner_text("#results") and "2 January 2026 at 00:00" in p.inner_text("#r1")
    context.close()


def test_page_links_and_wheel(folder, page):
    page.goto((folder / "general/all-messages.html").as_uri())
    at(page, "m1124")
    nav = page.locator("nav[data-pages]").first
    nav.get_by_role("link", name="Page 2", exact=True).click()
    at(page, "m1019")
    nav.get_by_role("link", name="Page 11", exact=True).click()
    nav.get_by_role("link", name="Previous page").click()
    nav.get_by_role("link", name="Previous page").click()
    nav.get_by_role("link", name="Previous page").click()
    at(page, "m1079")
    words = nav.locator("li").all_inner_texts()
    assert [w.split("\n")[-1].strip("…") for w in words] == ["First page", "Previous page", "1", "2", "3", "Pages 4 to 6 are not listed", "7", "Page 8",
                                                "9", "10", "11", "12", "13", "Next page", "Last page"]
    assert nav.locator("[aria-current=page]").inner_text() == "Page 8" and nav.get_by_role("link", name="not listed").count() == 0
    page.evaluate("scrollTo(0, 0)")
    page.wait_for_function("scrollY === 0")
    page.mouse.wheel(0, -100)
    at(page, "m1069")
    assert page.evaluate("scrollY") > 0


def test_typing_in_a_field_is_left_alone(folder, page):
    page.goto((folder / "general/all-messages.html").as_uri())
    at(page, "m1124")
    page.fill("#words", "message 60")
    press(page, "Home", "ArrowUp", "PageUp", "End")
    assert page.evaluate("document.activeElement.id") == "words"
    press(page, "Enter")
    at(page, "r1")
    assert "search.html" in page.url and spoken(page) == "1 message found, page 1 of 1. Ann <b> in general. message 60 A sleeping cat. Attachments: cat.png, talk.mp3. 5 March 2026 at 05:00."
    assert page.input_value("#words") == "message 60" and page.input_value("#channel") == "5"
    press(page, "Enter")
    at(page, "m1060")
    page.go_back()
    at(page, "r1")


@pytest.mark.parametrize("query,expected", [
    ("words=message", "123 messages found"), ("words=from:zoë", "1 message found"), ("mentions=bo", "1 message found"),
    ("words=has:image", "1 message found"), ("words=videosite+has:embed", "1 message found"), ("has=link", "2 messages found"), ("words=in:side", "4 messages found"), ("channel=6", "4 messages found"), ("channel=7", "1 message found"), ("words=in:trip", "1 message found"),
    ("channel=6&words=message", "No messages found"), ('words="sleeping cat"', "1 message found"), ("words=talk.mp3", "1 message found"),
    ("before=2026-01-03", "4 messages found"), ("after=2026-05-01", "12 messages found"), ("words=on:2026-01-01", "2 messages found"),
    ("words=before:tomorrow", "Type dates as year, month and day"), ("words=has:cheese", "was not understood"),
])
def test_search(folder, page, query, expected):
    page.goto((folder / "search.html").as_uri() + "?" + query.replace("#", "%23"))
    page.wait_for_function("['ARTICLE', 'H2'].includes(document.activeElement.tagName)")
    assert expected in page.inner_text("#results") and "could not" not in page.inner_text("#results")


def test_result_pages_and_missing_files(folder, page):
    page.goto((folder / "search.html").as_uri() + "?words=message")
    at(page, "r1")
    assert "message 124" in page.inner_text("#r1")
    press(page, "PageDown")
    at(page, "r26")
    press(page, "ArrowUp")
    at(page, "r25")
    press(page, "End")
    at(page, "r123")
    lost = folder / "general/pages/3-search.js"
    kept = lost.read_bytes()
    lost.unlink()
    try:
        page.goto((folder / "search.html").as_uri() + "?words=message&order=oldest")
        at(page, "r1")
        assert "113 messages found" in spoken(page) and "extract all of them" in spoken(page)
    finally:
        lost.write_bytes(kept)


def test_threads_open_and_lead_back(folder, page):
    page.goto((folder / "index.html").as_uri())
    page.click("text=side talk")
    page.click("text=Trip #2")
    page.click("text=All messages")
    at(page, "m6000")
    page.fill("input[type=search], #words", "packing")
    press(page, "Enter")
    at(page, "r1")
    assert "Trip #2, thread in side talk" in page.inner_text("#r1")
    press(page, "Enter")
    at(page, "m6000")
    page.goto((folder / "side talk/threads/Trip _2/index.html").as_uri())
    page.click("text=The channel this thread is in")
    assert page.inner_text("h1") == "side talk on Test"
