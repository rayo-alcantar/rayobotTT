# Changelog

All notable changes to RayoBotTT are documented in this file.

## [1.4.1] - 2026-12-29

### Fixed
- **Cookie-less YouTube Extraction Without PO-Token Env Var**: `build_youtube_extractor_args()` now always uses `["mweb", "web_embedded"]` whenever no cookie file is active, even when `RAYOBOT_YTDLP_POT_PROVIDER_URL` is unset (such as manual installs or first-time setups outside Docker Compose). Previously, leaving `RAYOBOT_YTDLP_POT_PROVIDER_URL` empty fell back to `player_client=["default"]`, causing YouTube to reject public videos with `Sign in to confirm you're not a bot` / cookie errors. When a PO-token provider URL is configured, `youtubepot-bgutilhttp` is still wired in automatically.

## [1.4.0] - 2026-12-27

### Added
- **Smart Music Recommendations (`recommend_music`, `rec`)**: Lightweight recommender using the existing Gemini client (`thinking_level="low"` with retry fallback if a model rejects `thinkingConfig`) to suggest 1–5 songs tailored to mood/context, the currently playing track, user `music_taste` memory, favorites, and recent tracks (with brief reasons and automatic YouTube search fallback if AI is unavailable). Supports `rec play [mood]` to start playing the top recommendation immediately.
- **Automatic Next-Track Autoplay (`configure_autoplay`, `ap`)**: When the queue ends (`NoNextTrackError`) in non-`SingleTrack` / non-`Direct` playback, `Player` now fetches and queues the next unseen track automatically via `autoplay_callback`, keeping a bounded deduplication history so it never repeats recent or seed tracks.
- **Configurable Autoplay Modes (Admin)**: Persisted in `ai_settings.json` (`autoplay_enabled` defaults to `false`, `autoplay_mode` defaults to `"smart"`). Admins can toggle or switch between `"smart"` (AI-powered with YouTube fallback) and `"related"` (zero-cost YouTube search only) via `ap [on|off|smart|related]` or natural-language chat using `configure_autoplay`.
- **Gemini System Prompt Awareness**: Updated `build_system_instruction` so the bot understands natural-language requests for music recommendations and autoplay configuration (e.g., turning autoplay on/off or switching between `smart` and `related` modes).

## [1.3.0] - 2026-12-25

### Added
- **Gemini 4 Helium & Gemini 3.5 Compatibility**: Added curated catalog, alias resolution (supporting friendly names and Spanish accents such as `helium`, `4 helium`, `3.5 flash`, `3.5 flash lite`, `hidrógeno`, `neón`), `minimal`/`xhigh` thinking-level support, and automatic retry fallback if a model rejects `thinkingConfig`.
- **Live Admin Model Switching (`list_ai_models`, `set_ai_model`)**: Admins can ask the bot to list available chat-compatible Gemini models from the live `/v1beta/models` API (with curated fallback catalog, filtering out TTS/image/music/transcribe models) and switch `GEMINI_MODEL` / `GEMINI_THINKING_LEVEL` atomically in `data/.env` while preserving comments and file permissions (`0600`).
- **Optional Graceful Restart on Model Change**: Changes reload live on the next AI request without downtime, and `set_ai_model` supports `restart_bot=true` to schedule a graceful restart when requested or needed.

## [1.2.2] - 2026-12-18

### Fixed
- **YouTube PO-Token Client Fallback (`bgutil-ytdlp-pot-provider`)**: Added `web_embedded` fallback after `mweb` (`player_client=["mweb", "web_embedded"]`) in cookie-less PO-token mode, centralized `yt-dlp` extractor configuration across streaming and downloads, raised `socket_timeout` to `10` seconds, and pinned `yt-dlp[default]>=2026.12.12` / `bgutil-ytdlp-pot-provider>=2.0.2`.
- **YouTube Cookie Path Resolution & Auto-Detection**: Automatically detects non-empty `cookies.txt` or `cookie.txt` inside `config_dir` (such as `data/`), resolves relative `services.yt.cookiefile_path` entries against `config_dir`, supports `"none"`/`"off"`/`"false"`/`"disabled"` to force cookie-less mode, and logs clear warnings when configured or auto-detected cookie files are missing, empty, or unreadable.
- **Docker Build Context Exclusion (`.dockerignore`)**: Excluded `data/`, `memory/`, `.env`, `config.json`, cookie files, logs, and cache files from the Docker build context (while keeping `.env.example` and `config_default.json`) so `docker compose up -d --build` does not fail on `0700` `data/memory/` permissions or copy runtime secrets into images.

## [1.2.1] - 2026-12-13

### Fixed
- **Zero-Argument Command Natural-Language Routing**: Natural-language messages starting with zero-argument single/short command tokens followed by text (such as `"q traes de nuevo"` or `"s claro"`) now route to Gemini instead of executing `QuitCommand` (`q`) or `StopCommand` (`s`).
- **Audio Input Device Reuse on TeamTalkPy 5.16+**: Prevented `RuntimeError: Failed to initialize input device` when resuming or starting playback after pausing/stopping by keeping `_input_device_initialized` intact when `closeSoundInputDevice` is absent and checking `SND_INPUT_READY`.

## [1.2.0] - 2026-12-13

### Added
- **Track Download & Channel Upload (`yt-dlp`)**: Added `download_and_upload_track` and `get_channel_files` tools so users can download the currently playing track or any requested song/URL (`m4a`, `mp3`, or `best`) and upload it directly to a TeamTalk channel with pre-download and pre-upload disk-quota verification.
- **Channel Storage, Server Config & Lifecycle Tools (Admin)**: Added `delete_channel_file`, `update_channel_settings` (live `nDiskQuota`, topic, and max users updates via `doUpdateChannel` + `doSaveConfig`), `get_server_and_bot_config`, `update_server_properties`, `update_bot_config`, and `restart_service`.
- **Persistent Agentic Task Scheduler**: Replaced the commented scheduler stub with a thread-safe `TaskScheduler` (`data/scheduled_tasks.json`) supporting delayed one-shot, interval, and daily UTC tasks (`schedule_task`, `list_scheduled_tasks`, `manage_scheduled_task`, plus classic admin `sched` command).
- **Changelog & Update Checker**: Added `CHANGELOG.md`, `get_changelog_and_updates` (checks local notes and compares against the remote GitHub repository), and admin `self_update_bot` (supports `RAYOBOT_SELF_UPDATE_CMD` or clean git checkouts).

### Fixed
- **Spanish Accented Natural-Language Routing**: Updated `CommandProcessor.parse_command` regex (`[^\W\d_]+`) so accented words starting with a command letter (for example, `"bórrala"`, `"súbele"`, `"pónmela"`) route to natural-language Gemini handling instead of triggering single-letter playback commands.
- **Upload Reliability**: Checked admin privileges in classic `dl` (`DownloadCommand`), added pre-upload channel disk-quota checks to `Uploader`, and relaxed `FILE_NEW` filtering to confirm uploads in any channel.

### Removed
- Removed unused `.github/workflows/ci.yml`.

## [1.1.0] - 2026-12-13

### Added
- **OpenClaw-Style Persistent Memory Harness (`data/memory/`)**: Added thread-safe self-editable Markdown memory (`IDENTITY.md`, `SOUL.md`, `MEMORY.md`, `IDEAS.md`, `users/<username>.md`, `journal/YYYY-MM-DD.md`) with automatic `.history/` backups, atomic writes, secret redaction, and keyword recall tools.
- **Selective Channel Chat Mode (OFF by default)**: Added `ChannelChatManager` and admin `chat [on|off|smart|mentions|status]` command with alias detection, low-signal noise filtering, active-window/spontaneous cooldowns, strict `[SILENT]` gating, and isolation from private DM histories.
- **Dynamic AI Welcome Greetings & Gender Resolution**: Added Gemini 4 welcome greeting generation with varied fallback template pools, active post-login `getUser` polling, `USER_UPDATE` tracking, and locked per-user gender overrides.

### Fixed
- Guarded `TeamTalk.close_input_device()` when `closeSoundInputDevice` is absent in TeamTalkPy 5.16+.

## [1.0.0] - 2026-12-10

### Added
- Initial RayoBotTT release: Gemini 4 agentic assistant with Google Search grounding and RBAC tools, cookie-less YouTube playback via `bgutil-ytdlp-pot-provider`, TLS support, Docker Compose deployment, and VPS deployment guide.
