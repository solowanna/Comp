# Deploying

How to run the bot and website on one small server (VPS), with HTTPS. Everything runs in
Docker, so the server only needs Docker and Git.

| Container | What it does | Reachable from the internet |
|---|---|---|
| `bot` | The Discord bot; also updates the database when it starts | No |
| `website` | The public website | Only through Caddy |
| `caddy` | HTTPS for the website, gets and renews the certificate by itself | Yes, ports 80 and 443 |
| `db` | PostgreSQL | No |

The examples use `comp.example.com`; replace it with your own domain everywhere.

## 1. Before you start

- **A server** with Ubuntu (newest LTS) and about 4 GB of memory. Log in with an SSH key
  rather than a password.
- **A firewall** in the host's control panel that only allows incoming TCP 22 (SSH), TCP 80,
  TCP 443 and UDP 443. Don't rely on Ubuntu's own `ufw`: Docker opens ports past it.
- **A domain name**: add an `A` record for `comp.example.com` with the server's IPv4 address.
  Only add an `AAAA` record if the server's IPv6 works too. Check it with
  `nslookup comp.example.com` before step 4.
- **A second Discord bot** for production, made in the
  [Discord Developer Portal](https://discord.com/developers/applications). Don't reuse the dev
  bot's token: both would answer the same commands. Invite it with the `bot` and
  `applications.commands` scopes and the *Send Messages*, *Embed Links* and *Manage Roles* permissions.

## 2. Install Docker and Git

On the server, as root:

```sh
apt update && apt upgrade -y
apt install -y git curl
curl -fsSL https://get.docker.com | sh
docker compose version    # should print a version
```

## 3. Get the code and fill in the settings

```sh
git clone https://github.com/solowanna/Comp.git /opt/comp
cd /opt/comp

# Makes every `docker compose` command here use production, including Caddy.
printf 'APP_ENV=prod\nCOMPOSE_PROFILES=prod\n' > .env

cp .env.example .env.prod
chmod 600 .env.prod
openssl rand -hex 24      # prints a password to use for the database
nano .env.prod
```

In `.env.prod`:

| Setting | Value |
|---|---|
| `APP_ENV` | `prod` (this also leaves out the `/dev-...` commands) |
| `DISCORD_TOKEN` | The production bot's token |
| `GUILD_ID` | Your server's ID (Developer Mode on, right-click the server, Copy Server ID) |
| `WEBSITE_URL` | `https://comp.example.com`, with `https://` and without a `/` at the end |
| `POSTGRES_PASSWORD` | The password you just generated |

Leave the rest as it is. Choose the database password before the first start: changing it in
this file later doesn't change it in the database.

## 4. Start it

```sh
docker compose up -d --build
docker compose ps          # bot, website, caddy and db should all be "Up"
docker compose logs bot    # should end with "Logged in as ... (env=prod)"
```

Then:

1. Open `https://comp.example.com`. The first visit can take a minute while Caddy gets the
   certificate.
2. In Discord, run `/init` (needs *Manage Server*) to choose the Host role and the channels.

Everything starts again by itself after a crash or a reboot.

## Updating

```sh
cd /opt/comp
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > ~/before-update.dump
git pull
docker compose up -d --build
docker compose logs --tail 20 bot
docker image prune -f      # removes old images, to free up disk space
```

The bot and website are offline for a few seconds. Database changes are applied
automatically when the bot starts.

## Backups

**There is no automatic backup yet.** The database holds every signup, buy-in and donation, so
make one regularly:

```sh
cd /opt/comp
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > ~/comp-$(date +%F).dump
```

Copy it off the server too. From your own computer: `scp root@<server-ip>:comp-*.dump .`

To put a backup back (**this replaces everything that's in the database now**):

```sh
docker compose stop bot website
docker compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < ~/comp-2027-01-31.dump
docker compose up -d
```

Also keep a copy of `.env.prod` somewhere safe, such as a password manager. It isn't on GitHub.

**Never run `docker compose down -v`**: `-v` deletes the database. Use `docker compose stop` or
`docker compose down` without it.

## When something doesn't work

| Problem | Look at |
|---|---|
| Website doesn't open, or a certificate error | `docker compose logs caddy`. Usually the domain doesn't point to this server yet, or the firewall blocks port 80 or 443. |
| Website shows "502" or an error page | `docker compose logs website` |
| Bot is offline | `docker compose logs bot`. "Improper token" means `DISCORD_TOKEN` is wrong. |
| `caddy` is missing from `docker compose ps` | `.env` (not `.env.prod`) must contain `COMPOSE_PROFILES=prod`. |
| Changed `.env.prod` but nothing happened | `docker compose up -d` applies it; `restart` doesn't. |
