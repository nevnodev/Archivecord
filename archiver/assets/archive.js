// Runs inside the downloaded archive, straight from a folder, without internet or a web server.
// It fills in all-messages.html in each channel folder and search.html at the top, and puts every page in local time.
"use strict";
const byId = id => document.getElementById(id);
const make = (tag, props = {}, ...children) => {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...children);
  return e;
};
const say = text => { byId("status").textContent = text; };
const MISSING = "If the download came as several zip files, extract all of them into the same place.";
const MONTHS = "January February March April May June July August September October November December".split(" ");
const DAYS = "Sunday Monday Tuesday Wednesday Thursday Friday Saturday".split(" ");
const path = folder => folder.split("/").map(encodeURIComponent).join("/");
const newer = (a, b) => a.length - b.length || (a < b ? -1 : a > b ? 1 : 0); // Compares message IDs, which are too long for numbers.

// Times are saved in UTC and shown in the time zone of the reader's computer.
const two = n => String(n).padStart(2, "0");
const dateOf = t => `${t.getDate()} ${MONTHS[t.getMonth()]} ${t.getFullYear()}`;
const dateTime = t => `${dateOf(t)} at ${two(t.getHours())}:${two(t.getMinutes())}`;
const isoDay = t => `${t.getFullYear()}-${two(t.getMonth() + 1)}-${two(t.getDate())}`;
function localize(box) {
  box.querySelectorAll("time[datetime]").forEach(e => { e.textContent = dateTime(new Date(e.dateTime)); });
  box.querySelectorAll("h2").forEach(e => e.remove());
  let day = "";
  for (const article of box.querySelectorAll("article")) {
    const t = new Date(article.querySelector("h3 time").dateTime), name = `${DAYS[t.getDay()]} ${dateOf(t)}`;
    if (name !== day) article.before(make("h2", { textContent: name }));
    day = name;
  }
}

// Pages of a local folder cannot fetch files, but they can load scripts. Each data file calls ARCHIVE_DATA.
const waiting = {};
window.ARCHIVE_DATA = (key, value) => { waiting[key] = value; };
const load = (address, key) => new Promise((done, failed) => {
  const s = make("script", { src: address });
  s.onload = () => { s.remove(); const v = waiting[key]; delete waiting[key]; v === undefined ? failed(Error(key)) : done(v); };
  s.onerror = () => { s.remove(); failed(Error(address)); };
  document.head.append(s);
});

// What a screen reader says for a message in focus: author, text, what it replies to, attachments, notes, then date and time.
// It is set as plain text, because Firefox gives no name to an element that is labelled by itself.
function spoken(article) {
  const head = article.querySelector("h3"), time = head.querySelector("time"), reply = [], text = [], after = [];
  let media = false; // A picture or player is followed by a link to the same file, which need not be read twice.
  for (const e of article.children) {
    if (e === head) continue;
    if (e.dataset.say) { after.push(e.dataset.say); media = false; continue; }
    const seen = e.querySelector("img, audio, video"), to = e.matches(".reply") ? reply : e.matches(".after") || after.length ? after : text;
    if (seen) to.push(seen.getAttribute("aria-label") || seen.alt.replace(/^(?!Image )/, "Image: "));
    else if (!media || !e.querySelector("a")) to.push(e.innerText);
    media = !!seen;
  }
  return [(head.querySelector(".author") || head).textContent, ...text, ...reply, ...after, time ? time.textContent : ""]
    .map(t => t.replace(/\s+/g, " ").trim()).filter(Boolean).map(t => /[.!?…:]$/.test(t) ? t : t + ".").join(" ");
}

// Shows one page of messages at a time and moves through them by keyboard.
// options: total, show(n) puts page n into #messages, note(n) is spoken with the first message, ends = [oldest, newest] wording.
class Pager {
  constructor(options) {
    Object.assign(this, options);
    this.page = 0;
    this.current = null;
    this.busy = false;
    this.box = byId("messages");
    document.addEventListener("keydown", e => this.key(e));
    this.box.addEventListener("focusin", e => this.select(e.target.closest("article")));
    let last = -1000;
    document.addEventListener("wheel", e => {
      const top = scrollY <= 0, bottom = innerHeight + scrollY >= document.documentElement.scrollHeight - 2;
      if (e.ctrlKey || e.timeStamp - last < 700 || !(e.deltaY < 0 ? top : bottom)) return;
      const n = this.page + (e.deltaY < 0 ? -1 : 1);
      if (n < 1 || n > this.total) return;
      last = e.timeStamp;
      this.go(n);
    }, { passive: true });
  }

  // `where` is "first", "last" or a message's element ID. Left out, it is the edge nearest to the page being left.
  async go(n, where = n < this.page ? "last" : "first") {
    if (this.busy) return;
    this.busy = true;
    try {
      if (n !== this.page) {
        await this.show(n);
        this.page = n;
        this.current = null;
        for (const a of this.items()) {
          a.tabIndex = -1;
          a.setAttribute("aria-label", spoken(a));
          this.controls(a, -1);
        }
        document.querySelectorAll("nav[data-pages]").forEach(nav => this.links(nav));
        byId("note").textContent = this.note(n);
      }
      say("");
      const all = this.items();
      const target = (where !== "first" && where !== "last" && byId(where)) || all[where === "last" ? all.length - 1 : 0];
      // The page number is part of the message's name, so it is spoken once, together with the message.
      target.setAttribute("aria-label", `${this.note(n)} ${spoken(target)}`);
      this.focus(target, where === "last" ? "end" : "start");
    } catch (problem) {
      say(`Page ${n} could not be opened. ${MISSING}`);
    } finally {
      this.busy = false;
    }
  }

  items() { return [...this.box.querySelectorAll("article")]; }

  // Tab reaches only the links and players of the message in focus.
  controls(article, tabIndex) {
    article.querySelectorAll("a, audio, video").forEach(e => { e.tabIndex = tabIndex; });
  }

  select(article) {
    if (!article || article === this.current) return;
    if (this.current) {
      this.current.tabIndex = -1;
      this.current.setAttribute("aria-label", spoken(this.current));
      this.controls(this.current, -1);
    }
    this.current = article;
    article.tabIndex = 0;
    this.controls(article, 0);
    clearTimeout(this.timer);
    this.timer = setTimeout(() => { try { history.replaceState(null, "", "#" + article.id); } catch { /* Only the Back button loses its place. */ } }, 300);
  }

  focus(article, block = "nearest") {
    article.focus({ preventScroll: true });
    article.scrollIntoView({ block });
  }

  key(e) {
    if (e.ctrlKey || e.altKey || e.metaKey || e.shiftKey || !this.page) return;
    const at = e.target;
    if (at !== document.body && !this.box.contains(at) || at.matches("audio, video")) return;
    if (e.key === "Enter" && at === this.current && this.open) return this.open(at);
    const move = { ArrowUp: -1, ArrowDown: 1 }[e.key];
    const page = { PageUp: this.page - 1, PageDown: this.page + 1, Home: 1, End: this.total }[e.key];
    if (!move && page === undefined) return;
    e.preventDefault();
    if (this.busy) return;
    if (move) {
      const all = this.items(), next = all[all.indexOf(this.current) + move];
      if (next) { say(""); this.focus(next); }
      else if (this.page + move >= 1 && this.page + move <= this.total) this.go(this.page + move);
      else say(this.ends[move < 0 ? 0 : 1]);
    } else if (page < 1 || page > this.total) say(this.ends[page < 1 ? 0 : 1]);
    else this.go(page, { Home: "first", End: "last" }[e.key]);
  }

  links(nav) {
    const n = this.page, total = this.total, list = make("ul");
    const link = (to, text, label, where) => {
      const a = make("a", { href: "#page-" + to, textContent: text });
      if (label) a.setAttribute("aria-label", label);
      a.addEventListener("click", e => { e.preventDefault(); this.go(to, where); });
      list.append(make("li", {}, a));
    };
    if (n > 1) { link(1, "First page", "", "first"); link(n - 1, "Previous page"); }
    let last = 0;
    for (let p = 1; p <= total; p++) {
      if (p > 3 && p <= total - 3 && Math.abs(p - n) > 1) continue;
      if (p === last + 2) link(p - 1, p - 1, `Page ${p - 1}`);
      else if (p > last + 1) {
        const dots = make("span", { textContent: "…" });
        dots.setAttribute("aria-hidden", "true");
        list.append(make("li", {}, dots, make("span", { className: "spoken", textContent: `Pages ${last + 1} to ${p - 1} are not listed` })));
      }
      if (p === n) {
        const here = make("strong", { textContent: `Page ${p}` });
        here.setAttribute("aria-current", "page");
        list.append(make("li", {}, here));
      } else link(p, p, `Page ${p}`);
      last = p;
    }
    if (n < total) { link(n + 1, "Next page"); link(total, "Last page", "", "last"); }
    nav.hidden = total < 2;
    nav.replaceChildren(list);
  }
}

function allMessages(channel) {
  const pages = channel.pages;
  const pager = new Pager({
    total: pages.length,
    note: n => `Page ${n} of ${pages.length}.`,
    ends: ["This is the oldest message.", "This is the newest message."],
    async show(n) {
      const html = await load(`pages/${n}.js`, `page ${channel.id} ${n}`);
      byId("messages").innerHTML = html; // Made by the bot, which escapes everything people wrote.
      localize(byId("messages"));
    },
  });
  const open = () => {
    const asked = location.hash.slice(1), number = +(/^page-(\d+)$/.exec(asked) || [])[1], id = (/^m(\d+)$/.exec(asked) || [])[1];
    if (number >= 1 && number <= pages.length) return pager.go(number, "first");
    if (!id) return pager.go(pages.length, "last");
    let n = 1;
    while (n < pages.length && newer(pages[n][0], id) <= 0) n++;
    pager.go(n, asked);
  };
  addEventListener("hashchange", open);
  open();
}

// Search. Filters come from the form, or are typed as in Discord: from:ann has:image before:2026-12-31 "exact words".
const HAS = { image: "i", video: "v", sound: "s", audio: "s", file: "f", link: "l", embed: "e", poll: "o", sticker: "k", pinned: "p" };
const PER_PAGE = 25;

function readQuery(form) {
  const f = { words: [], from: [], mentions: [], in: [], has: [], before: "", after: "", on: "" };
  const day = (name, value) => {
    if (!/^\d{4}-\d\d-\d\d$/.test(value)) throw Error(`The date ${value} was not understood. Type dates as year, month and day, such as 2026-12-31.`);
    f[name] = value;
  };
  const type = value => {
    const letter = HAS[value.replace(/s$/, "")];
    if (!letter) throw Error(`"has:${value}" was not understood. It can be ${Object.keys(HAS).join(", ")}.`);
    f.has.push(letter);
  };
  for (const [, name, quoted, plain] of (form.get("words") || "").toLowerCase().matchAll(/(?:(from|mentions|in|has|before|after|on|during):\s*)?(?:"([^"]*)"|(\S+))/g)) {
    const value = quoted ?? plain;
    if (!value) continue;
    if (!name) f.words.push(value);
    else if (name === "has") type(value);
    else if (["before", "after", "on", "during"].includes(name)) day(name === "during" ? "on" : name, value);
    else f[name].push(value.replace(/^[@#]/, ""));
  }
  for (const name of ["from", "mentions"]) {
    const value = (form.get(name) || "").trim().toLowerCase().replace(/^@/, "");
    if (value) f[name].push(value);
  }
  if (form.get("has")) type(form.get("has"));
  for (const name of ["before", "after"]) if (form.get(name)) day(name, form.get(name));
  f.channel = form.get("channel") || "";
  f.any = f.channel || f.before || f.after || f.on || ["words", "from", "mentions", "in", "has"].some(k => f[k].length);
  return f;
}

function fits(f, [, time, author, text, has, files]) {
  const day = isoDay(new Date(time + "Z")), all = (text + "\n" + files.join("\n")).toLowerCase(), name = author.toLowerCase();
  return f.words.every(w => all.includes(w)) && f.from.every(w => name.includes(w)) && f.mentions.every(w => all.includes("@" + w))
    && f.has.every(h => has.includes(h)) && (!f.before || day < f.before) && (!f.after || day > f.after) && (!f.on || day === f.on);
}

function excerpt(text, words) {
  const at = Math.max(0, ...words.map(w => text.toLowerCase().indexOf(w))), start = at > 200 ? at - 100 : 0;
  return (start ? "…" : "") + text.slice(start, start + 400) + (text.length > start + 400 ? "…" : "");
}

function result({ channel, row: [id, time, author, text, , files] }, number, words) {
  const link = make("a", { href: `${path(channel.folder)}/all-messages.html#m${id}`,
    innerHTML: '<span class="author"></span>, <time></time>' });
  link.firstChild.textContent = `${author} in ${channel.name}`;
  link.lastChild.textContent = dateTime(new Date(time + "Z"));
  const article = make("article", { id: "r" + number }, make("h3", {}, link));
  if (text) article.append(make("p", { textContent: excerpt(text, words) }));
  if (files.length) article.append(make("p", { className: "after", textContent: "Attachments: " + files.join(", ") }));
  return article;
}

async function search(channels) {
  const form = new FormData(byId("search")), asked = new URLSearchParams(location.search), title = byId("results");
  const stop = text => { title.textContent = text; title.hidden = false; title.tabIndex = -1; title.focus(); };
  // Threads are searched with the channel they belong to, so they are not options themselves.
  for (const c of channels) if (!c.parent || c.id === asked.get("channel")) byId("channel").append(make("option", { value: c.id, textContent: c.name }));
  for (const [name, value] of asked) if (form.has(name) && byId(name)) byId(name).value = value;
  let f;
  try { f = readQuery(asked); } catch (problem) { return stop(problem.message); }
  if (!f.any) return byId("words").focus();
  const found = [];
  let missing = 0;
  say("Searching.");
  for (const c of channels) {
    if (f.channel && c.id !== f.channel && c.parent !== f.channel || !f.in.every(w => c.name.toLowerCase().includes(w))) continue;
    // The list has UTC days, which can be one day off from local ones.
    const shift = (day, by) => day && new Date(Date.parse(day) + by * 864e5).toISOString().slice(0, 10), before = shift(f.before, 1), after = shift(f.after, -1);
    const wanted = c.pages.map((p, i) => i + 1).filter(n => {
      const first = c.pages[n - 1][1], next = (c.pages[n] || [0, "9999"])[1];
      return (!before || first < before) && (!after || next > after) && (!f.on || first <= shift(f.on, 1) && next >= shift(f.on, -1));
    });
    for (let i = 0; i < wanted.length; i += 8) {
      await Promise.all(wanted.slice(i, i + 8).map(n => load(`${path(c.folder)}/pages/${n}-search.js`, `search ${c.id} ${n}`)
        .then(rows => { for (const row of rows) if (fits(f, row)) found.push({ channel: c, row }); }, () => { missing++; })));
    }
  }
  found.sort((a, b) => newer(b.row[0], a.row[0]));
  if (asked.get("order") === "oldest") found.reverse();
  say("");
  const gap = missing ? ` Some of the archive could not be searched. ${MISSING}` : "";
  if (!found.length) return stop("No messages found." + gap);
  const amount = `${found.length} ${found.length === 1 ? "message" : "messages"} found`, total = Math.ceil(found.length / PER_PAGE);
  title.textContent = amount + "." + gap;
  title.hidden = false;
  const pager = new Pager({
    total,
    note: n => `${amount}, page ${n} of ${total}.${gap}`,
    ends: ["This is the first result.", "This is the last result."],
    open: article => { location.href = article.querySelector("a").href; },
    async show(n) {
      const start = (n - 1) * PER_PAGE;
      byId("messages").replaceChildren(...found.slice(start, start + PER_PAGE).map((x, i) => result(x, start + i + 1, f.words)));
    },
  });
  const back = +(/^#r(\d+)$/.exec(location.hash) || [])[1];
  if (back >= 1 && back <= found.length) pager.go(Math.ceil(back / PER_PAGE), "r" + back);
  else pager.go(1, "first");
}

addEventListener("DOMContentLoaded", async () => {
  const { app, channel } = document.body.dataset;
  document.querySelectorAll(".zone").forEach(e => { e.textContent = "Times are in your computer's time zone."; });
  if (byId("days")) return localize(byId("days")); // A page by month, which is complete without this script.
  let list;
  try { list = await load(`${app}/list.js`, "list"); } catch { return say("The archive's list of pages is missing. " + MISSING); }
  if (channel) allMessages(list.find(c => c.id === channel)); else search(list);
});
