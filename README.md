# Scriptorium

A web version of novelWriter that runs in Docker on your NAS. Point it at one folder and it finds every novelWriter project inside (you can create new ones from the app too). It opens and saves the same project files as the novelWriter desktop app, so you can write in the desktop app at home and in a browser anywhere else.

You reach it privately over Tailscale from any of your machines. It's never exposed to the internet.

## What it does

- **Projects**: switch between projects, or create a new one, from the project name at the top left. Targets, game features and notifications are set separately for each project, and you can turn game features or notifications off for any project.
- **Write**: the project tree, an editor with autosave, a formatting toolbar (bold, italic, headings, synopsis, to-do, comments, tag picker, chapter target) with keyboard shortcuts, highlighting of novelWriter markup as you type, word counts, synopsis, tags and references.
- **Outline**: every chapter with its synopsis, POV, word count against its target, and to-dos.
- **Characters**: character sheets with fields (role, appearance, backstory, arc…) and the chapters each character appears in.
- **Timeline**: Timeline notes (`@tag: Year1`) as columns, with chapters placed by `@time: Year1`.
- **To-dos**: a checklist, plus every `%TODO:` line in your documents.
- **Goals**: daily, weekly, monthly and whole-novel targets, a deadline pace, streaks, best day, a 6-month heatmap, XP and levels, and 23 achievements to unlock.
- **Sprint**: timed writing sprints (10–60 minutes) with a word goal and a countdown in the header.
- **Notifications**: native push notifications on your phone or computer (no extra app). Reminders when you're behind, streak warnings, a weekly summary, goals reached, achievements, sprint endings and failed backups.
- **Backup**: nightly zip snapshots on the NAS, an optional copy to Google Drive (or any rclone remote), and a "Back up now" button.

Everything it stores is in the project folder. Extra data (to-dos, writing history, deadline) is kept in `meta/scriptorium.json`, which novelWriter ignores.

### Using it alongside the desktop app

Don't edit in both at the same time. While the desktop app has the project open, Scriptorium switches to read-only and shows a banner, and it unlocks again when you close the desktop app. After you edit in the browser, novelWriter rebuilds its index automatically the next time it opens the project.

## Setting it up on the UGREEN NAS

### 1. Get a Tailscale auth key

In the Tailscale admin console, go to **Settings → Keys → Generate auth key**. A one-off key is fine. Copy the key.

For the `https://` address in step 4, also turn on **MagicDNS** and **HTTPS Certificates** under **DNS** in the admin console.

### 2. Copy the folder and fill in the settings

Copy this whole `scriptorium` folder into the `docker` shared folder on the NAS, so it's at `/volume1/docker/scriptorium`.

Open `docker-compose.yml` and change the lines marked `CHANGE ME`:

- `TS_AUTHKEY`: the key from step 1.
- `PUID` / `PGID`: your NAS user's IDs, so the files stay owned by you. Enable SSH under Control Panel → Terminal, log in and run `id yourusername`.
- The projects folder: the top-level folder that holds your novelWriter projects (each in its own folder, up to three levels deep). In the UGOS File Manager, right-click the folder and choose Properties to see its full path.

There's no `.env` file and no image to build, because UGOS doesn't always handle either. The first start installs what's needed, so it takes a minute or two.

### 3. Start it

In UGOS, open **Docker → Project → Create**. Set the project path to `/volume1/docker/scriptorium` and either let it pick up `docker-compose.yml` or paste the file's contents in, then deploy.

Over SSH, the equivalent is:

```
cd /volume1/docker/scriptorium
sudo docker compose up -d
```

### 4. Open it

From any machine on your tailnet:

- `https://scriptorium.<your-tailnet>.ts.net` (find the exact name in the Tailscale admin console), or
- `http://scriptorium:8080`

On your home network you can also use `http://<nas-ip>:8085`.

## Notifications on your phone

Scriptorium can send notifications like a normal app, through Apple's or Google's own push service, so there's nothing extra to install.

1. Open Scriptorium at its `https://scriptorium.<your-tailnet>.ts.net` address. Notifications only work over https.
2. **iPhone or iPad:** tap **Share → Add to Home Screen**, then open Scriptorium from the new icon. Apple only allows notifications for web apps opened from the Home Screen.
   **Android:** in Chrome, use the menu and choose **Add to Home screen** or **Install app**. This is optional on Android, but it makes Scriptorium feel like an app.
3. Go to **Settings → Notifications** and tap **Turn on notifications for this device**. You should get a test notification straight away.
4. Choose what you want to be told about, and when.

Repeat step 3 on each device you want notifications on. Your phone needs Tailscale connected to open Scriptorium, but notifications arrive even when it isn't connected. The NAS needs normal internet access to send them.

## Backing up to Google Drive

Zip snapshots on the NAS work straight away. To also copy the project to Google Drive:

1. On your Ubuntu desktop, install rclone (`sudo apt install rclone`) and run `rclone authorize "drive"`. Sign in to Google in the browser window, then copy the long token it prints.
2. On the NAS, run:
   ```
   cd /volume1/docker/scriptorium
   sudo docker compose run --rm scriptorium rclone config
   ```
   Choose `n` (new remote), name it `gdrive`, pick `drive` (Google Drive), leave the client ID and secret blank, and choose scope `1`. When it asks "Use web browser to automatically authenticate?", answer `n` and paste the token from step 1.
3. In `docker-compose.yml`, set `RCLONE_REMOTE: "gdrive:Backups/My Novel"`, then redeploy the project.
4. Open the **Backup** tab and click **Back up now** to test it.

The off-site copy is a mirror of the project. Older versions of changed files are kept in a dated `…_old` folder next to it on Drive. Any rclone remote works (OneDrive, Dropbox, another NAS…).

## Word counts and resetting progress

Only words you write count towards your daily goals, streaks, XP and achievements. Text pasted in from elsewhere (15 words or more) and imported files are left out. Moving your own text around with cut and paste counts as normal. To start the counts afresh, use **Reset progress…** at the bottom of the Goals page. It clears words per day, streaks, XP, level, achievements and sprint history for that project, and leaves your book and targets alone.

## Troubleshooting

- **"Permission denied" or "can't write to /projects":** on UGREEN, accounts are numbered in the order they were made, so yours may not be user 1000. Scriptorium now notices this and runs as the owner of your projects folder automatically (the container log says so). To find your numbers yourself, SSH in and run `id`, or `ls -ln /volume1/` to see who owns the folder, then set `PUID` and `PGID` in `docker-compose.yml` to match.

- **"Couldn't load the project"**: the projects folder in `docker-compose.yml` is wrong. It must be the folder that contains `nwProject.nwx`.
- **Read-only banner that won't go away**: the desktop app is open, or crashed and left `nwProject.lock` behind. Opening and closing novelWriter clears it.
- **Can't save, permission denied**: check `PUID`/`PGID` in `docker-compose.yml`. On start, Scriptorium hands any root-owned folders (ones Docker created) back to that user, and logs a warning if it still can't write (`sudo docker logs scriptorium`). As a last resort, set `RUN_AS_ROOT: "true"`.
- **Tailscale doesn't connect**: check the logs with `sudo docker logs scriptorium-tailscale`. Auth keys expire, so if the first start was late, make a new key, delete the contents of `tailscale/state`, and start it again.
- **To add a password**: set `APP_PASSWORD` in `docker-compose.yml`.

## Offline mode

Scriptorium keeps working without a connection to the NAS (on a train, on a plane, when Tailscale drops):

- The app itself and every document in the open project are kept on the device. They refresh every few minutes while you're online.
- Saves made offline are kept on the device. A blue bar says so, and they sync as soon as the NAS can be reached again.
- If a chapter was changed on the NAS (or on another device, or in the desktop app) while you were offline, nothing is overwritten. Your offline version is saved next to it as a note called "<name> (offline edit <date>)", and you can compare the two.
- Creating, renaming or moving documents, goals and backups need a connection.

Open each project once while online on a device before relying on it offline. On iPhone, use the Home Screen app, because Safari can clear the offline copy of sites you haven't visited for a week.

## Find, replace and search

- **In a chapter:** tap **🔍** or press **Ctrl+F**. Matches are highlighted; Enter and Shift+Enter (or ↑ ↓) step through them. **Aa** matches case and **“ab”** matches whole words only. **⇄** (or **Ctrl+H**) shows Replace: **Replace** changes the current match and moves to the next, and **All** changes every match in the chapter. Ctrl+Z undoes either.
- **The whole book:** the **Search** tab (or **Book** in the find bar, or **Ctrl+Shift+F**) lists every match in every chapter and note, with its line number. Tap a match to jump to it. Fill in **Replace with** and press **Replace…** to choose which documents to change.

## Renaming a character

On the Characters page, change the **Tag** and save: every `@pov`, `@focus`, `@char` (or any other `@`) reference to the old tag is updated across the book. Change the **Name** and save: Scriptorium offers to find the old name in your story text, so you can check each match and replace it with the Search tab.

## Viewing and exporting

Tap **👁** on a chapter to read it laid out as it will be in the book, without the markup. Tap **Aa** to switch between a dark and a light page, and **✎ Edit** to go back to editing. In the Export dialog, **👁 View** shows any set of chapters the same way.


Use **⤓ Export** in the sidebar, or **Export…** on the Outline page. Choose Word (.docx), PDF, Markdown or plain text, and tick the chapters to include. You get one file, with each chapter on a new page and a centred `*  *  *` between scenes. Synopses, tags, comments and notes are left out. Chapters keep their whole-book numbers in an excerpt, and `##!` chapters such as a prologue aren't numbered.

## Status, story dates, comments and snapshots

On the Write page, the panel on the right (**ⓘ** on a phone) has, for the open document:

- **Status:** Outline, Draft, Done or whatever labels you like (edit them under Settings → Status labels). These are novelWriter's own status and importance labels, so the desktop app shows them too. Each one appears as a coloured dot in the sidebar and on the Outline.
- **When in the story:** a date or time in the story, such as `2029-03-14`, `March 2030` or `Year 2, Day 40`. It's saved in the chapter as `%Story.When:`, which novelWriter's Story view shows. The Timeline's **In story order** view lists chapters in the order events happen, shows the time between them, and flags chapters that happen before an earlier one (flashbacks).
- **Comments:** select some text and tap **💬** to attach a comment to it. Commented text is shaded in the editor, and putting the cursor in it shows the comment. Comments follow their text as you edit around it. Every open comment is also listed on the To-dos page.
- **Snapshots:** **+ Take** saves a copy of the document as it is now. **Compare** shows what has changed since then, and **Restore** brings that version back (the current text is saved as a snapshot first). Snapshots are also taken automatically before splitting, merging, replacing across the book and renaming tags. They're stored in the project's hidden `.scriptorium/snapshots` folder.
- **Split at cursor** turns everything after the cursor into a new document. **Merge with next** adds the next document in the folder to the end of this one, and moves the other one to the Trash.

## Reorganising

Drag documents and folders in the sidebar, or chapter cards on the Outline, to move them. Drop onto the middle of a folder to put something inside it. On a phone, press and hold for a moment before dragging.

## Plot grid and statistics

- **Plot** shows a grid of chapters against your plotlines, or against characters, locations, objects, organisations or timeline notes. Tap a square to add or remove that tag in the chapter. Gaps show where a thread goes quiet.
- **Stats** shows word and reading-time totals, average sentence length, how much is dialogue, chapter lengths, a spread of sentence lengths, your most used words and phrases you repeat. Tap a word or phrase to find it in the book.

## Importing

**⤒ Import** in the sidebar brings in a Word (.docx), Markdown (.md) or text (.txt) file. It can make one document per chapter, using the file's headings, or lines like "Chapter 3" and "Prologue" if there are no heading styles. Bold and italic are kept.

## Beta reader links

**🔗 Share** in the sidebar (or Settings → Beta reader links) makes a read-only link to chosen chapters. Readers see the book laid out like the reader view, and can select text to leave comments with their name. These arrive in your chapters, on the To-dos page, and as a notification. You can switch a link off, change its chapters, or give it an end date. The rest of Scriptorium is never reachable through a link.

The reading pages are served on port 8443, and only addresses starting `/r/`. Straight away they work on your own Tailscale devices. To let people outside your Tailscale network open them, use **Tailscale Funnel**:

1. In the Tailscale admin console, under **Access controls**, allow Funnel. Tailscale's docs call this the `funnel` node attribute; the console offers a button for it.
2. In `tailscale/serve.json`, change `"${TS_CERT_DOMAIN}:8443": false` to `true` under `AllowFunnel`. Leave port 443 set to `false`, which keeps Scriptorium itself private.
3. Restart the container. Links look like `https://scriptorium.<your-tailnet>.ts.net:8443/r/…`. To use another address, set `SHARE_URL` in `docker-compose.yml`.

## Exporting to e-readers

Export also offers **EPUB**, for Kindle (send it with Amazon's Send to Kindle), Kobo, Apple Books and other e-readers. It has a contents page and starts each chapter on a new page.
