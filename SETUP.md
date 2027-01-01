# Setting up your own Archivecord

This guide takes you from nothing to a first archive. Every step uses text and the keyboard only, and button names are written exactly as they appear. Discord and Google sometimes rename things, so if a name does not match, look for the closest one.

Archivecord is new. The [Current state section of the readme](README.md#current-state) says what has and has not been confirmed in real use.

## What you need

- A computer or server that stays on while the bot works. It needs internet access and Python 3.10 or newer. It does not need a public address or any open ports.
- A Discord account. You must own the Discord server that you want to archive, or have its owner's help, because only the owner can run the setup command.
- A Google account with enough free space in Google Drive for the server's attachments.
- A free GitHub account, if you want automatic backups. Part 3 explains why.

## Words used in this guide

- **Bot token:** the password your bot uses to sign in to Discord.
- **Client ID and client secret:** the name and password your copy of the bot uses with Google.
- **Archiver channel:** a private Discord channel where you give the bot commands.

Keep a private note open while you work, because you will collect five values:

1. The Discord application ID
2. The bot token
3. The Google client ID
4. The Google client secret
5. The Discord server ID

Never post the bot token or the client secret anywhere, including in a GitHub issue.

## Part 1: Make the Discord bot

1. Go to the [Discord developer portal](https://discord.com/developers/applications) and sign in.
2. Activate New Application. Type a name, such as Archiver, accept the terms, and activate Create.
3. On the General Information page, find Application ID and activate its Copy button. Paste it into your note.
4. Open the Bot page from the navigation menu.
5. Activate Reset Token and confirm. Discord may ask for your password or a sign-in code. Copy the token into your note now, because Discord shows it only once.
6. On the same page, under Privileged Gateway Intents, turn on Message Content Intent. Leave the other two off.
7. Activate Save Changes.

### Invite the bot to your server

1. Copy the address below into a text editor:

   ```
   https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot+applications.commands&permissions=1117184
   ```

2. Replace APPLICATION_ID with the application ID from your note.
3. Open the finished address in your browser.
4. Choose your server, activate Continue, and then activate Authorize.

The number at the end asks for four permissions: View Channels, Send Messages, Read Message History and Connect. The bot never joins a voice call. Discord requires Connect before it lets a bot read the text chat of a voice channel.

To also save private threads that the bot was not added to, use 17180986368 as the number instead. That adds Manage Threads.

### Copy the server ID

1. In Discord, open User Settings, then Advanced, and turn on Developer Mode.
2. In the server list, move to your server's name and press Shift+F10 to open its menu.
3. Choose Copy Server ID, and paste it into your note.

### Optional: stop other people inviting your bot

You can skip this. If someone adds your running bot to a server that is not on your approved list, it leaves.

1. In the developer portal, open the Installation page. Set Install Link to None, and activate Save Changes.
2. Open the Bot page. Turn off Public Bot, and activate Save Changes.

After that, only you can add the bot to a server. Leave Public Bot on if friends need to add it to theirs.

## Part 2: Make the Google app

This gives your copy of the bot a way to ask for Google Drive access. You do it once, even if several people will connect their own Drives.

1. Go to [Create a Google Cloud project](https://console.cloud.google.com/projectcreate) and sign in. In Project name, type a name such as Discord Archiver, and activate Create.
2. Wait for the notification that the project was created. Make sure it is the selected project on every page that follows.
3. Go to the [Google Drive API page](https://console.cloud.google.com/apis/library/drive.googleapis.com) and activate Enable.
4. Go to the [Branding page](https://console.cloud.google.com/auth/branding). If there is a Get started button, activate it.
5. In App name, type Discord Archiver. In User support email, choose your address. Activate Next.
6. Under Audience, choose External. Activate Next.
7. Under Contact Information, type your email address. Activate Next.
8. Check the box that begins "I agree to the Google API Services". Activate Continue, and then Create.

### Make the client ID and client secret

These two values do not exist until you make a client.

1. Go to the [Clients page](https://console.cloud.google.com/auth/clients) and activate Create client.
2. In Application type, choose "TVs and Limited Input devices". The bot does not work with any other type.
3. In Name, type Discord Archiver. Activate Create.
4. Copy the client ID into your note. It ends with `.apps.googleusercontent.com`.
5. Copy the client secret into your note before you close the page, because Google shows all of it only once. Use the copy button if there is one. Selecting the text by hand can miss the last character, and then the secret fails.
6. Check the secret: the Clients page later shows its last four characters. They must match the end of the one in your note.

If you lose the secret, open your client on the Clients page and activate Add secret to make a new one.

## Part 3: Choose how long Google sign-ins last

A new Google app is in a state called Testing. Google then ends every sign-in after seven days. Choose one of these:

- **Option A, stay in Testing.** This is quicker and needs no web pages. You run `/archive connect` again each time the sign-in ends, and the same archive carries on. Choose this to try the bot out.
- **Option B, publish the app.** Sign-ins then do not have the seven-day limit. Choose this for automatic backups. Google needs the address of a public home page and a privacy policy first.

You can start with A and move to B later.

### Option A: Stay in Testing

1. Go to the [Audience page](https://console.cloud.google.com/auth/audience).
2. Under Test users, activate Add users.
3. Type the address of each Google account whose Drive will hold an archive, including your own. Activate Save.

Go on to part 4.

### Option B: Publish the app

You need your own two pages. Do not give Google the pages at nevnodev.github.io. They cover only the copy of the bot that nevnodev runs, and they make promises on that person's behalf.

First, prepare the pages:

1. Download this repository: on its [main page](https://github.com/nevnodev/Archivecord), activate Code, then Download ZIP. Extract the zip.
2. Open the folder `google-pages`. It holds `index.html`, the home page, and `privacy.html`, the privacy policy.
3. Choose a name for a new GitHub repository that will hold the pages, such as archiver-pages.
4. In both files, replace YOUR-USERNAME with your GitHub username and YOUR-REPOSITORY with that name.
5. In `privacy.html`, replace "PUT TODAY'S DATE HERE" with the date.
6. Read all of both pages. They become your statement to the people who use your bot, so change anything that is not true of your copy. For example, the policy promises that you never open files in other people's Drives. If you change the bot's code, check the policy again.

Next, put them online:

1. Go to [GitHub's new repository page](https://github.com/new). Type the name you chose, set the visibility to Public, and activate Create repository.
2. On the new repository's page, follow the link "uploading an existing file". Choose both files, wait for them to upload, and activate Commit changes.
3. Open the repository's Settings, then Pages. Under Build and deployment, set Source to "Deploy from a branch". Set Branch to main and the folder to / (root). Activate Save.
4. Wait a few minutes, then open `https://YOUR-USERNAME.github.io/YOUR-REPOSITORY/` with your own names in it. Check that the home page opens and that its privacy policy link works.

Then give the addresses to Google:

1. Go to the [Branding page](https://console.cloud.google.com/auth/branding).
2. In Application home page, type the address you just opened.
3. In Application privacy policy link, type the same address with `privacy.html` at the end.
4. Leave the terms of service link and the logo empty.
5. Under Authorized domains, add `YOUR-USERNAME.github.io`, with your own username, if it is not already there. Use the whole name, not only github.io.
6. Activate Save.
7. Go to the [Audience page](https://console.cloud.google.com/auth/audience), activate Publish app, and confirm. The publishing status should now say "In production".

You can skip Google's offer to verify your branding.

If anyone connected Google Drive while the app was in Testing, they need to run `/archive connect` once more. Their old sign-in still ends after seven days.

Some people report that Publish app stays unavailable or that Google refuses a github.io address. If that happens, use option A, or use pages on a domain that you own.

## Part 4: Install the bot

Choose the section for your system:

- [Ubuntu or Debian](#ubuntu-or-debian): the bot runs in the background and starts with the machine.
- [Windows](#windows): the bot runs while its window is open.
- [macOS or other Linux systems](#macos-or-other-linux-systems): the bot runs while its terminal is open.

### The settings

Every system uses the same five settings. Type each value straight after the equals sign, with no spaces or quotation marks.

- `DISCORD_TOKEN` is the bot token.
- `GOOGLE_CLIENT_ID` is the Google client ID.
- `GOOGLE_CLIENT_SECRET` is the Google client secret.
- `APPROVED_SERVERS` is the Discord server ID. For several servers, put commas between the IDs.
- `SETTINGS_KEY` locks the file where the bot keeps its Google sign-ins. The steps below fill it in. Do not change it later, because the bot could then no longer open that file.

### Ubuntu or Debian

The installer makes a separate user for the bot, a folder at `/opt/discord-archiver`, a settings file and a service. It opens no ports. The service limits the bot to 300 MB of memory.

1. Get the code:

   ```
   sudo apt-get install git
   git clone https://github.com/nevnodev/Archivecord.git
   cd Archivecord
   ```

2. Run the installer:

   ```
   sudo bash deploy/install.sh
   ```

3. Open the settings file, which only root can read. In the nano editor, Ctrl+O then Enter saves, and Ctrl+X closes.

   ```
   sudo nano /etc/discord-archiver.env
   ```

4. Fill in the four empty settings. The installer has already filled in `SETTINGS_KEY`.
5. Start the bot:

   ```
   sudo systemctl enable --now discord-archiver
   ```

6. Read its messages:

   ```
   sudo journalctl -u discord-archiver -n 50 --no-pager
   ```

   When all is well, one line says "Connected to Discord as" and your bot's name.

### Windows

These steps have not been tried on Windows yet.

1. Install Python 3.10 or newer from [python.org](https://www.python.org/downloads/).
2. On the [repository's main page](https://github.com/nevnodev/Archivecord), activate Code, then Download ZIP. Extract the zip.
3. In File Explorer, open the extracted folder that contains `requirements.txt`. Press Alt+D, type `powershell`, and press Enter. PowerShell opens in that folder.
4. Run these commands one at a time:

   ```
   py -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   copy deploy\settings.example settings.env
   .venv\Scripts\python -m archiver.newkey
   notepad settings.env
   ```

5. The fourth command prints a key. Copy all of it, including any equals sign at the end, and put it after `SETTINGS_KEY=` in Notepad.
6. Fill in the other four settings, save, and close Notepad.
7. Start the bot:

   ```
   .venv\Scripts\python -m archiver settings.env
   ```

   When all is well, one line says "Connected to Discord as" and your bot's name.

The bot runs until you press Ctrl+C or close the window, and it pauses while the computer sleeps. To start it again, repeat steps 3 and 7.

The folder now holds your passwords in `settings.env`, and your encrypted sign-ins in a folder named `state`. Keep both private, and do not delete them while you use the bot.

### macOS or other Linux systems

These steps have not been tried on macOS yet.

1. Make sure Python 3.10 or newer is installed. This command says which version you have:

   ```
   python3 --version
   ```

2. Get the code. If git is missing, use Code, then Download ZIP on the repository's main page instead.

   ```
   git clone https://github.com/nevnodev/Archivecord.git
   cd Archivecord
   ```

3. Prepare the bot. The last command prints a key.

   ```
   python3 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   cp deploy/settings.example settings.env
   chmod 600 settings.env
   .venv/bin/python -m archiver.newkey
   ```

4. Open `settings.env` in a text editor. Put the key after `SETTINGS_KEY=`, including any equals sign at the end, and fill in the other four settings.
5. Start the bot:

   ```
   .venv/bin/python -m archiver settings.env
   ```

   When all is well, one line says "Connected to Discord as" and your bot's name.

The bot runs until you press Ctrl+C or close the terminal. Keep `settings.env` and the folder `state` private, and do not delete them while you use the bot.

## Part 5: Set up your Discord server

### Make the archiver channel

1. Create a text channel named archiver, and turn on Private Channel while you create it.
2. When Discord asks who can use the channel, add your bot, and anyone else who will give it commands.

Setup refuses a channel that everyone can see.

### Let the bot into your other private channels

The bot can already read your public channels. It cannot read a private channel until you add it there. For each private channel that you want to archive:

1. Open the channel's menu with Shift+F10, and choose Edit Channel.
2. Open Permissions, and activate "Add members or roles".
3. Choose your bot, and confirm.

If a channel has its own permission settings that block the bot, it also needs these allowed there: View Channel and Read Message History, and for voice channels Connect.

You do not have to find every channel now. After each run, the bot names the channels it was not allowed to read.

### Start the first archive

Type these commands in the archiver channel. The server's owner must run the first one.

1. Run `/archive setup`. For the whole server, leave the channel option empty. For a single channel, choose it there. You can add more later.
2. Run `/archive connect`. The bot replies with a web address and a code.
3. Open the address, type the code, choose your Google account, and allow access to Google Drive. You have 14 minutes. Google may warn that it has not verified the app. This is your own app, so you can continue.
4. Go back to Discord. A new message says that Google Drive is connected, and the message with the code is deleted.
5. Run `/archive run`. The bot posts a message when it has finished. The first run of a large server can take hours.

`/archive status` says which channel the bot is on. If the run is cut off, run `/archive run` again and it carries on from there.

### Open the archive

1. In Google Drive, open the folder Discord archives, and find your server's folder.
2. Download that folder, and extract the zip. Google may split a large download into several zips. Extract them all into the same place.
3. Open `index.html` in the extracted folder.

You can move or rename the folders in Google Drive. The bot still finds them.

## Part 6: Everyday use

### Switch on automatic backups

Run `/archive automatic` and choose on. The bot then makes a backup every seven days. It says nothing when a backup works, and posts in the archiver channel when something needs attention. If the computer was off when a backup was due, the backup starts once the bot is running again.

This needs option B in part 3. In Testing, the Google sign-in ends after seven days.

### All commands

Only the server's owner can use these:

- `/archive setup` chooses the archiver channel, and the whole server or one channel.
- `/archive add` adds a channel to the archive.
- `/archive leave-out` leaves a channel out. What is already saved from it stays.
- `/archive allow` lets another person use the bot. Add that person to the archiver channel too.
- `/archive remove` stops a person using the bot.

The owner and the people the owner has allowed can use these:

- `/archive connect` connects Google Drive.
- `/archive run` saves everything new.
- `/archive automatic` switches automatic backups on or off.
- `/archive status` says what is set up and whether a run is in progress.
- `/archive channels` says what is archived and what the bot cannot read.
- `/archive people` says who can use the bot.
- `/archive disconnect` makes the bot forget the Google sign-in. The archive stays in Google Drive.

### Reading an archive with a screen reader

These keys are for NVDA. Other screen readers have similar ones.

- In browse mode, press 2 to move between days and 3 to move between messages. Press G for images and K for links.
- The pages with all messages, and the search results, also have keys for focus mode. Press NVDA+Space to turn it on.
  - Up and Down Arrow move between messages, and carry on into the next page.
  - Tab moves through the links and players of the message you are on.
  - Page Up opens the older page, and Page Down the newer one.
  - Home opens the first page, and End the last.

Search takes filters like Discord's, such as `from:ann in:general has:image before:2026-12-31 "exact words"`. You can also use its form.

### Archive another server

1. Add the server's ID to `APPROVED_SERVERS`, with a comma between the IDs.
2. Invite the bot to that server, as in part 1.
3. Restart the bot, and follow part 5 in that server. Its owner can connect a different Google Drive. If your Google app is still in Testing, add that person's Google address as a test user first.

### Update the bot

Run `/archive status` in each server first, and wait until no run is in progress. On Ubuntu or Debian, go to the `Archivecord` folder and run:

```
git pull
sudo bash deploy/install.sh
sudo systemctl restart discord-archiver
```

Your settings are kept. On other systems, stop the bot and get the new code: run `git pull`, or extract a new zip and copy `settings.env` and the folder `state` into it. Then repeat the commands that make `.venv` and install `requirements.txt`, and start the bot.

## If something goes wrong

- **"These settings are missing"**: A line in the settings file has nothing after its equals sign.
- **"Discord did not accept DISCORD_TOKEN"**: The token is wrong or incomplete. Activate Reset Token on the Bot page, and use the new one.
- **"Turn on Message Content Intent"**: Go back to part 1, turn on Message Content Intent, and activate Save Changes.
- **The bot is running, but the /archive commands do not appear**: Check that the ID in `APPROVED_SERVERS` is your server's ID and that the bot has been added to the server. Then restart the bot.
- **"The bot's Google client ID is wrong"**: Copy the client ID again. It must end with `.apps.googleusercontent.com`, once.
- **"Its client secret was not" accepted**: The secret is incomplete, often by its last character, or belongs to a different client. Compare its last four characters with those on the Clients page, or make a new secret.
- **"The bot's Google client is the wrong type"**: Make a new client with the type "TVs and Limited Input devices", and use its ID and secret.
- **Google says that access is blocked, or that the app is being tested**: Your app is in Testing and this Google account is not a test user. Add it on the Audience page, or publish the app.
- **"Google Drive is no longer connected"**: Run `/archive connect` again. If this happens every seven days, your app is still in Testing, or you connected before you published it.
- **Google refuses requests, and the reason is accessNotConfigured**: The Google Drive API is not on in your project. Go back to step 3 of part 2.
- **"The bot is not allowed to read these"**: Add the bot to those private channels, as in part 5, or leave them out with `/archive leave-out`.
- **"Google Drive is full"**: Free some space, or use an account with more, then run `/archive run` again.

After you change the settings file, restart the bot. On Ubuntu or Debian, run `sudo systemctl restart discord-archiver`. On other systems, press Ctrl+C and start it again.

## Stop using the bot

1. Run `/archive disconnect` in each server.
2. Remove the app from your [Google Account's connections page](https://myaccount.google.com/connections).
3. Stop the bot. On Ubuntu or Debian, run `sudo systemctl disable --now discord-archiver`.
4. Remove the bot from your Discord server.

The archive stays in Google Drive until you delete it.
