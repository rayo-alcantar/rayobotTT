# RayoBotTT

An AI-powered TeamTalk 5 media streaming and server assistant bot built with Google Gemini 4, natural-language control, cookie-less YouTube playback via BgUtils PO Tokens, and Docker Compose.

Based on [TTMediaBot](https://github.com/gumerov-amir/TTMediaBot) (MIT License), modernized and extended as a standalone product.

## Key Features

- **Gemini 4 Agentic Assistant (`gemini-4-hydrogen` default)**:
  - Talk naturally in private TeamTalk messages (`"play the song that goes..."`, `"who is online?"`, `"turn volume down to 30"`) or use explicit `g <question>` (`g reset` clears per-user conversation memory).
  - Combines **Google Search grounding** with real **Function Calling** (`include_server_side_tool_invocations`), so users can describe a song by lyrics or clues, have the bot look it up online, and start playing it immediately.
  - All classic single-letter TeamTalk commands (`p`, `s`, `v`, `n`, `b`, `h`, `f`, `r`, `m`, etc.) remain intact.
- **Selective Channel Chat Mode (OFF by default)**:
  - Toggleable via admin command `chat on` / `chat off` (`chat smart`, `chat mentions`, `chat status`) or natural-language admin instruction (`configure_channel_chat`).
  - Supports `"smart"` mode (responds to direct name/alias mentions, active follow-ups, or open questions while staying `[SILENT]` during private banter or filler noise) and `"mentions_only"` mode, with per-channel cooldowns and optional channel allowlists.
- **OpenClaw-Style Persistent Memory Harness (`data/memory/`)**:
  - Stores self-editable Markdown files (`SOUL.md`, `IDENTITY.md`, `MEMORY.md`, `IDEAS.md`, `users/<username>.md`, and `journal/YYYY-MM-DD.md`) with atomic writes, automatic `.history/` backups on core edits, keyword search, and secret redaction.
  - Supports gender-accurate welcome greetings (`welcome_ai_enabled` + varied fallback pools) using live post-login status verification and per-user locked gender overrides.
- **Role-Based Server, Storage & Admin Powers**:
  - **Standard users**: play/search YouTube, play direct stream URLs, control playback/volume/speed/mode, view recents/favorites, list channels and connected users, inspect channel file storage (`get_channel_files`), read release notes and check for updates (`CHANGELOG.md` / `get_changelog_and_updates`), and download/upload the current track or any requested song via `yt-dlp` (`download_and_upload_track`) with automatic pre-upload channel disk space checks.
  - **Admins only**: move users (or move the bot itself into any channel—even password-protected channels—using admin `doMoveUser`), kick users, send channel/user/server-wide broadcasts, toggle welcome greetings and channel chat (`ai_settings.json`), list and switch the active Gemini AI model live (`list_ai_models`, `set_ai_model`, supporting Gemini 4 Hydrogen/Helium/Neon/Carbon/Argon, Gemini 3.5 Flash/Flash Lite, and natural-language aliases with optional graceful restart), delete channel files (`delete_channel_file`), resize channel disk quotas/settings live (`update_channel_settings`), inspect/update TeamTalk server properties and `config.json` (`update_server_properties`, `update_bot_config`), restart the bot (`restart_service`), schedule one-shot or recurring agentic tasks (`schedule_task` / `scheduled_tasks.json`), inspect recent bot logs, check host system metrics, and run Python 3 in an isolated subprocess (`python3 -I` with `.env` secrets stripped).
- **Cookie-less YouTube Playback (`bgutil-ytdlp-pot-provider`)**:
  - Bundled `docker-compose.yml` runs `brainicism/bgutil-ytdlp-pot-provider:2.0.2-deno` alongside RayoBotTT and wires `RAYOBOT_YTDLP_POT_PROVIDER_URL` into `bot/services/yt.py` (`player_client=["mweb", "web_embedded"]` when no cookie file is active), avoiding manual browser cookie exports for public videos.
  - Optional cookie fallback is automatic: drop `cookies.txt` or `cookie.txt` into `data/` (with readable permissions, e.g., `chown 999:999`), or set `services.yt.cookiefile_path` to a relative filename or absolute path (set `"none"` to force cookie-less mode even if a cookie file exists in `data/`). This is helpful for age-restricted content or VPS datacenter IPs flagged by YouTube.
- **Modern Runtime & TLS Support**:
  - Supports encrypted TeamTalk 5 servers (`"encrypted": true` in `config.json`), non-blocking `ThreadPoolExecutor` command workers, SQLite cache storage, and automated test coverage (`pytest`).

## Quick Start (Docker Compose — Recommended)

For a full walkthrough covering firewall/ports, permissions, TLS, verification, and troubleshooting on Linux servers, see the [VPS Deployment Guide](docs/vps-deployment.md).

1. **Clone the repository**:
   ```bash
   git clone https://github.com/rayo-alcantar/rayobotTT.git
   cd rayobotTT
   ```

2. **Prepare the `data/` directory**:
   ```bash
   mkdir -p data
   cp config_default.json data/config.json
   cp .env.example data/.env
   ```
   - Edit `data/config.json` with your TeamTalk server details (`hostname`, `tcp_port`, `udp_port`, `encrypted`, `nickname`, `username`, `password`, `users.admins`) and set Docker's PulseAudio null sink (`"output_device": 1`, `"input_device": 5`, verified with `--devices`).
   - Edit `data/.env` and set `GEMINI_API_KEY` (plus optional `GEMINI_MODEL`, `GEMINI_THINKING_LEVEL`, `BOT_NAME`, `BOT_SERVER_NAME`, `BOT_PERSONA`).
   - Match permissions to the container user (`sudo chown -R 999:999 data && chmod 600 data/.env data/config.json`).

3. **Launch RayoBotTT + PO Token Provider**:
   ```bash
   docker compose up -d --build
   ```

4. **Check logs**:
   ```bash
   docker compose logs -f rayobot
   ```

## Manual Installation (Linux / Windows)

1. Install Python 3.12+, `libmpv2` (or `libmpv` DLL on Windows via `tools/libmpv_win_downloader.py`), `ffmpeg`, `gettext`, and `deno` (for `yt-dlp` JS challenge solving).
2. Install Python dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Download TeamTalk SDK binaries and compile localization files:
   ```bash
   python tools/ttsdk_downloader.py
   python tools/compile_locales.py
   ```
4. Create `config.json` and `.env` in the same config directory (`cp config_default.json config.json && cp .env.example .env`), list audio devices if needed, and start the bot:
   ```bash
   # Linux
   ./RayoBotTT.sh --devices
   ./RayoBotTT.sh -c config.json

   # Windows
   python RayoBotTT.py --devices
   python RayoBotTT.py -c config.json
   ```

## Configuration

### Environment Variables (`data/.env`)

`.env` is reloaded on every AI request so model or search toggles take effect immediately without restarting the bot:

| Variable | Default | Description |
| --- | --- | --- |
| `GEMINI_API_KEY` | *(required for AI)* | Google AI Studio / Gemini API key (sent only via `x-goog-api-key` header) |
| `GEMINI_MODEL` | `gemini-4-hydrogen` | Any Gemini model (`gemini-4-hydrogen`, `gemini-4-helium`, `gemini-helium`, `gemini-4-neon`, `gemini-4-carbon`, `gemini-4-argon`, `gemini-3.5-flash`, `gemini-3.5-flash-lite`, etc.) |
| `GEMINI_THINKING_LEVEL` | `low` | Thinking budget (`minimal`, `low`, `medium`, `high`, `xhigh`) |
| `GEMINI_ENABLE_SEARCH` | `true` | Enable Google Search grounding (`true`/`false`) |
| `BOT_NAME` | `config.teamtalk.nickname` | Assistant name in system prompt and welcome greetings |
| `BOT_SERVER_NAME` | `config.teamtalk.hostname` | Server name used in system prompt and welcome greetings |
| `BOT_PERSONA` | *(empty)* | Optional extra persona instructions appended to the system prompt |

### Classic & Natural-Language Commands

- **Natural language (direct message)**: just message the bot normally (e.g., `"play the Luis Miguel song that says no culpes a la noche"`, `"who is in the server?"`, `"move alice to /Music"`, `"turn off welcome greetings"`, `"check the last 20 log lines"`).
- **`g <question>` / `g reset`**: explicit Gemini prompt or reset per-user conversation memory.
- **Classic commands**: `h` (help), `a` (about), `p [query]` (play/pause), `u <url>` (play URL), `s` (stop), `n` / `b` (next/previous), `v [0-100]` (volume), `sp [speed]`, `sb` / `sf` (seek), `m [mode]` (playback mode), `f` (favorites), `r` (recents), `sv` (service), `dl` (upload track), plus admin `chat [on|off|smart|mentions|status]` and `sched [list|del ID|run ID|on ID|off ID]`.

## Security & Privacy Model

- **Admin isolation**: Server-control, channel-chat configuration, file deletion, channel quota & server/bot config updates, service restart, task scheduling, core memory editing (`memory_edit_core`), log, system-status, and Python tools are omitted from Gemini tool declarations and rejected with `Permission denied` at execution time for non-admin users.
- **Isolated Python execution**: `run_python` runs `python3 -I -c ...` in `/tmp` with a sanitized environment (`GEMINI_API_KEY` stripped) and automatic output redaction.
- **Secrets outside image**: `.env`, `config.json`, `cookies.txt`, `ai_settings.json`, `scheduled_tasks.json`, and `memory/` live in the mounted `data/` directory and are excluded from git and Docker images.

## Running Tests

```bash
pip install pytest -r requirements.txt
python -m compileall -q bot tests RayoBotTT.py downloader.py mpv.py
pytest -q
```

## Credits & License

- Built upon [gumerov-amir/TTMediaBot](https://github.com/gumerov-amir/TTMediaBot) and TeamTalk 5 SDK by BearWare.dk.
- Licensed under the [MIT License](LICENSE).
