# OSRS Competition Bot

Discord bot for running Old School RuneScape competitions.

## Commands

| Command | Who | What |
|---|---|---|
| `/init host_role announcement_channel admin_channel signup_channel captain_role` | Manage Server permission | Sets the Host role and the bot's channels for this server (all required), and optionally the Captain role. Run again to change them |
| `/competition start` | Host role | Opens a form (name, start, end, buy-in amount, default `5m`; dates in UTC, `YYYY-MM-DD HH:MM`), then schedules the competition (only one competition can be active at a time: a new one is refused until the current one has ended or is deleted), announces it, and posts a host panel in the competition admin channel |
| `/signup` | Everyone | Same as the **Manage signup** button: if you haven't signed up yet, opens a form (OSRS username, captain Yes/No/Maybe, estimated EHB 0-2 … 10+, Combat Achievement tier Easy … Grandmaster, optional partner picked from the server members, who can't already have another partner). If you have, shows your signup with **Edit** and, if you have a partner, **Remove partner** (both until signups close) and **Drop out** (until the competition ends) buttons. Dropping out keeps your signup but removes your public signup message and marks you as dropped out for the Hosts; while signups are open, clicking Manage signup again puts you straight back in with the same answers |
| `/signup-status player` | Host role | Shows that player's signup for the current (or next) competition: the same card and buttons as in the competition admin channel, visible only to you |
| `/buyin player` | Host role | Marks that player as bought in for the current competition (optional `donation`: a buy-in donation with free spots pays for it) (same as *Mark bought in* on their card). Works before they sign up too: the buy-in is applied as soon as they do. With no competition running or upcoming, it's held for the next competition |
| `/donation add donor` | Host role | Form to record a donation from that member: amount (`50m`, `1.5b`), type (prize for a goal, prize pool, buy-ins for players, buy-ins for captains), goal, number of people. Without a competition it's held for the next one |
| `/donation list` | Host role | Lists the donations privately (also the host panel's *Donations* button), with a picker to remove one added by mistake |
| `/captain player` | Host role | Chooses a player as captain and gives them the Captain role, or undoes that; type part of the RSN. Who said yes is listed first, then maybe |
| `/prizepool` | Everyone | Shows the current competition's prize pool (only to you): buy-ins paid by players × the buy-in, plus all donations |
| `/dev-reset` | Manage Server permission, **dev only** | Deletes all competitions and signups in the server, plus their messages (announcements, host panels, signup messages), after a confirm button. Only exists when `APP_ENV=dev` |
| `/dev-test-comp players` | Manage Server permission, **dev only** | Creates a test competition starting 1 day from now and ending 1 week after that, with announcement and host panel like `/competition start`. Optional `players` (max 200) fills it with random made-up players: captains, maybes, partners, most of them bought in |
| `/dev-add-players names count bought_in partners` | Manage Server permission, **dev only** | Signs up made-up players (`Zezima, Woox`) without a Discord account, with random answers. Run it again with the same names to change whether they bought in; `partners` pairs them up. Or `count` instead of `names`: that many random players (without messages in the signup channel) |

**Channels:** the *announcement channel* (public) gets competition news; the *signup channel* (public) has one message per player, "@player (RSN) has signed up", which the bot edits whenever the signup changes; the *competition admin channel* (Hosts only) holds the host panels and a copy of each signup with an Edit button.

**Signup cards for Hosts:** signups are not posted in the competition admin channel. A Host sees a player's signup card privately with `/signup-status player` or the host panel's *Manage → Player signups* (pick a player). The card has *Mark bought in* / *Undo buy-in*, *Edit signup* and *Remove partner* (also after signups close) and *Drop out* (straight away, no confirm; the card then shows which Host did it); a dropped-out card has *Undo drop out*.

**Signup list and payment reminder:** *Manage → Player signups* lists everyone (not bought in, bought in, dropped out) with their EHB guess, Combat Achievement tier, captain answer and partner; pick a player to open their card. *Remind unpaid* pings the players who haven't bought in yet, in one message in the signup channel; a new reminder replaces the previous one.

**Captains**: Hosts choose them with `/captain`, any time before the draft starts; a captain's partner becomes captain too. Every captain gets a team when the draft starts. If `/init` has a `captain_role`, the bot gives captains that role and takes it back when they aren't captain anymore (within a minute, also after dropping out or when the competition is deleted). It only takes back roles it gave itself. After a competition ends they keep it until there's a new one. The bot needs the *Manage Roles* permission, and its own role must be above the Captain role in Server Settings → Roles.

**Draft** (on the website, needs `WEBSITE_URL`): *Manage → Draft page* gives Hosts two links. The **public page** (`/c/<key>/draft`, also linked from the competition's page) shows the teams, whose turn it is and who's left, and updates by itself. The **secret page** (`/draft/<secret key>`) runs the draft: start, pick, undo, reset, and link partners who weren't named back. Anyone with that link can do all of this, so only share it with people who may pick, and show the public page on a livestream. *New secret link* replaces it; the old one stops working. *Captain links* gives every captain's team its own secret link (`/captain/<secret key>`), for captains who pick themselves: it can only pick, only for that team and only on its turn. Starting is possible once a draft date is set and signups have closed, and makes a team for each captain. The pick order is random and snakes (1-2-3, 3-2-1). Every turn is 2 picks; a captain without a partner gets 3 in their first turn. Partners (players who named each other) always end up in the same team. If the players don't divide evenly, some teams get one extra.

**Buy-ins:** every signup card (public, the Hosts' card, and the player's own overview) is **yellow** until a Host clicks *Mark bought in* (💰) on the player's signup card; the card then turns its normal colour and shows when and by whom, and the public message says "has signed up and bought in 💰". *Undo buy-in* reverses it. (Discord has no yellow buttons, so the button is grey.)

**Host panel** (Hosts only): shows the competition dates, the number of signups, how many bought in, how many dropped out, and pending buy-ins (players marked with `/buyin` who haven't signed up yet), kept up to date automatically. One **Manage** button opens a private menu with: *Pending buy-ins* (private list of those players, when and by whom, with a picker to remove one added by mistake; `/pending-buyins` shows the same, also for buy-ins held while there is no competition), *Edit details* (name, start, end, buy-in), *Set draft* (draft date/time + how many hours before the draft signups close, default 3) and *Delete* (after a confirm: deletes the competition, its signups and all its messages, including the panel). Setting or changing the draft is announced to players in the announcement channel, with the signup deadline. Both public announcements (new competition, draft) have a **Manage signup** button that opens the same form as `/signup` for that competition. Until a draft is set, signups stay open until the competition starts.

## Setup

1. Create a bot in the [Discord Developer Portal](https://discord.com/developers/applications), copy its token, and invite it with the `bot` and `applications.commands` scopes (permissions: Send Messages, Embed Links, Manage Roles).
2. Enable Developer Mode in Discord (Settings → Advanced) and copy your server ID (right-click the server → Copy Server ID).
3. Copy `.env.example` to `.env.dev` (and `.env.prod` for production) and fill in the token, server ID and database password.
4. Start it:

```sh
docker compose up -d --build                 # dev
APP_ENV=prod docker compose up -d --build    # prod
```

5. In Discord, a server admin runs `/init` to choose the Host role, the public announcement channel, the Hosts-only competition admin channel and the public signup channel.

To hide `/competition` from regular members in the Discord UI as well, use Server Settings → Integrations → your bot.

## Website

`docker compose up -d --build` also starts the public website (which is also where the draft is run) at <http://localhost:8000> (set `WEBSITE_PORT` to use another port). It lists the competitions; each has its own page (`/c/<competition key>`, the key is at the bottom of the host panel) with the name, prize pool, schedule, who signed up and who bought in. Only OSRS usernames are shown, no Discord accounts or other signup answers.

It's only reachable from the machine it runs on. In production, Caddy puts it online with HTTPS.

Set `WEBSITE_URL` in `.env.<env>` to its public address (e.g. `https://comp.example.com`) to make the title of Discord announcements a link to the competition's page. Leave it empty for a plain title.

## Deploying

See [docs/DEPLOY.md](docs/DEPLOY.md) for putting it all on a server, step by step.

## Development

```sh
docker compose run --rm --build test        # tests
docker compose run --rm test ruff check .   # lint
```

GitHub runs these on every pull request too, together with the database migrations and the Docker builds. A pull request can only be merged when they pass.
