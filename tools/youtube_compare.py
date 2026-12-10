"""Bounded, read-only comparison of installed yt-dlp and the YouTube.js bridge.

Prints one shareable JSON report. Never prints raw extractor output or media URLs.
yt-dlp receives a temporary copy of cookies, so it cannot rotate the original file.
"""
import argparse
from collections import Counter
import contextlib
import hashlib
import importlib.metadata
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time


def digest(data):
    return hashlib.sha256(data).hexdigest()


def token(value):
    value = str(value or "")
    return value if re.fullmatch(r"[A-Za-z0-9_.:+ /-]{1,120}", value) else None


def failure(error):
    message = str(error).lower()
    markers = {
        "login_required": ["login_required", "sign in", "confirm login"],
        "http_403": ["403"], "http_429": ["429"],
        "no_hls": ["no readable hls manifest"], "no_formats": ["format is not available", "no video formats"],
        "n_challenge": ["n challenge", "nsig"], "timeout": ["timed out", "time budget"],
        "missing_dependency": ["no module named", "not found", "no such file", "impersonate target"],
        "bootstrap_context_missing": ["missing client visitor context"],
        "streaming_data_missing": ["streaming data not available"],
        "no_account_cookies": ["requires readable youtube account cookies"],
        "unplayable": ["unplayable", "video unavailable", "video is unavailable"],
        "dns_failure": ["failed to resolve", "getaddrinfo", "dns error", "name resolution"],
        "tls_certificate": ["certificate verify", "invalid peer certificate", "unknownissuer"],
        "connection_failure": ["connection refused", "connection reset", "error sending request", "network is unreachable"],
    }
    status = re.search(r"\b(?:http(?: error)?|status(?: code)?)\s*[:=]?\s*([45][0-9]{2})\b", message)
    return {"kind": type(error).__name__, "http_status": int(status[1]) if status else None,
            "categories": [key for key, values in markers.items() if any(v in message for v in values)] or ["unclassified"],
            "raw_message_omitted": True}


def cookie_report(path):
    data = Path(path).read_bytes()
    rows = []
    for line in data.decode("utf-8-sig", errors="replace").splitlines():
        if line.startswith("#HttpOnly_"):
            line = line[10:]
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != 7:
            continue
        domain, _, scope, _, expiry, name, value = fields
        host = domain.lstrip(".").lower()
        if host not in ("youtube.com", "www.youtube.com", "google.com", "www.google.com"):
            continue
        rows.append((domain, scope, expiry, name, value))
    counts = Counter(row[3] for row in rows)
    conflicts = sorted(name for name, count in counts.items() if count > 1 and len({r[4] for r in rows if r[3] == name}) > 1)
    return {"file_sha256": digest(data), "relevant_rows": len(rows),
            "rows": [{"domain": d, "path": p, "name": n,
                      "expired": e.isdigit() and 0 < int(e) <= time.time()} for d, p, e, n, _ in rows],
            "duplicate_names": sorted(n for n, count in counts.items() if count > 1),
            "conflicting_value_names": conflicts}


def version(package):
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return None


def executable_version(executable, flag, pattern):
    try:
        result = subprocess.run([executable, flag], capture_output=True, timeout=5)
        match = re.search(pattern, result.stdout.decode(errors="replace"))
        return match[1] if match else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def run_process(command, timeout, **kwargs):
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=os.name != "nt", **kwargs)
    try:
        return proc.communicate(timeout=timeout), proc.returncode
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            proc.kill()
        proc.communicate()
        raise


def pcm_test(url, args, headers=None, duration=None):
    # Forward only ordinary playback headers; never account credentials to media hosts.
    command = [args.ffmpeg, "-hide_banner", "-loglevel", "error", "-rw_timeout", "15000000"]
    for key, option in (("user-agent", "-user_agent"), ("referer", "-referer")):
        value = next((str(v) for k, v in (headers or {}).items() if k.lower() == key), None)
        if value and "\r" not in value and "\n" not in value:
            command += [option, value]
    command += ["-i", url, "-map", "0:a:0", "-vn", "-sn", "-dn", "-af", "asetpts=N/SR/TB",
                "-t", str(args.seconds), "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"]
    try:
        (audio, stderr), code = run_process(command, args.seconds + 35)
        actual = len(audio) / 192000
        expected = min(args.seconds, duration) if duration and duration > 0 else args.seconds
        return {"ok": code == 0 and actual >= expected - 0.5, "seconds": round(actual, 3),
                "expected_seconds": expected, "ffmpeg_exit": code, "nonzero": any(audio),
                "error": failure(stderr.decode(errors="replace")) if code else None}
    except Exception as exc:
        return {"ok": False, "error": failure(exc)}


class QuietLogger:
    def __init__(self):
        self.clients = []
        self.issues = set()

    def debug(self, message):
        match = re.search(r"Downloading ([a-zA-Z0-9_ -]+) player API JSON", message)
        if match and match[1] not in self.clients:
            self.clients.append(match[1])
        self.issues.update(failure(message)["categories"])

    info = debug
    warning = debug
    error = debug


def ytdlp_run(args):
    from yt_dlp import YoutubeDL
    logger = QuietLogger()
    youtube = {"player_skip": ["configs"], "player_client": ["default"]}
    options = {"skip_download": True, "format": "m4a/bestaudio/best[protocol!=m3u8_native]/best",
               "socket_timeout": 5, "cookiefile": args.cookiefile, "logger": logger,
               "quiet": True, "verbose": True, "noplaylist": True, "cachedir": False,
               "extractor_args": {"youtube": youtube}}
    if args.profile == "default":
        options["format"] = "bestaudio/best"
        options.pop("extractor_args")
    if args.profile == "scoolblindsharing":
        from yt_dlp.networking.impersonate import ImpersonateTarget
        options.update(format="bestaudio/best", socket_timeout=15,
                       impersonate=ImpersonateTarget.from_str("chrome"), nocheckcertificate=True,
                       js_runtimes={args.js_runtime: {}}, remote_components=["ejs:github"], lazy_playlist=True)
        youtube.update(player_client=["android", "ios", "web", "mweb"], fetch_pot=["auto"],
                       skip=["hls", "dash", "translated_subs"])
    result = {"profile": args.profile, "profile_source": "snapshot of repository service options; does not import running bot",
              "versions": {p: version(p) for p in ("yt-dlp", "yt-dlp-ejs", "curl-cffi")},
              "settings": {"format": options["format"], "extractor_args": options.get("extractor_args", {}),
                           "impersonate": "chrome" if args.profile == "scoolblindsharing" else None,
                           "js_runtime_requested": args.js_runtime if args.profile == "scoolblindsharing" else "installed defaults"}}
    started = time.monotonic()
    try:
        with YoutubeDL(options) as ydl:
            # Report the actual jar selection before extractor requests mutate it.
            header = ydl.cookiejar.get_cookie_header("https://www.youtube.com/") or ""
            pairs = sorted(filter(None, header.split("; ")))
            result["extractor_cookiejar"] = {"names": [p.split("=", 1)[0] for p in pairs],
                "selected_cookie_sha256": digest("\n".join(pairs).encode())}
            info = ydl.extract_info("https://www.youtube.com/watch?v=" + args.video, download=False)
            formats = info.get("requested_formats") or [info]
            chosen = next((f for f in formats if f.get("acodec") not in (None, "none") and f.get("url")), formats[0])
            result.update(resolve_ok=bool(chosen.get("url")), resolve_seconds=round(time.monotonic() - started, 2),
                selected={key: token(chosen.get(key)) for key in ("format_id", "protocol", "ext", "acodec", "vcodec", "__yt_dlp_client")},
                is_live=info.get("is_live") is True, live_status=token(info.get("live_status")),
                available_protocols=sorted({str(f.get("protocol")) for f in info.get("formats", []) if token(f.get("protocol"))}),
                fragments_present=bool(chosen.get("fragments")))
            if args.seconds and chosen.get("url"):
                result["pcm"] = pcm_test(chosen["url"], args, chosen.get("http_headers"),
                                         None if info.get("is_live") else info.get("duration"))
    except Exception as exc:
        result.update(resolve_ok=False, error=failure(exc))
    result["clients_requested"] = logger.clients
    result["log_categories"] = sorted(logger.issues - {"unclassified"})
    return result


def bridge_call(args, request, env):
    root = Path(args.bot_root) / "bot/services/ytjs"
    command = [args.deno, "run", "--quiet", "--no-prompt", "--allow-net", "--allow-env", "--allow-read",
               "--allow-write", "--allow-sys", "--config", str(root / "deno.json"), str(root / "bridge.ts")]
    proc = subprocess.run(command, input=(json.dumps({"id": 1, **request}) + "\n").encode(),
                          capture_output=True, timeout=70, env=env)
    records = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    record = next((r for r in records if r.get("id") == 1), None)
    diagnostics = []
    for line in proc.stderr.decode(errors="replace").splitlines():
        for prefix, fields in (("[ytjs-auth] ", ("cookie_header_present", "authorization_header_present", "authuser_header_present", "visitor_header_present")),
                               ("[ytjs-account] ", ("page_reports_logged_in", "login_marker_present"))):
            if line.startswith(prefix):
                raw = json.loads(line[len(prefix):])
                diagnostics.append({key: raw.get(key) is True for key in fields})
    if not record:
        raise RuntimeError("bridge returned no JSON response")
    return record, diagnostics


def ytjs_run(args):
    env = dict(os.environ)
    env.update(PANDORABOX_YTJS_COOKIES=args.cookiefile, PANDORABOX_YTJS_DIAGNOSTICS="1",
               PANDORABOX_YTJS_ACCOUNT_PROBE="1")
    root = Path(args.bot_root) / "bot/services/ytjs"
    result = {"account_page_is_diagnostic_only": True,
              "youtubejs_import": json.loads((root / "deno.json").read_text())["imports"].get("youtubei.js"), "runs": []}
    cookies, _ = bridge_call(args, {"op": "cookie_report"}, env)
    result["bridge_cookie_selection"] = cookies.get("result") if cookies.get("ok") else {"unavailable": True}
    for client in args.clients.split(","):
        started = time.monotonic()
        try:
            record, diagnostics = bridge_call(args, {"op": "stream", "id_or_url": args.video, "clients": [client]}, env)
            item = {"client_requested": client, "resolve_ok": record.get("ok") is True,
                    "resolve_seconds": round(time.monotonic()-started, 2), "diagnostics": diagnostics}
            if record.get("ok"):
                stream = record["result"]
                item.update(selected={"client": token(stream.get("client")), "ext": token(stream.get("ext"))}, is_live=stream.get("is_live"))
                if args.seconds:
                    item["pcm"] = pcm_test(stream["url"], args, duration=None if stream.get("is_live") else stream.get("duration"))
            else:
                item["error"] = failure(record.get("error", ""))
            result["runs"].append(item)
        except Exception as exc:
            result["runs"].append({"client_requested": client, "resolve_ok": False, "error": failure(exc)})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", required=True, choices=["yt-dlp", "youtubejs"])
    parser.add_argument("--video", default="PDDOkUq33Sw")
    parser.add_argument("--cookiefile", required=True)
    parser.add_argument("--profile", choices=["pandorabox", "scoolblindsharing", "default"], default="pandorabox")
    parser.add_argument("--clients", default="WEB_SAFARI,WEB_ACCOUNT")
    parser.add_argument("--bot-root", default="/home/ttbot")
    parser.add_argument("--seconds", type=int, default=10, help="0 skips audio probe; maximum 30")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--deno", default="deno")
    parser.add_argument("--js-runtime", default="deno")
    parser.add_argument("--_worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", args.video) or not 0 <= args.seconds <= 30:
        parser.error("Use an 11-character video ID and seconds between 0 and 30")
    if not all(re.fullmatch(r"[A-Z_]+", c) for c in args.clients.split(",")) or len(args.clients.split(",")) > 3:
        parser.error("Pass at most three uppercase client names")
    if args._worker:
        # Capture incidental library prints too; only our allowlisted report is emitted.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try:
                report = ytdlp_run(args) if args.engine == "yt-dlp" else ytjs_run(args)
            except Exception as exc:
                report = {"resolve_ok": False, "error": failure(exc)}
        print(json.dumps(report))
        return 0
    report = {"schema": 1, "engine": args.engine, "video": args.video, "python": platform.python_version(),
              "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "requested_pcm_seconds": args.seconds,
              "proxy_environment_present": any(os.environ.get(k) for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"))}
    report["executables"] = {
        "deno": executable_version(args.deno, "--version", r"\bdeno ([0-9.]+)"),
        "ffmpeg": executable_version(args.ffmpeg, "-version", r"ffmpeg version ([A-Za-z0-9._+-]+)"),
    }
    try:
        report["cookies"] = cookie_report(args.cookiefile)
        with tempfile.TemporaryDirectory(prefix="youtube-compare-") as directory:
            snapshot = Path(directory) / "cookies.txt"
            shutil.copyfile(args.cookiefile, snapshot)
            os.chmod(snapshot, 0o600)
            child_args = sys.argv[1:]
            # Append snapshot last so it replaces either --cookiefile form.
            command = [sys.executable, str(Path(__file__).resolve()), *child_args, "--cookiefile", str(snapshot), "--_worker"]
            (output, _), code = run_process(command, 330)
            report["result"] = json.loads(output) if code == 0 else {"error": {"categories": ["worker_failed"]}}
    except Exception as exc:
        report["error"] = failure(exc)
    print(json.dumps(report, indent=2))
    return 1 if "error" in report else 0


if __name__ == "__main__":
    sys.exit(main())
