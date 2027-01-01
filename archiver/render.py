"""Turns saved messages into plain HTML pages, built for screen readers first.

Structure: one level 1 heading, a level 2 heading per day, a level 3 heading per message.
"""
import json
import re
import unicodedata
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from urllib.parse import quote

STYLE = """
body{font:1.1rem/1.6 system-ui,sans-serif;max-width:50rem;margin:auto;padding:1rem;color:#1a1a1a;background:#fff}
h2{border-bottom:2px solid #767676;margin-top:2.5rem}h3{font-size:1.1rem;margin:1.5rem 0 .25rem}
p{margin:.25rem 0;overflow-wrap:anywhere}img,video{max-width:100%;height:auto}pre{overflow-x:auto;background:#f0f0f0;padding:.5rem}
blockquote{border-left:4px solid #767676;margin:.25rem 0;padding-left:1rem}a{color:#0645ad}a:focus,article:focus{outline:3px solid #b35c00}
label{display:block;margin-top:.75rem}input,select,button{font:inherit;padding:.3rem;max-width:100%}button{margin-top:1rem}
nav[data-pages] li{display:inline-block;margin-right:1rem}.spoken{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
@media(prefers-color-scheme:dark){body{color:#eee;background:#161616}a{color:#8ab4ff}pre{background:#2a2a2a}}
"""
MONTHS = "January February March April May June July August September October November December".split()
DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()


def month_name(month):
    year, number = month.split("-")
    return f"{MONTHS[int(number) - 1]} {year}"


def when(iso):
    return datetime.fromisoformat(iso).astimezone(timezone.utc)


def day_name(t):
    return f"{DAYS[t.weekday()]} {t.day} {MONTHS[t.month - 1]} {t.year}"


def date_time(t):
    return f"{t.day} {MONTHS[t.month - 1]} {t.year} at {t:%H:%M}"


def time_tag(t):
    """A moment in UTC. archive.js rewrites it in the reader's own time zone."""
    return f'<time datetime="{t.isoformat()}">{date_time(t)}</time>'


def page_name(part):
    return part["month"] + (f"-part-{part['number']}" if part["number"] > 1 else "") + ".html"


def page_title(part):
    return month_name(part["month"]) + (f", part {part['number']}" if part["number"] > 1 else "")


def size_words(size):
    for unit in ("bytes", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def count(number, word):
    return f"{number} {word}" + ("" if number == 1 else "s")


def document(title, body, head="", attributes=""):
    return (f'<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>{escape(title)}</title>\n'
            f"<style>{STYLE}</style>\n{head}</head>\n<body{attributes}>\n{body}\n</body>\n</html>\n").encode()


# Text formatting. Everything is escaped first, so nothing in a message can act as HTML.

INLINE = [
    (re.compile(r"&lt;a?:(\w+):\d+&gt;"), r":\1:"),
    (re.compile(r"\|\|(.+?)\|\|"), r"(spoiler: \1)"),
    (re.compile(r"\*\*(.+?)\*\*"), r"<strong>\1</strong>"),
    (re.compile(r"(?<![\w*])\*([^*\s](?:[^*\n]*[^*\s])?)\*(?![\w*])"), r"<em>\1</em>"),
    (re.compile(r"(?<![\w_])_([^_\s](?:[^_\n]*[^_\s])?)_(?![\w_])"), r"<em>\1</em>"),
    (re.compile(r"~~(.+?)~~"), r"(struck out: \1)"),
]
TIMESTAMP = re.compile(r"&lt;t:(-?\d{1,12})(?::\w)?&gt;")
KEEP = re.compile(r"```(?:[\w+-]*\n)?(.+?)```|`([^`\n]+)`|(https?://[^\s<>]+)", re.S)


def timestamp(match):
    try:
        t = datetime.fromtimestamp(int(match[1]), timezone.utc)
    except (ValueError, OSError, OverflowError):
        return match[0]
    return time_tag(t)


def inline(text):
    text = TIMESTAMP.sub(timestamp, escape(text))
    for pattern, replacement in INLINE:
        text = pattern.sub(replacement, text)
    return text


def paragraphs(text):
    out, quoted = [], False
    for line in text.split("\n"):
        is_quote = line.startswith("> ")
        if is_quote != quoted:
            out.append("<blockquote>" if is_quote else "</blockquote>")
            quoted = is_quote
        line = line[2:] if is_quote else line
        if line.strip():
            out.append(f"<p>{line}</p>")
    if quoted:
        out.append("</blockquote>")
    return "\n".join(out)


def rich(text):
    """Message text to HTML. Code and links are set aside so formatting cannot touch them."""
    text = text.replace("\x00", "")
    saved, blocks = [], set()

    def keep(m):
        if m[1] is not None:
            saved.append(f"<pre><code>{escape(m[1].strip(chr(10)))}</code></pre>")
            blocks.add(len(saved) - 1)
            return f"\n\x00{len(saved) - 1}\x00\n"
        if m[2] is not None:
            saved.append(f"<code>{escape(m[2])}</code>")
            return f"\x00{len(saved) - 1}\x00"
        address = m[3].rstrip(".,;:!?'\")*_~|")
        saved.append(f'<a href="{escape(address)}">{escape(address)}</a>')
        return f"\x00{len(saved) - 1}\x00" + m[3][len(address):]

    text = paragraphs(inline_lines(KEEP.sub(keep, text)))
    for i, html in enumerate(saved):
        if i in blocks:
            text = text.replace(f"<p>\x00{i}\x00</p>", html)
        text = text.replace(f"\x00{i}\x00", html)
    return text


def inline_lines(text):
    # Keep the "> " of a quoted line readable by paragraphs() after escaping.
    return "\n".join("> " + inline(line[2:]) if line.startswith("> ") else inline(line) for line in text.split("\n"))


def emoji_words(emoji):
    names = [unicodedata.name(c, "").lower() for c in emoji if c not in "\ufe0f\u200d"]
    return " ".join(n for n in names if n) if names and all(names) else emoji


def attachment(a):
    name, size = escape(a["name"]), size_words(a["size"])
    if a.get("removed"):
        return attachment({**a, "removed": None}) + '\n<p class="after">This attachment was removed in Discord. It is erased from this archive 30 days after the bot noticed.</p>'
    if not a.get("file"):
        return f"<p class=\"after\">Attachment not saved: {name}, {size}. Reason: {escape(a.get('problem', 'unknown'))}</p>"
    href, kind = "files/" + quote(a["file"]), a.get("type") or ""
    link = f'<p class="after"><a href="{href}">Open {name}, {size}</a></p>'
    if kind.startswith("image/"):
        alt = a.get("description") or f"Image {a['name']}, no description given"
        return f'<p class="after"><img src="{href}" alt="{escape(alt)}" loading="lazy"></p>\n{link}'
    label = escape(a.get("description") or a["name"])
    if kind.startswith(("audio/", "video/")):
        tag = kind[:5]
        return f'<p class="after"><{tag} controls preload="none" src="{href}" aria-label="{tag.title()}: {label}"></{tag}></p>\n{link}'
    return link


def web_link(url, text):
    return f'<a href="{escape(url)}">{escape(text)}</a>' if (url or "").startswith(("http://", "https://")) else escape(text)


def embed(e):
    """A link preview or a bot's card, laid out like Discord's. data-say is its short form for screen readers."""
    title, site, kind = e.get("title"), e.get("site"), "Link preview" if e.get("url") else "Card"
    name = title or e.get("author") or site or "link"
    out = [f"<p>{kind}{' from ' + escape(site) if site else ''}</p>"]
    if e.get("author"):
        out.append(f"<p>{web_link(e.get('author_url'), e['author'])}</p>")
    if title or e.get("url"):
        out.append(f"<p><strong>{web_link(e.get('url'), title or e['url'])}</strong></p>")
    if e.get("description"):
        out.append(rich(e["description"]))
    out += [f"<p><strong>{escape(f['name'])}</strong></p>\n{rich(f['value'])}" for f in e.get("fields", [])]
    shown = []
    for x in e.get("media", []):
        href, clip = "files/" + quote(x.get("file") or ""), (x.get("file") or "").endswith((".mp4", ".webm"))
        if not x.get("file"):
            out.append(f"<p>The preview picture could not be saved. Reason: {escape(x.get('problem', 'unknown'))}</p>")
        elif clip:
            out.append(f'<p><video controls loop muted preload="metadata" src="{href}" aria-label="Clip: {escape(name)}"></video></p>')
        else:
            out.append(f'<p><img src="{href}" alt="Preview picture: {escape(name)}" loading="lazy"></p>')
        shown += ["clip" if clip else "picture"] if x.get("file") else []
    online = e.get("type") == "video" and e.get("url")
    if online:
        out.append(f"<p>{web_link(e['url'], 'Play the video online')}</p>")
    last = [escape(e["footer"])] if e.get("footer") else []
    if e.get("time"):
        last.append(time_tag(when(e["time"])))
    if last:
        out.append(f"<p>{', '.join(last)}</p>")
    about = " ".join((e.get("description") or "").split())
    say = [f"{kind}{' from ' + site if site else ''}: {name if name != site else e.get('url', name)}", e.get("author") if title else None,
           about if len(about) <= 150 else about[:150].rsplit(" ", 1)[0] + "…", *(f"{f['name']}: {f['value']}" for f in e.get("fields", [])[:3]),
           "With a " + " and a ".join(dict.fromkeys(shown)) if shown else None, "The video plays online" if online else None]
    color = f' style="border-color:#{e["color"]:06x}"' if isinstance(e.get("color"), int) else ""
    spoken = " ".join(t if t[-1] in ".!?…:" else t + "." for t in say if t)
    return f'<blockquote class="after" data-say="{escape(spoken)}"{color}>\n' + "\n".join(out) + "\n</blockquote>"


def message(m):
    t = when(m["time"])
    author = escape(m["author"]["name"]) + (" (bot)" if m["author"].get("bot") else "")
    out = [f'<article id="m{m["id"]}">', f'<h3><span class="author">{author}</span>, {time_tag(t)}</h3>']
    if m.get("deleted"):
        out.append(f'<p class="reply">Deleted in Discord. The bot noticed on {time_tag(when(m["deleted"]))} and erases it from this archive 30 days after that.</p>')
    if "reply" in m:
        r = m["reply"]
        about = f"In reply to {escape(r['name'])}: {escape(r['text'])}" if r.get("name") else "In reply to a message that is no longer available"
        out.append(f'<p class="reply">{about}</p>')
    if m.get("text"):
        out.append(rich(m["text"]))
    if m.get("forwarded"):
        out.append("<p>Forwarded message:</p>\n<blockquote>\n" + rich(m["forwarded"]) + "\n</blockquote>")
    out += [attachment(a) for a in m.get("attachments", [])]
    out += [embed(e) for e in m.get("embeds", [])]
    if m.get("stickers"):
        out.append('<p class="after">Sticker: ' + escape(", ".join(m["stickers"])) + "</p>")
    if m.get("poll"):
        p = m["poll"]
        out.append(f"<p>Poll: {escape(p['question'])}</p>\n<ul>" + "".join(
            f"<li>{escape(a['text'])}, {count(a['votes'], 'vote')}</li>" for a in p["answers"]) + "</ul>")
    notes = []
    if m.get("edited"):
        e = when(m["edited"])
        notes.append(f"Edited {time_tag(e)}.")
    if m.get("pinned"):
        notes.append("Pinned.")
    if m.get("reactions"):
        notes.append("Reactions: " + ", ".join(f"{r['count']} {escape(emoji_words(r['emoji']))}" for r in m["reactions"]) + ".")
    if notes:
        out.append('<p class="after">' + " ".join(notes) + "</p>")
    out.append("</article>")
    return "\n".join(x for x in out if x)


def links(previous, following):
    out = ['<li><a href="index.html">All pages of this channel</a></li>']
    if previous:
        out.append(f'<li><a href="{page_name(previous)}">Previous page: {page_title(previous)}</a></li>')
    if following:
        out.append(f'<li><a href="{page_name(following)}">Next page: {page_title(following)}</a></li>')
    return "<ul>" + "".join(out) + "</ul>"


ZONE = '<span class="zone">Times are in UTC.</span>'


def days(messages):
    """Messages under a heading for each day. Erased ones keep their place in the data but are not shown."""
    out, day = [], None
    if messages and all(m.get("erased") for m in messages):
        t = when(messages[0]["time"])
        return (f'<h2>{day_name(t)}</h2>\n<article id="m{messages[0]["id"]}">\n<h3><span class="author">Nothing left on this page</span>, {time_tag(t)}</h3>\n'
                "<p>Every message that was here was deleted in Discord and has been erased.</p>\n</article>")
    for m in messages:
        if m.get("erased"):
            continue
        name = day_name(when(m["time"]))
        if name != day:
            day = name
            out.append(f"<h2>{day}</h2>")
        out.append(message(m))
    return "\n".join(out)


def up(channel):
    """The way from a channel's folder back to the top of the archive. Threads sit two folders deeper."""
    return "../" * (channel["folder"].count("/") + 1)


def channel_page(channel, part, messages, previous=None, following=None):
    title = f"{channel['name']}, {page_title(part)}"
    nav = links(previous, following)
    out = [f'<nav aria-label="Pages">{nav}</nav>', "<main>", f"<h1>{escape(title)}</h1>",
           f"<p>{count(sum(not m.get('erased') for m in messages), 'message')}. {ZONE} Each day is a level 2 heading and each message a level 3 heading.</p>"]
    out += ['<div id="days">', days(messages), "</div>", "</main>", f'<nav aria-label="Pages, repeated at the end">{nav}</nav>']
    return document(title, "\n".join(out), f'<script src="{up(channel)}app/archive.js"></script>\n')


# The page with all messages and the search page. Both are filled in by assets/archive.js in the reader's browser.

ALL_PAGE = "all-messages.html"
LOOK = 3  # Raise this when saved pages need to be made again. Each channel is then refreshed once, from its saved data.
APP = (Path(__file__).parent / "assets" / "archive.js").read_bytes()


def data_script(key, value):
    # The two line separators are escaped because older browsers end a script line at them.
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return f"ARCHIVE_DATA({json.dumps(key)},{text});\n".encode()


def page_script(channel_id, number, messages):
    return data_script(f"page {channel_id} {number}", days(messages))


def search_script(channel_id, number, messages):
    return data_script(f"search {channel_id} {number}", [search_row(m) for m in messages if not m.get("erased")])


def search_row(m):
    """What the search needs to know about a message. The letters are listed as HAS in archive.js."""
    files, embeds, poll = m.get("attachments", []), m.get("embeds", []), m.get("poll")
    texts = [m.get("text"), m.get("forwarded"), *(e.get(k) for e in embeds for k in ("site", "author", "title", "description", "footer")),
             *(f[k] for e in embeds for f in e.get("fields", []) for k in ("name", "value")),
             *([poll["question"], *(a["text"] for a in poll["answers"])] if poll else []), *(a.get("description") for a in files)]
    text = re.sub(r"<a?(:\w+:)\d+>", r"\1", " ".join(t for t in texts if t))
    kinds = {(a.get("type") or "").partition("/")[0] for a in files}
    has = "".join(letter for letter, true in (
        ("i", "image" in kinds), ("v", "video" in kinds), ("s", "audio" in kinds), ("f", files), ("l", re.search(r"https?://", text)),
        ("e", embeds), ("o", poll), ("k", m.get("stickers")), ("p", m.get("pinned"))) if true)
    return [m["id"], when(m["time"]).strftime("%Y-%m-%dT%H:%M"), m["author"]["name"], text, has, [a["name"] for a in files]]


def list_script(channels):
    """The list of channels, with the first message and its day for each page of messages."""
    def name(c):
        parent = channels.get(str(c.get("parent")))
        return f"{c['name']}, thread in {parent['name']}" if parent else c["name"]

    return data_script("list", [{"id": i, "name": name(c), "folder": c["folder"], "parent": str(c.get("parent") or ""),
                                 "pages": [[p["from"], p["day"]] for p in c.get("pages", [])]} for i, c in channels.items()])


def keys_help(item):
    return (f"<details><summary>Keyboard help</summary>\n<p>With NVDA, switch to focus mode first, with NVDA+Space. Browse mode and its heading keys work too.</p>\n"
            f"<ul><li>Up and Down Arrow: previous and next {item}, carrying on into the next page.</li>"
            f"<li>Tab: the links and players of the {item} you are on.</li>"
            "<li>Page Up and Page Down: previous and next page.</li><li>Home and End: first and last page.</li></ul>\n</details>")


def viewer(title, app, body, channel_id=""):
    channel = f' data-channel="{channel_id}"' if channel_id else ""
    return document(title, body, f'<script src="{app}/archive.js"></script>\n', f' data-app="{app}"{channel}')


NEEDS_SCRIPT = "<noscript><p>This page needs JavaScript. The pages by month work without it.</p></noscript>"
PAGER = ('<p id="note"></p>\n<nav data-pages aria-label="Pages"></nav>\n<div id="messages"></div>\n'
         '<nav data-pages aria-label="Pages, repeated at the end"></nav>\n<p id="status" role="status"></p>')


def all_page(channel, channel_id):
    title, top = f"{channel['name']}, all messages", up(channel)
    return viewer(title, top + "app", f"""<nav aria-label="Archive"><ul><li><a href="index.html">All pages of this channel</a></li></ul></nav>
<main>
<h1>{escape(title)}</h1>
<form role="search" action="{top}search.html">
<input type="hidden" name="channel" value="{channel_id}">
<label for="words">Search this channel</label> <input id="words" name="words" type="search">
<button>Search</button> <a href="{top}search.html">Search with more options</a>
</form>
{keys_help("message")}
<p>The newest messages are at the bottom of the last page. Page 1 has the oldest. {ZONE}</p>
{NEEDS_SCRIPT}
{PAGER}
</main>""", channel_id)


def search_page(server):
    title = f"Search {server}"
    kinds = "".join(f'<option value="{k}">{label}</option>' for k, label in (
        ("", "Anything"), ("image", "An image"), ("video", "A video"), ("sound", "A sound"), ("file", "Any attached file"), ("link", "A link"), ("embed", "A link preview"),
        ("poll", "A poll"), ("sticker", "A sticker"), ("pinned", "Pinned messages only")))
    return viewer(title, "app", f"""<nav aria-label="Archive"><ul><li><a href="index.html">All channels</a></li></ul></nav>
<main>
<h1>{escape(title)}</h1>
<form role="search" id="search">
<label for="words">Words</label> <input id="words" name="words" type="search">
<label for="from">From this person</label> <input id="from" name="from">
<label for="mentions">Mentions this person</label> <input id="mentions" name="mentions">
<label for="channel">Channel</label> <select id="channel" name="channel"><option value="">All channels</option></select>
<label for="has">Contains</label> <select id="has" name="has">{kinds}</select>
<label for="after">After this date</label> <input id="after" name="after" type="date">
<label for="before">Before this date</label> <input id="before" name="before" type="date">
<label for="order">Order</label> <select id="order" name="order"><option value="">Newest first</option><option value="oldest">Oldest first</option></select>
<button>Search</button>
</form>
<details><summary>Typing filters instead</summary>
<p>You can type filters in the Words field, as in Discord. For example: from:ann in:general has:image before:2026-12-31 "exact words".</p>
</details>
{keys_help("result")}
{NEEDS_SCRIPT}
<h2 id="results" hidden></h2>
{PAGER}
</main>""")


def left(part):
    return part["count"] - part.get("erased", 0)


def total(channel):
    return sum(map(left, channel["parts"]))


def channel_index(server, channel, threads):
    parts, top, forum = channel["parts"], up(channel), channel.get("kind") == "forum"
    title = f"{channel['name']} on {server}"
    back = f'<li><a href="{top}index.html">All channels</a></li>'
    if channel.get("parent"):
        back = '<li><a href="../../index.html">The channel this thread is in</a></li>' + back
    out = [f'<nav aria-label="Archive"><ul>{back}</ul></nav>', "<main>", f"<h1>{escape(title)}</h1>"]
    if channel.get("tags"):
        out.append(f"<p>Tags: {escape(', '.join(channel['tags']))}.</p>")
    if parts:
        months = "".join(f'<li><a href="{page_name(p)}">{page_title(p)}</a>, {count(left(p), "message")}</li>' for p in reversed(parts))
        out.append(f"<p>{count(total(channel), 'message')}.</p>")
        if channel.get("pages"):  # Not there yet if the first run was cut off.
            out.append(f'<ul><li><a href="{ALL_PAGE}">All messages, opening at the newest</a></li>'
                f'<li><a href="{top}search.html">Search</a></li></ul>')
        out += ["<h2>By month, newest first</h2>", f"<ul>{months}</ul>"]
    if threads:
        items = "".join(f'<li><a href="threads/{quote(t["folder"].rpartition("/")[2])}/index.html">{escape(t["name"])}</a>, {count(total(t), "message")}</li>'
                        for t in sorted(threads, key=lambda t: -t["last"]))
        out += [f"<h2>{'Posts' if forum else 'Threads'}, most recently active first</h2>", f"<ul>{items}</ul>"]
    elif forum:
        out.append("<p>No posts.</p>")
    return document(title, "\n".join(out + ["</main>"]))


def server_index(server, channels):
    """Channels in the order Discord shows them, under a heading for each category."""
    title, groups, threads = f"Archive of {server}", {}, {}
    loose = "Channels without a category" if any(c.get("category") for c in channels.values()) else "Channels"
    for c in channels.values():
        if c.get("parent"):
            held = threads.setdefault(str(c["parent"]), [0, 0])
            held[0] += 1
            held[1] += total(c)
    for i, c in sorted(channels.items(), key=lambda x: x[1].get("place") or [0]):
        if c.get("parent"):
            continue
        word, extra = "post" if c.get("kind") == "forum" else "thread", threads.get(i)
        amounts = ([count(total(c), "message")] if c["parts"] else []) + ([f"{count(extra[0], word)} with {count(extra[1], 'message')}"] if extra else [])
        groups.setdefault(c.get("category") or loose, []).append(
            f'<li><a href="{quote(c["folder"])}/index.html">{escape(c["name"])}</a>, {", ".join(amounts) or "empty"}</li>')
    lists = "\n".join(f"<h2>{escape(name)}</h2>\n<ul>{''.join(items)}</ul>" for name, items in groups.items())
    return document(title, f'<main>\n<h1>{escape(title)}</h1>\n<p><a href="search.html">Search all channels</a></p>\n{lists}\n</main>')


READ_ME = """How to read this archive

1. In Google Drive, download the whole archive folder. Drive sends it as a zip file.
2. A large archive can arrive as several zip files. Extract all of them into the same place.
3. Open the extracted folder, then open index.html. It opens in your web browser and works without internet.

Opening index.html from inside the zip file, without extracting it first, will not work properly.
The Data folder belongs to the archive bot. Please do not delete it in Google Drive.
A message deleted in Discord stays here, marked as deleted, for 30 days after the bot notices. Then it is erased.
Copies you have downloaded do not change. Download the folder again to get the newest version.
You can move or rename the archive folder in Google Drive. The bot still finds it and carries on.
"""
