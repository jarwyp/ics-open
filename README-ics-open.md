# ics-open

Default handler for `.ics` / `.vcs` files (e.g. Outlook invitations forwarded to Thunderbird).
It fixes the Outlook quirks and adds, updates or cancels the event directly in Google Calendar.
Python standard library only; dialogs use `zenity`.

## What it does

1. **Repairs the file.** Windows time zone names (`China Standard Time`) and broken `VTIMEZONE`
   blocks are mapped to IANA zones. vCalendar 1.0 `.vcs` files are converted. `METHOD:REQUEST`
   from a foreign organizer is handled as a plain event. Organizer and attendees go into the
   **description only**, so Google never e-mails anybody.
2. **Looks the event up by its UID** in every calendar configured in ics-open, directly in
   Google Calendar (each Google account is authorized in ics-open itself; Thunderbird is not
   involved at run time).
3. **Decides:**

| Situation | Action |
|---|---|
| UID not found | Ask which calendar, then import (`events.import`, UID kept) |
| Found, identical | "Already up to date", nothing written |
| Found, different | Show changes and ask, then update in place (same Google event) |
| Found, but the calendar has a newer `SEQUENCE` | Warn; default is *not* to overwrite |
| Found, previously deleted | Offer to restore it |
| `METHOD:CANCEL` | **Always asks**, then deletes (whole series or one occurrence) |
| Changed/cancelled single occurrence (`RECURRENCE-ID`) | Updates or deletes that occurrence of the series |
| Occurrence whose series isn't in any calendar | Offer to add it as a separate event |
| Event in Google as a real invitation (someone else is organizer) | Left alone; Google keeps it in sync |
| `REPLY` / `COUNTER` | "Nothing to import" |

Events created by ics-open carry private extended properties (`icsOpenSequence`,
`icsOpenDtstamp`) used to tell newer from older invitations. Your own reminders and colour
in Google are kept on updates.

## Setup (once)

```bash
./install-ics-open.sh --client client_secret_….json   # handler + ~/.local/bin/ics-open + client
ics-open calendars import                             # Google calendars from Thunderbird; offers
                                                      # to authorize each account (browser)
ics-open calendars                                    # verify: every calendar "ok"
ics-open calendars discover                           # optional: pick calendars not in Thunderbird
ics-open calendars default "Work"                     # optional: preselected for new events
```

The OAuth client JSON is stored as `~/.config/ics-open/client_secret.json` (mode 600). After
that, delete the downloaded copy; it is git-ignored, but don't keep it in the repo.
Tokens live in `~/.config/ics-open/tokens/<email>.json` (mode 600).

In Thunderbird: **Settings → General → Files & Attachments → Attachments**, set the calendar
types (`ics`, `vcs`, `text/calendar`) to **Use system default**. Opening the attachment then
launches ics-open.

**Google app in "Testing" status:** only listed test users can sign in, and authorizations
**expire after 7 days**. Then `ics-open auth reauth EMAIL` is needed (ics-open says so). To
avoid this, publish the app (Google Auth Platform → Audience → Publish app); verification is
not required for personal use.

## Usage

```
ics-open FILE…                     dialogs when started from the desktop, prompts in a terminal
ics-open --cli FILE / --gui FILE   force terminal / dialogs
ics-open --show FILE               print the parsed events (no Google access)
ics-open --json FILE               print the Google API bodies (no Google access)
ics-open -n FILE                   dry run: look up and report, change nothing
ics-open -t "Work" -y FILE         choose the calendar and confirm add/update from the command line
ics-open -y --yes-cancel FILE      also confirm deletions (cancellations are never covered by -y)
ics-open --overwrite-older FILE    allow an older invitation to replace a newer entry

ics-open auth set-client FILE      store the OAuth client JSON
ics-open auth add [--email E]      authorize an account (browser)
ics-open auth list [--check]       accounts, age, calendars using them (--check: verify with Google)
ics-open auth reauth EMAIL         renew an expired/revoked authorization
ics-open auth remove EMAIL         revoke at Google and delete the token (--no-revoke: local only)
```

### Calendars

ics-open keeps its own list of calendars. Thunderbird is only a source for that list:
`calendars import` (run automatically on first use) copies each **Google** calendar's id, account,
name and colour from Thunderbird's `prefs.js`. Calendars of other providers (local, other CalDAV,
ICS subscriptions) are skipped, since ics-open writes to Google directly; calendars that are
read-only or disabled in Thunderbird are imported as excluded. Run `import` again to pick up
changes in Thunderbird: new calendars are added, renamed/recoloured ones updated, removed ones
kept (with a hint). Your own names, colours and exclusions are never overwritten, and calendars
you removed from ics-open are not added again.

Dialogs show each calendar's colour (nearest colour emoji; exact colour in a terminal) and its
Thunderbird name when you renamed it. `-t`, prompts and all commands accept the ics-open name,
the Thunderbird name, the Google name or the id (CAL below).

```
ics-open calendars [list] [--ids] [--all]   calendars, accounts, status (--all: also excluded ones)
ics-open calendars import [--profile DIR]   (re)import Google calendars from Thunderbird
ics-open calendars discover [--account E]   writable calendars of your accounts; pick by number to add
ics-open calendars add ID|primary --account E [--name N]
                                            add a calendar by id, or change a calendar's account
ics-open calendars remove CAL               remove a calendar from ics-open
ics-open calendars exclude CAL              never search/offer this calendar (include CAL: undo)
ics-open calendars default CAL | --clear    preselected for new events (default: last used,
                                            otherwise Thunderbird's default calendar)
ics-open calendars rename CAL NAME | --reset
                                            name shown by ics-open (Thunderbird is not changed)
ics-open calendars color CAL COLOR | --reset
                                            colour shown by ics-open: #RRGGBB or blue, green, …
```

`discover` needs the optional "see the list of your calendars" permission. Accounts authorized
before it existed need `ics-open auth reauth EMAIL` once. `add` works without it.

### Settings dialog

`ics-open settings` (app menu: **ics-open calendars**) does the same with dialogs: the list shows
each calendar's colour, name, Thunderbird name, account and status (★ = preselected). **Edit**
a calendar to rename it, pick a colour, exclude/include it, preselect it for new events or remove
it; **Import from Thunderbird** refreshes the list. Google accounts are still authorized in a
terminal (`ics-open auth add`).

### Other settings

```
ics-open config                              settings and file locations
ics-open config set display-timezone ZONE    e.g. Europe/Warsaw (default: system)
ics-open config set thunderbird-profile DIR  used by 'calendars import' (default: autodetected)
ics-open config unset KEY
```

Settings are stored in `~/.config/ics-open/config.json`; there's no need to edit it.
Activity log: `~/.local/state/ics-open/ics-open.log`.

## Tests / uninstall

```bash
python3 -m unittest discover -s tests     # offline, uses an in-memory fake of Google Calendar
./install-ics-open.sh --uninstall         # restores Thunderbird as handler, keeps tokens
```
