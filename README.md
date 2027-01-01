# Archivecord

Bot and server code to facilitate automated Discord server backups.

Archivecord is a Discord bot that saves a server, or only the channels you choose, to Google Drive. The archive is a set of web pages that open in any browser, work without internet, and are built for keyboards and screen readers.

There is no public bot to invite. You run your own copy on your own computer or server, with your own Discord bot and your own Google app. The [setup guide](SETUP.md) takes you through all of it, using text and the keyboard only.

## Current state

This is a young project, so please read this before you rely on it.

- Archiving single channels has worked with the real Discord and Google Drive.
- Whole-server archiving, automatic backups, edit and deletion tracking, and the 30-day erase have passed tests against simulated versions of Discord and Google Drive. They are not yet confirmed with the real ones.
- The installer is for Ubuntu and Debian. The steps for Windows, macOS and other Linux systems have not been tried on those systems yet.

Keep another copy of anything you cannot afford to lose.

## What it does

- Saves messages and attachments from a whole server or a list of channels, with threads, forum posts and voice channel chats.
- Adds only what is new on each run, and carries on where it stopped if a run is cut off.
- Runs by itself every seven days if you switch that on.
- Updates messages that were edited. Marks messages that were deleted in Discord, then erases them 30 days after it noticed.
- Saves link previews, so they stay readable offline. Full videos, such as YouTube's, play online only.
- Makes a page for each month, numbered pages with all messages that open at the newest one, and a search page.
- Takes commands only from the server's owner and the people the owner has allowed, and only in one private channel.
- Keeps no messages or files on the machine it runs on. It keeps one encrypted settings file there.

It leaves out profile pictures, and shows custom emoji by name.

## Things to know first

- An archive holds other people's messages. Tell the members of your server about it, and follow the rules and laws that apply to you.
- A message that is posted and deleted between two runs is never saved.
- If a whole channel or thread is deleted in Discord, its messages stay in the archive.
- The bot can reach only the Google Drive files and folders that it made itself.

## Help

[Open an issue](https://github.com/nevnodev/Archivecord/issues) if something in the guide is wrong or unclear. Issues are public, so never include your bot token, your Google client secret, your settings file or private messages.

## For developers

You need Python 3.10 or newer. On Linux or macOS:

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest html5lib playwright
.venv/bin/playwright install chromium
.venv/bin/python -m pytest
```

The tests use stand-ins for Discord and Google, so they need no accounts.

The folder `archiver` holds the bot, `deploy` the Linux installer, and `google-pages` the two web pages that Google asks for, ready to adapt.

## Licence

Copyright (C) 2026-2027 nevnodev.

Archivecord is free software under the [GNU Affero General Public License, version 3](LICENSE). You may use, change and share it. If you share it, or let other people use a version that you changed, you must offer them that version's source code under the same licence. It comes with no warranty.

Archivecord is not made or approved by Discord or Google.
