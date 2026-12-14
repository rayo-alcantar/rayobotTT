# Changelog

All notable changes to RayoBotTT are documented in this file.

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
