# LinkQuoter

Quotes Discord message links in chat with embeds, attachments, and delete buttons.

---

## Installation

1. Install the cog:
~~~ini
[p]cog install strife-cogs linkquoter
~~~

2. Load the cog:
~~~ini
[p]load linkquoter
~~~

> **Requirements:** Red-DiscordBot **3.5.0+** (`3.5.17+` for forwarded message snapshots).

---

## Features

* Quotes Discord message links automatically in chat (when enabled), or manually via `[p]linkquote`.
* Works by replying to a message and typing `[p]linkquote`.
* Keeps any text sent alongside the link at the top of the quote.
* Supports threads, forwarded messages, native polls, attachments, and stickers.
* Adds a delete button (🗑️) so the person who requested it, a moderator (`Manage Messages`), or the bot owner can remove it.
* Shows thread and parent channel names in the footer.
* Respects channel view permissions in both same-server and cross-server quotes, and blocks NSFW messages from quoting into SFW channels.
* Skip auto-quoting on any message by wrapping the link in `<angle brackets>` or including `no quote` in your message.
* All cross-server and auto-quoting features are **OFF** by default.

---

## Commands

### User Commands
* `[p]linkquote [link_and_commentary]` *(aliases: `lq`, `quote`)* — Quote a message link or replied message, with optional commentary text.

### Admin Settings (`[p]linkquoteset` / `[p]lqset`)
*Requires `Manage Server` or Admin permissions.*

* `[p]linkquoteset toggle` — Turn automatic link quoting on or off.
* `[p]linkquoteset delete` — Toggle deleting the user's original message after auto-quoting (requires `Manage Messages` on the bot).
* `[p]linkquoteset mode <off|whitelist|public>` — Set cross-server quoting mode.
* `[p]linkquoteset whitelist <server_id>` — Add or remove a companion server ID for mutual cross-server quoting.
* `[p]linkquoteset ignorechannel <channel>` — Ignore or unignore a channel, thread, or category.
* `[p]linkquoteset ignorerole <role>` — Ignore or unignore a role from automatic link quoting.
* `[p]linkquoteset allowrole <role>` — Restrict quoting to specific roles (when non-empty, only listed roles and bot owners can quote).
* `[p]linkquoteset settings` *(alias: `showsettings`)* — View current settings.

---

## Cross-Server Modes, Permissions & Ignored Channels

Both servers must allow cross-server quoting for quotes between them to work.

| Source Server (where message is from) | Destination Server (where link is sent) | Status |
| :--- | :--- | :---: |
| **`off`** | Any | Blocked |
| Any | **`off`** | Blocked |
| **`whitelist`** | **`whitelist`** | Allowed if both servers whitelist each other |
| **`whitelist`** | **`public`** | Allowed if Source whitelists Destination |
| **`public`** | **`whitelist`** | Allowed if Destination whitelists Source |
| **`public`** | **`public`** | Allowed |

* **Source Permissions:** Even when cross-server quoting is `public` or `whitelist`, the person requesting the quote **must be a member of the source server** with `Read Messages` and `Read Message History` in the quoted channel/thread.
* **Ignored Channels (`ignorechannel`):**
  * **Destination Auto-Quoting:** Links pasted inside an ignored channel, thread, or category are not auto-quoted.
  * **Cross-Server Source Protection:** Messages inside an ignored channel, thread, or category cannot be quoted by other servers.

---

## Privacy & Data

LinkQuoter does not persistently store any user data. All server settings are stored per-guild via Red's `Config`.

---

## Credits & License

* Adapted from code by [PhenoM4n4n](https://github.com/phenom4n4n) and [AAA3A](https://github.com/AAA3A-AAA3A).
* MIT License.
