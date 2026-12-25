# Deploying RayoBotTT on a Linux VPS

Deploy **RayoBotTT** and its bundled YouTube PO Token provider (`bgutil-ytdlp-pot-provider`) on a Linux VPS using Docker Compose so the bot connects reliably, streams audio over a headless PulseAudio null sink, and plays public YouTube tracks without manual browser cookie exports.

## Prerequisites

- A Linux VPS (Debian or Ubuntu recommended, x86_64/amd64) with Docker Engine and Docker Compose v2 (`docker compose version`).
- A reachable TeamTalk 5 server (hostname/IP, TCP & UDP ports, user account, admin list, and whether `"encrypted": true` TLS is enabled).
- A Google AI Studio Gemini API key (`GEMINI_API_KEY`) for Gemini 4 chat, web search, and agentic server control.

## Quick Path

1. **Clone the repository onto the VPS**:
   ```bash
   sudo git clone https://github.com/rayo-alcantar/rayobotTT.git /opt/rayobotTT
   cd /opt/rayobotTT
   ```

2. **Create `data/` from the templates**:
   ```bash
   mkdir -p data
   cp config_default.json data/config.json
   cp .env.example data/.env
   ```

3. **Configure `data/config.json`**:

   Edit `data/config.json` with your TeamTalk server settings and set the Docker PulseAudio null-sink device indices:

   | Key | Recommended Value | Purpose |
   | --- | --- | --- |
   | `general.language` | `"en"` or `"es"` | Bot localization and welcome greetings |
   | `sound_devices.output_device` | `1` | Routes `mpv` audio to `RayoBotTTNull` inside the container |
   | `sound_devices.input_device` | `5` | Captures `Monitor of RayoBotTTNull` into TeamTalk |
   | `teamtalk.hostname` | `"your-teamtalk-host"` | TeamTalk server address (`localhost` works too via `network_mode: host`) |
   | `teamtalk.tcp_port` / `udp_port` | `10333` | TeamTalk server ports |
   | `teamtalk.encrypted` | `true` or `false` | Set `true` if your TeamTalk 5 server uses TLS certificates |
   | `teamtalk.nickname` | `"RayoBotTT"` | Display name in TeamTalk |
   | `teamtalk.username` / `password` | Your bot account | Bot TeamTalk credentials (give admin rights if using move/kick/broadcast tools) |
   | `teamtalk.users.admins` | `["your_tt_username"]` | TeamTalk usernames allowed to run admin commands and admin AI tools |
   | `services.yt.cookiefile_path` | `""` | Leave empty for cookie-less `mweb`/`web_embedded` + `pot-provider` playback, drop `data/cookies.txt` or `data/cookie.txt` for auto-detection, or set `"none"` to force cookie-less mode |

4. **Configure `data/.env`**:

   ```dotenv
   GEMINI_API_KEY=your_google_ai_studio_api_key
   GEMINI_MODEL=gemini-4-hydrogen
   GEMINI_THINKING_LEVEL=low
   GEMINI_ENABLE_SEARCH=true

   # Optional assistant identity overrides
   BOT_NAME=RayoBotTT
   BOT_SERVER_NAME=My TeamTalk Server
   BOT_PERSONA=
   ```

   `data/.env` is reloaded on every AI request, so model or persona changes apply immediately without restarting the container. Admins can also ask the bot in TeamTalk to list available models and switch models live (for example, to `gemini-4-helium`, `gemini-3.5-flash`, or `gemini-3.5-flash-lite`) with optional graceful restart.

5. **Build the image and lock `data/` permissions**:

   ```bash
   docker compose build
   docker compose run --rm --no-deps --entrypoint id rayobot
   ```

   Match `data/` ownership to the non-root `rayobot` user reported by `id` (typically `999:999`) and restrict secret files:

   ```bash
   sudo chown -R 999:999 data
   chmod 600 data/.env data/config.json
   ```

6. **Start the stack**:

   ```bash
   docker compose up -d
   ```

## Verification Checklist

Run these checks from `/opt/rayobotTT` to confirm everything is healthy:

- [ ] **Containers running with zero restarts**:
  ```bash
  docker compose ps
  docker inspect --format '{{.Name}} restarts={{.RestartCount}} status={{.State.Status}}' rayobottt rayobottt-pot-provider
  ```
- [ ] **Virtual audio devices match `data/config.json`**:
  ```bash
  docker compose exec rayobot ./RayoBotTT.sh --devices
  ```
  Confirm output `1: RayoBotTTNull` and input `5: Monitor of RayoBotTTNull`. If your build assigns different numbers, update `sound_devices` in `data/config.json` and run `docker compose restart rayobot`.
- [ ] **PO Token provider responds on localhost**:
  ```bash
  curl -sS http://127.0.0.1:4416/ping
  ```
- [ ] **Bot started and logged into TeamTalk**:
  ```bash
  tail -n 30 data/RayoBotTT.log
  ```
  You should see `Started` without tracebacks.
- [ ] **Live TeamTalk test**: send `h` (classic help) and a natural-language private message (for example, `"who is online?"` or `"play <song name>"`) to the bot in TeamTalk.
- [ ] **Optional Channel Chat & Persistent Memory**: Channel Chat starts **OFF** by default in `data/ai_settings.json`. Admins can toggle it anytime via `chat on` / `chat off` (or `chat smart` / `chat mentions`) or via natural-language admin message, and customize `data/memory/SOUL.md`, `IDENTITY.md`, `MEMORY.md`, `IDEAS.md`, and `users/<username>.md`.
- [ ] **Downloads, Quotas & Scheduled Tasks**: Users can request track downloads/uploads with automatic channel disk-quota verification; admins can manage channel files, update quotas/config live, restart the bot, and manage persistent scheduled tasks (`sched` / `data/scheduled_tasks.json`).

## Maintenance & Troubleshooting

### Updating RayoBotTT

```bash
cd /opt/rayobotTT
git pull --ff-only
docker compose up -d --build
```

### Viewing Logs & Restarting

```bash
docker compose logs -f rayobot
docker compose restart rayobot
```

### Common Pitfalls

| Symptom | Cause | Fix |
| --- | --- | --- |
| Port `4416` bind error on startup | An older PO-token container is already using `127.0.0.1:4416` | Stop/remove the old PO-token container before `docker compose up -d` |
| `Permission denied` reading `data/config.json` or writing logs | `data/` is owned by `root` instead of the `rayobot` UID/GID | Check `docker compose run --rm --no-deps --entrypoint id rayobot` and `chown -R <uid>:<gid> data` |
| `permission denied` on `data/memory` during `docker compose up -d --build` | Older `.dockerignore` files did not exclude `data/` and `data/memory/` (`0700` owned by UID `999`) | Pull the latest `.dockerignore` (`git pull --ff-only`) so `data/` and `memory/` are excluded from the build context |
| YouTube `LOGIN_REQUIRED` even with `pot-provider` running | Datacenter IP flagged by YouTube or stale `yt-dlp` / single-client failure | Rebuild so `yt-dlp >= 2026.12.12` and `["mweb", "web_embedded"]` fallback are active; if the VPS IP is strictly flagged, place `cookies.txt` or `cookie.txt` in `data/` with `chown 999:999` (auto-detected) or set `services.yt.cookiefile_path` |
| Bot joins channel but sends no audio | `sound_devices` in `data/config.json` stayed at `0` / `0` | Run `docker compose exec rayobot ./RayoBotTT.sh --devices` and set `output_device: 1`, `input_device: 5` (or the printed indices for `RayoBotTTNull`) |
| Bot fails to connect to TeamTalk | TLS server mismatch on port `10333` | Verify `"encrypted": true` in `data/config.json` when the TeamTalk 5 server enforces TLS |
| Migrating from legacy `TTMediaBot` | Legacy filenames (`TTMediaBotCache.dat`, `TTMediaBot.log`) differ from defaults | Rename `TTMediaBotCache.dat` to `RayoBotTTCache.dat` and ensure `general.cache_file_name` and `logger.file_name` match `data/config.json` |
