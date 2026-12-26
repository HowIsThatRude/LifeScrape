# InboxWatch

Every hour: reads new mail from your personal and school Gmail and a screenshot of your unread LinkedIn list, sorts it with the AI model on your laptop, adds meetings you must attend to Google Calendar, and shows what you
missed when you next unlock the computer. No Claude credits are used, and message text is never sent to a cloud AI.

## Set up
Needs Windows 11, Python 3.12, Google Chrome and Foundry Local with the model named in `config.json`.

0. Copy `config.example.json` to `config.json` and fill in your name and addresses. `config.json` is ignored by git; keep it private.
1. `scripts\install.ps1 -NoTasks` copies the program to `InboxWatch` in your user folder.
2. `scripts\signin.ps1` opens one Chrome window for each account. Sign in where asked, one account per window, and
   close them all. A check then runs; if it is sure of a meeting, it adds it.
3. In the `InboxWatch` folder, `.venv\Scripts\python scripts\test_calendar.py` adds one test event you can delete.
4. If all is well, `scripts\install.ps1 -AllowLidClosed` schedules it hourly and keeps the laptop awake with the lid
   closed, plugged in or on battery. Leave the switch out to keep your power settings.

In `config.json`, `chrome_profile` is the folder under `data\chrome-profile` that Chrome made for that account's sign-in,
and `email` is its address. If another address is signed in there, nothing is read or added. Events go to the
calendar of `calendar_account`. That calendar's time zone must match the laptop's.

No Google API is used: Gmail and Calendar are opened as web pages in Chrome. Chrome is controlled through its
DevTools connection. Get your school's or employer's approval before
adding an account they manage. To turn an account off, add `"enabled": false`
to its line in `config.json`.

## The recap page
Opens in Chrome each time you sign in to Windows or unlock. It lists today's and tomorrow's events from both
Google calendars, your unread LinkedIn, GroupMe, WhatsApp and Telegram chats, your Claude limits, your last pushed GitHub repositories and, for each email account, the last 24 hours plus anything you have not marked as seen. It is as fresh as the last hourly check
(each starts at a random moment within 5 minutes of its hourly time; LinkedIn and WhatsApp are read every 3 hours, see `check_every_hours` in
`config.json`), and
updates itself while open. The page is served by this laptop to this laptop only; its address is in `data\page.json`.

## Needs action
At the top of the recap page: deadlines, emails from people waiting for your reply, and meetings whose time needs checking. Press
**Done** to remove one for good; the email itself is not touched. The list is hidden when it is empty. A reply you send clears that item at the next check, undated items leave
after 14 days, and deadlines 3 days after they pass. Plain rules choose them, so some will be missed: keep an eye on the inbox too.

## Wallpaper
With `"wallpaper": true` in `config.json`, each check also draws the recap page as your desktop wallpaper. It shows message previews to anyone who
can see your desktop; sign-in codes are hidden where they are recognised. Your earlier picture is kept in `data`. To go back, set it to `false` and
run `.venv\Scripts\python -m inboxwatch.wallpaper --restore` in the `InboxWatch` folder. If you use Windows Spotlight for the desktop, change it to
Picture in Settings > Personalization > Background, or Windows may replace the recap.

## What becomes a calendar event
Only a message that asks you personally to attend, with a date and time the program can find in the message
itself. Anything less certain is listed on the recap page instead. It never adds guests, sends
mail, or changes existing events.

## Limits
- Some of these sites restrict automated reading in their terms. Read them first; using this is at your own risk.
- The `data` folder holds signed-in Chrome profiles and message summaries, unencrypted. Never share or commit it.
- The laptop must be on, online and signed in to Windows. It cannot run while shut down or hibernating.
- With the lid closed on battery it keeps using power and can get hot in a bag.
- GroupMe, WhatsApp and Telegram: only the chat list is read, and no chat is opened, so nothing is marked as read. GroupMe's list
  has no message text, so only names and dates are shown. WhatsApp covers about the first 30 chats. Neither is
  used for calendar events. WhatsApp bans unofficial automation and may ban accounts for it. Set `groupme` or `whatsapp`
  to `false` in `config.json` to turn one off, and unlink WhatsApp on your phone under Linked devices.
- Telegram: signed in at web.telegram.org/k/. Set `telegram` to `false` to turn it off; end the session on your phone under
  Settings > Devices.
- GitHub: the 6 repositories you own that were pushed to last, private ones included. Set `github` to `false` to turn it off.
- **Check now** on the page runs the hourly check right away. LinkedIn and WhatsApp keep their 3-hour wait.
- Claude limits: saved to `data\claude-limits.json` by the `inboxwatch-limits` add-on while Claude Code is used on this
  computer. Usage elsewhere shows up the next time you use it here. It lives in `claude-addon`: set your user folder in its `hooks/register.ts`. It is loaded by `CLAUDE_CODE_PLUGIN_DIRS` in `%USERPROFILE%\.claude\settings.json`; remove that line before deleting this folder.
- LinkedIn bans automated page reading and may restrict accounts for it. Set `linkedin_screenshots` to `false` in
  `config.json` to stop. Only the conversation list is photographed, with no conversation open, and the picture is
  deleted after reading. Changes the page tries to send about messages, such as read marks, are blocked.
- From LinkedIn, only unread conversations in the Focused tab are reported, from the first 20 or so, as a short
  preview. Ads and conversations where you wrote last are skipped.
- Mail in Gmail's Promotions and Social tabs is not read. Everything else in the inbox is.
- If a meeting is moved, the new time is added but the old event stays. Remove it yourself.
- Two identical LinkedIn messages from the same person count as one.
- When a site signs you out, the recap page shows a **Sign in** button until it is fixed. Close
  Chrome after signing in and a check runs right away. Other problems are shown once a day until they are fixed.

## Remove
`scripts\uninstall.ps1` removes the schedule and restores your power settings.
