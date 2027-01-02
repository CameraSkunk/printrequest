# Changelog

Versions follow **MAJOR.MINOR.SECURITY**:

- **MAJOR**: big changes. May need manual steps when upgrading, which are listed in that release's notes.
- **MINOR**: new features and improvements. Safe to upgrade.
- **SECURITY**: security fixes and dependency/base-image patches only. Always safe to upgrade.

Add notes under **Unreleased** as you work; `scripts/bump_version.py` moves them into a release.

## [Unreleased]

## [0.16.6] - 2027-01-02

### Security
- Bump fastapi from 0.168.4 to 0.170.4 in the python-deps group (#12)

## [0.16.5] - 2027-01-02

### Security
- Bump python from `b70a7fb` to `0f67aa5` (#11)

## [0.16.4] - 2026-12-27

### Security
- Bump the python-deps group with 4 updates (#10)

## [0.16.3] - 2026-12-20

### Security
- Bump the python-deps group with 2 updates (#9)

## [0.16.2] - 2026-12-20

### Security
- Bump python from `08a4c22` to `b70a7fb` (#8)

## [0.16.1] - 2026-12-12

### Security
- Bump the python-deps group with 4 updates (#7)

## [0.16.0] - 2026-12-06

### Added
- **Venmo box** (Admin → Features, off by default): add your Venmo username and requesters see a short message, a QR code and an "Open Venmo" button near the bottom of their own request pages, for anyone who'd like to chip in for filament and electricity. The message can be changed. It doesn't appear in anyone's list of requests or on rejected or cancelled requests. Only the public username is stored, and switching the box off deletes it.

## [0.15.0] - 2026-12-05

### Added
- **Admin → Features**: switch off what you don't want people to use. Everything starts on, so nothing changes until you do.
  - **Cost estimates**: shown to requesters and admins, admins only, or off.
  - **Filament choice**: when off, the new-request form has no filament section. The filament inventory stays, and existing requests keep their choice.
  - **Messages**: when off, Messages disappears for everyone and no message emails or digests are sent. Conversations are kept and come back when it's switched on again.

- **Change filament** on a request page: the requester can choose or change the filament while the request is awaiting review, and admins at any time. The estimate and stock badge update straight away.

- **"Changed" flag**: when an admin changes someone's request (filament, or adding/removing files), the requester sees **Changed** next to its status in My requests until they open it. The request's History lists what changed, and admins see whether the requester has looked yet.
- **Remove from my history**: requesters can take a completed, rejected or cancelled request off their own list (a **Remove** button in *My requests*, or on the request page). Admins keep it, see that it was removed, and it comes back to the requester's list if it's reopened.

### Changed
- Once an admin selects a request (or moves it further), only admins can change it: requesters can no longer upload files to a selected request.
- With no filament type chosen, the estimate now says "Depends on the filament" and lists the cost in each type, instead of "Cost estimate can't be provided" followed by prices.

### Fixed
- The Filament admin page's browser tab title showed form markup instead of "Filament".

## [0.14.2] - 2026-12-05

### Security
- Bump uvicorn from 0.54.0 to 0.55.0 in the python-deps group (#1)
- Bump cryptography from 50.0.2 to 51.0.0 (#2)

## [0.14.1] - 2026-12-05

### Changed
- Cost estimates: when two or more brands have the same filament type and colour, the estimate uses the **highest** cost per kg among the spools on hand (or among all of them if none are on hand). The colour still appears only once on the request form.

## [0.14.0] - 2026-12-05

### Added
- **Messages** between users and the printer. **Messages** in the top bar shows a badge with the number of unread conversations.
  - Conversations have a subject and can be linked to a request: **Message about this request** on request pages, and **Message** on Admin → Users.
  - You can mark conversations read or unread, and delete them one at a time or by ticking several. Deleting hides a conversation only for you, and it comes back if someone replies.
  - Users get a short "You have a new message" email; the text stays in the app. Admins get the sender and the full message.
  - Each admin chooses on their Account page: an email as each message arrives, a daily digest at a time and time zone of their choice, or no emails. A digest missed while the server was off is sent when it's back.
  - Sending is limited to 30 messages an hour per person.
- **Cost estimates** on request pages, shown to the requester and to admins. Estimate = filament weight × cost per kg × quantity, with a per-file breakdown when there's more than one file and the cost in the other priced filament types for comparison.
  - **Weight:** for MakerWorld links, taken from the default print profile, as sliced by the model's creator. Nothing is downloaded, so the estimate is there as soon as the import finishes, and the page also shows MakerWorld's print time. For files, it's the slicer's own figure when a sliced Bambu Studio/MakerWorld 3MF has one. Otherwise it's worked out from the model's shape (STL, OBJ, 3MF, or a ZIP of those), with solid walls and the inside filled at the infill setting.
  - **Price:** the listed cost per kg for the requested type and colour, otherwise the average for that type.
  - **When there's no estimate:** if a file can't be read (STEP, for example), there's no price, or no type was chosen, the page says **Cost estimate can't be provided** and why.
  - **Settings:** currency symbol, infill % and wall thickness under Admin → Filament → Cost estimates.
- **Admin → Filament**: a list of the filament you have on hand, with brand, type (from a pulldown), colour, number of spools and cost per kg. Only brand and type are required. The **−**/**+** buttons change the spool count. A count of 0 means out of stock, and a blank count means you're not counting.
- **Filament choice on new requests.** The type is now a pulldown, and the colour list shows the in-stock colours for that type, marked *available*. **Another colour…** lets the requester type a colour and add an optional link to the exact filament.
- Requests show **In stock** or **Needs ordering** next to the colour, worked out from the current inventory: once you add the filament, the request shows as in stock. Pending and planned cards on the board get an **Order filament** badge, and the new-request email says whether the colour is in stock and includes the filament link.

## [0.13.0] - 2026-12-04

### Added
- **Finished-print photos.** On a request page, admins can add up to 10 photos of the finished print (JPEG, PNG or WebP, 15 MB each). They are attached to the email the requester gets when the request is marked **Completed**, and the requester can also see them on the request page. Photos added after completion can be sent with **Email photos to requester**. Location and other metadata are removed from every photo on upload; a JPEG keeps only its orientation.
- Photos are deleted when the request is archived (including **Archive all**) or deleted. The Archive buttons warn when photos will be removed.

## [0.12.0] - 2026-12-01

### Changed
- **The archive moved from the board to Admin → Archive**, under Overview in the sidebar. It's a full-page table (✓/✕, title, requester, finished and archived dates, Unarchive) with search and 50 jobs per page, newest first. The board is back to five columns, and its Archive and Archive all buttons stay, with a link to the archive under the board.
- The Admin Overview has an Archive card with the number of archived jobs.

## [0.11.0] - 2026-12-01

### Added
- **Archive column on the board.** Completed and rejected requests have an **Archive** button, and the Completed column has **Archive all**. Archived requests show as compact one-line entries: ✓/✕, title, requester and date, with no picture. The newest 25 are shown, with **Show all**, and the board search finds archived requests too. **Unarchive** puts one back, and reopening an archived request (for example for a reprint) takes it out of the archive automatically. Also available on the request page. Requesters see no difference.
- List view: **include archived** shows archived requests, marked *Archived*.

### Changed
- Finished requests no longer disappear from the board after 30 days. They stay until you archive them.

## [0.10.2] - 2026-12-01

### Security
- Bump httpx from 0.28.1 to 0.29.0 in the python-deps group (#17)

## [0.10.1] - 2026-12-01

### Security
- Bump python from `65a65fc` to `08a4c22` (#16)

## [0.10.0] - 2026-11-25

### Added
- **Requests on someone's behalf.** On the New request form, admins can pick who the request is **for**. It then belongs to that person: it's in their My requests, they follow its progress, and they can add files or cancel it while pending, as if they'd submitted it. The admin's history view records "Submitted by Dan for Sam". Disabled accounts aren't offered, and the field is ignored for non-admins.
- Optional email to that person ("Dan added a print request for you"), ticked by default. It follows their notification opt-out and the notifications switch.

### Changed
- Admins no longer get the "new request" email for a request an admin entered themselves.
- The New request form's hint now reflects that MakerWorld links import their details.

## [0.9.0] - 2026-11-25

### Changed
- **Admin area.** Users, Invites, Email and MakerWorld moved out of the top bar into a new **Admin** page with a left sidebar. On phones the sidebar becomes scrolling tabs. The top bar for admins is now Board · My requests · + New request · Admin. Requesters see no admin links.
- New **Overview** page in the Admin area: a status card for users, invites, email and MakerWorld, each linking to its page.
- The current page is highlighted in the top bar. The account link has a person icon, so a display name like "Admin" isn't confused with the Admin link.

### Security
- The whole `/admin` section now requires an admin at the router level, on top of each page's own check, so a page added later can't be left open by accident. A test fails if a new admin page isn't added to the access tests.

## [0.8.0] - 2026-11-24

### Added
- **Delete** button for used, revoked and expired invites on the Invites page, so finished invites can be cleared when you no longer need them. Open invites must be revoked first. Deleting a used invite doesn't affect the account it created.

### Changed
- The Invites table's Expires column is now part of **Status**: open invites show when they expire, used ones show who used them and when, and revoked and expired ones show the date. A used invite no longer shows an old expiry date that looked like an account deadline.

### Fixed
- Row dividers in the action column of the Invites and Users tables now line up with the rest of the row.

## [0.7.0] - 2026-11-24

### Added
- **MakerWorld details import properly.** Links now use the Bambu cloud API (the one makerworld.com's own pages and Bambu Studio use) instead of the Cloudflare-protected website. Requests get the real title, author, description, cover picture, licence and print profiles, with no account needed.
- **Optional 3MF downloads from MakerWorld** with your own account. Connect it under **Admin → MakerWorld**: you paste your `token` cookie, and it's stored encrypted. Each MakerWorld request then gets a **Download 3MF** button with a print-profile picker.
  - MakerWorld's limits are respected. A CAPTCHA pauses downloads for 2 hours, and the daily download limit and an expired sign-in are reported. Nothing tries to get around them.
- The model's licence is shown on the request, with non-commercial ones flagged.

### Changed
- MakerWorld thumbnails use the CDN's resized 640px copy (about 25 KB instead of several MB).
- Tidier spacing in stacked settings cards.

## [0.6.0] - 2026-11-24

### Fixed
- Invite form layout: labels on one line, and the inputs and button aligned on one row. It stacks cleanly on phones.

## [0.5.0] - 2026-11-24

### Added
- **Invites by email.** Enter the person's address on the Invites page and the app emails the invite. The new account must use that address, because receiving the link proves ownership. Open invites with an address have a **Resend** button, which issues a fresh link and cancels the old one. Inviting an address again also cancels the previous link.
- **Password resets by email.** The Users page's reset button emails the link to the account's address, valid 24 hours.
- **"Forgot your password?"** on the sign-in page, for everyone including admins. It emails a reset link valid 1 hour. The reply is the same whether or not the account exists, and sending happens after the response, so it can't be used to find out who has an account. Rate limited per IP (10/hour) and per address (3/hour). A new request cancels the previous link.
- If email isn't set up, or sending fails, the link is shown on screen as before so you can pass it on yourself.

### Changed
- Account emails (invites, resets) are sent whenever SMTP is configured. The **Send notification emails** switch now only controls status notifications.

## [0.4.1] - 2026-11-24

### Security
- Visitor-IP headers (`CF-Connecting-IP`, `X-Forwarded-For`, `X-Forwarded-Proto`) are now trusted only from `FORWARDED_ALLOW_IPS`. Before, `CF-Connecting-IP` was believed from anyone. Since v0.4.0 published the port, a device on the LAN could fake it and get around the per-IP login rate limit (the per-account limit still applied).
  The visitor is the first `X-Forwarded-For` hop (read right to left) that isn't a trusted proxy. `CF-Connecting-IP` is only a fallback, because Caddy passes it through even from LAN devices that connect to Caddy directly.
  **Action:** set `FORWARDED_ALLOW_IPS` in `.env` to Caddy and cloudflared, e.g. `192.168.10.2,192.168.10.3`. The app logs a warning while it's left at `*`.

## [0.4.0] - 2026-11-24

### Changed
- `docker-compose.yml` now bind-mounts a host directory (`DATA_PATH`, default `./data`) instead of creating a Docker volume, and publishes the app on a host port (`HOST_PORT`, default `8000`; `BIND_ADDRESS` to restrict it) for Caddy to reverse proxy to, instead of joining a shared Docker network. `PROXY_NETWORK` is no longer used.
- The container's UID/GID can be set with `PUID`/`PGID` to match the owner of the data directory.
- The image no longer declares `VOLUME /data`, so Docker never creates an anonymous volume.
- If the data directory isn't writable, start-up stops with a message naming the UID that needs access.

  **Upgrading from a Docker volume:** copy the data out first, e.g. `docker run --rm -v printrequest-data:/from -v /opt/printrequest/data:/to alpine cp -a /from/. /to/`, then `chown -R 10001:10001 /opt/printrequest/data`.

## [0.3.0] - 2026-11-24

### Added
- Email notifications. Configure SMTP under **Admin → Email**, then send a test email to check it.
  - Admins are emailed when a request is submitted or cancelled. Recipients are all admins by default, or a custom list.
  - Requesters are emailed when their request moves to the stages you choose (Selected, In progress, Completed, Rejected, back to Awaiting review). Your note, such as a rejection reason, is included.
  - Each user can turn emails off on their Account page.
  - The SMTP password is stored encrypted and is never shown after saving. Delivery failures appear on the Email page.

### Fixed
- Database upgrades that rebuild a table no longer fail on databases with existing data (foreign-key checks are paused during migrations).
- If a database upgrade fails, the pre-upgrade backup is restored automatically instead of leaving a half-migrated database.

### Changed
- Merged Dependabot updates that affect the image are now released automatically as a SECURITY version (auto-release workflow).

## [0.2.0] - 2026-11-23

### Changed
- Container base image moved from Python 3.13 to Python 3.15; CI and release tests now run on 3.15 too.
- Dependabot no longer proposes new Python versions, only patched builds of the current one.

## [0.1.0] - 2026-11-23

### Added
- Invite-only accounts with an admin role. Admins can create invite links, generate password-reset links, disable users and promote users to admin.
- Print requests from a Printables or MakerWorld link and/or uploaded files (STL, 3MF, OBJ, STEP, ZIP).
- Printables import: title, author, description, thumbnail and model files, fetched automatically.
- MakerWorld import: best-effort details only. The requester uploads the file when MakerWorld blocks automated access.
- Admin board (Pending → Planned → Printing → Completed / Rejected) with a list view and search.
- Requester view showing progress (Awaiting review → Selected → In progress → Completed, or Rejected with the admin's note).
- Request history, an admin note visible to the requester, and re-import from source.
- Automatic database migrations, with a backup taken before every schema change.
- Docker image published to GHCR by tag, plus Dependabot for dependency updates.
