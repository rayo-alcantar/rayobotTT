from __future__ import annotations

from collections import deque
import json
import logging
import re
from threading import Lock
from typing import Any, Deque, Dict, List, Optional, Set, TYPE_CHECKING

from bot.modules.gemini import (
    DEFAULT_GEMINI_MODEL,
    GEMINI_API_BASE,
    GeminiError,
    build_thinking_config,
)

if TYPE_CHECKING:
    from bot.commands import CommandProcessor
    from bot.player.track import Track


_JSON_ARRAY_RE = re.compile(r"\[[\s\S]*\]")
_CLEAN_TITLE_RE = re.compile(
    r"\s*[\(\[](?:official\s*(?:music\s*)?video|official\s*audio|lyric(?:s)?\s*video|lyrics|audio|hd|hq|4k|mv|visualizer|video\s*oficial|audio\s*oficial|letra)[\)\]]\s*",
    re.IGNORECASE,
)


def _normalize_key(text: str) -> str:
    cleaned = _CLEAN_TITLE_RE.sub(" ", str(text or ""))
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned.lower()).strip()
    return cleaned


def _clean_query_title(title: str) -> str:
    cleaned = _CLEAN_TITLE_RE.sub(" ", str(title or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -|")
    return cleaned


def _extract_json_array(text: str) -> List[Dict[str, Any]]:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)
    candidates = [raw]
    match = _JSON_ARRAY_RE.search(raw)
    if match:
        candidates.append(match.group(0))
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, list):
                return [item for item in parsed if isinstance(item, dict)]
        except ValueError:
            continue
    return []


class MusicRecommender:
    """Lightweight music recommender and autoplay engine.

    Uses the bot's existing Gemini client for context-aware recommendations
    (mood, memory, energy/rhythm, user taste, and listening history) with a
    zero-cost YouTube search fallback when AI is unavailable or mode='related'.
    """

    def __init__(self, command_processor: CommandProcessor) -> None:
        self.cp = command_processor
        self._lock = Lock()
        self._autoplayed_keys: Deque[str] = deque(maxlen=40)

    def _seen_keys(
        self,
        current_track: Optional[Track] = None,
        recents_limit: int = 12,
    ) -> Set[str]:
        seen: Set[str] = set()
        with self._lock:
            seen.update(self._autoplayed_keys)
        if current_track is not None:
            for attr in ("name", "_name", "_source_url", "_url"):
                val = getattr(current_track, attr, "")
                if val:
                    seen.add(_normalize_key(val))
        recents = list(getattr(self.cp.cache, "recents", []) or [])[-recents_limit:]
        for item in recents:
            name = getattr(item, "_name", "") or getattr(item, "name", "")
            url = getattr(item, "_source_url", "") or getattr(item, "_url", "")
            if name:
                seen.add(_normalize_key(name))
            if url:
                seen.add(_normalize_key(url))
        return {k for k in seen if k}

    def _record_autoplayed(self, track: Track) -> None:
        name = getattr(track, "name", "") or getattr(track, "_name", "")
        url = getattr(track, "_source_url", "") or getattr(track, "_url", "")
        with self._lock:
            if name:
                self._autoplayed_keys.append(_normalize_key(name))
            if url:
                self._autoplayed_keys.append(_normalize_key(url))

    def _gather_context(
        self,
        username: str = "",
        seed_track: Optional[Track] = None,
    ) -> Dict[str, Any]:
        music_taste = ""
        mem_store = getattr(self.cp, "memory_store", None)
        if mem_store is not None and username:
            try:
                profile = mem_store.get_user_profile(username)
                if profile.get("exists"):
                    meta = profile.get("metadata") or {}
                    music_taste = str(meta.get("music_taste") or "").strip()
            except Exception as exc:
                logging.debug("Failed reading user profile for recommendations: %s", exc)

        recents_raw = list(getattr(self.cp.cache, "recents", []) or [])[::-1][:10]
        recents = [
            str(getattr(t, "_name", "") or getattr(t, "name", "")).strip()
            for t in recents_raw
            if str(getattr(t, "_name", "") or getattr(t, "name", "")).strip()
        ]

        favs_raw = (getattr(self.cp.cache, "favorites", {}) or {}).get(username, []) if username else []
        favorites = [
            str(getattr(t, "_name", "") or getattr(t, "name", "")).strip()
            for t in favs_raw[:8]
            if str(getattr(t, "_name", "") or getattr(t, "name", "")).strip()
        ]

        current_title = ""
        if seed_track is not None:
            current_title = str(
                getattr(seed_track, "name", "") or getattr(seed_track, "_name", "")
            ).strip()

        return {
            "music_taste": music_taste,
            "recents": recents,
            "favorites": favorites,
            "current_title": _clean_query_title(current_title),
        }

    def _ask_gemini_recommendations(
        self,
        mood: str,
        context: Dict[str, Any],
        limit: int,
        language: str,
    ) -> List[Dict[str, str]]:
        gemini = getattr(self.cp, "gemini_client", None)
        if gemini is None:
            return []
        env = gemini._load_env()
        api_key = str(env.get("GEMINI_API_KEY") or "").strip()
        if not api_key:
            return []
        model = str(env.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL

        lang_label = "Spanish" if (language or "").lower().startswith("es") else "English"
        prompt_parts = [
            f"Suggest exactly {limit} songs (different from the recent tracks listed below).",
            "Think about how music connects to mood, memory, nostalgia, energy, and rhythm.",
            f"Write the 'reason' field briefly in {lang_label} (max 14 words).",
            "Return ONLY a valid JSON array of objects with keys: 'title', 'query', 'reason'.",
            "No markdown fences, no commentary.",
        ]
        if mood:
            prompt_parts.append(f"Requested mood/context: {mood}")
        if context.get("current_title"):
            prompt_parts.append(f"Currently playing seed track: {context['current_title']}")
        if context.get("music_taste"):
            prompt_parts.append(f"User music taste: {context['music_taste']}")
        if context.get("favorites"):
            prompt_parts.append("User favorites: " + "; ".join(context["favorites"][:6]))
        if context.get("recents"):
            prompt_parts.append("Do NOT repeat these recent tracks: " + "; ".join(context["recents"][:8]))

        gen_config: Dict[str, Any] = {
            "temperature": 0.9,
            "maxOutputTokens": 512,
        }
        thinking_cfg = build_thinking_config("low")
        if thinking_cfg:
            gen_config["thinkingConfig"] = thinking_cfg

        payload: Dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": "\n".join(prompt_parts)}],
                }
            ],
            "generationConfig": gen_config,
        }
        url = f"{GEMINI_API_BASE}/{model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }
        try:
            data = gemini._post_generate(url, headers, payload)
        except GeminiError as exc:
            if "thinking" in str(exc).lower() and "thinkingConfig" in gen_config:
                retry_payload = {
                    "contents": payload["contents"],
                    "generationConfig": {
                        k: v for k, v in gen_config.items() if k != "thinkingConfig"
                    },
                }
                try:
                    data = gemini._post_generate(url, headers, retry_payload)
                except Exception as retry_exc:
                    logging.debug("Gemini recommendation retry failed: %s", retry_exc)
                    return []
            else:
                logging.debug("Gemini recommendation fallback triggered: %s", exc)
                return []
        except Exception as exc:
            logging.debug("Gemini recommendation error: %s", exc)
            return []

        candidates = data.get("candidates") or []
        if not candidates:
            return []
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        text = "".join(str(p.get("text") or "") for p in parts if not p.get("thought"))
        items = _extract_json_array(text)
        results: List[Dict[str, str]] = []
        for item in items:
            title = str(item.get("title") or item.get("query") or "").strip()
            query = str(item.get("query") or item.get("title") or "").strip()
            reason = str(item.get("reason") or "").strip()
            if title and query:
                results.append({"title": title, "query": query, "reason": reason})
            if len(results) >= limit:
                break
        return results

    def _build_fallback_queries(
        self,
        mood: str,
        context: Dict[str, Any],
    ) -> List[str]:
        queries: List[str] = []
        if mood:
            queries.append(f"{mood} music")
        if context.get("current_title"):
            seed = context["current_title"]
            if " - " in seed:
                artist = seed.split(" - ", 1)[0].strip()
                if artist:
                    queries.append(f"{artist} similar artists mix")
            queries.append(f"songs like {seed}")
        if context.get("music_taste"):
            queries.append(f"{context['music_taste']} mix")
        if context.get("favorites"):
            queries.append(f"songs like {_clean_query_title(context['favorites'][0])}")
        if context.get("recents"):
            queries.append(f"songs like {_clean_query_title(context['recents'][0])}")
        if not queries:
            queries.append("best chill music mix")
        return queries

    def _search_unseen(
        self,
        query: str,
        seen: Set[str],
        limit: int = 1,
    ) -> List[Track]:
        service = self.cp.service_manager.service
        try:
            tracks = service.search(query)
        except Exception as exc:
            logging.debug("Recommendation search failed for '%s': %s", query, exc)
            return []
        picked: List[Track] = []
        for track in tracks:
            name_key = _normalize_key(getattr(track, "name", "") or getattr(track, "_name", ""))
            url_key = _normalize_key(getattr(track, "_source_url", "") or getattr(track, "_url", ""))
            if (name_key and name_key in seen) or (url_key and url_key in seen):
                continue
            picked.append(track)
            if name_key:
                seen.add(name_key)
            if url_key:
                seen.add(url_key)
            if len(picked) >= limit:
                break
        return picked

    def recommend(
        self,
        mood: str = "",
        username: str = "",
        limit: int = 3,
        seed_track: Optional[Track] = None,
        resolve_urls: bool = True,
    ) -> Dict[str, Any]:
        """Return context-aware music recommendations with short reasons."""
        clamped_limit = max(1, min(5, int(limit or 3)))
        clean_mood = str(mood or "").strip()
        language = str(self.cp.config.general.language or "en")
        context = self._gather_context(username=username, seed_track=seed_track)
        seen = self._seen_keys(current_track=seed_track)

        ai_recs = self._ask_gemini_recommendations(
            mood=clean_mood,
            context=context,
            limit=clamped_limit,
            language=language,
        )

        source = "gemini" if ai_recs else "search_fallback"
        recommendations: List[Dict[str, Any]] = []
        tracks: List[Track] = []

        if ai_recs:
            for rec in ai_recs:
                entry: Dict[str, Any] = {
                    "title": rec["title"],
                    "query": rec["query"],
                    "reason": rec["reason"],
                    "url": "",
                }
                if resolve_urls:
                    found = self._search_unseen(rec["query"], seen, limit=1)
                    if found:
                        track = found[0]
                        entry["title"] = getattr(track, "name", "") or rec["title"]
                        entry["url"] = getattr(track, "_source_url", "") or getattr(track, "_url", "")
                        tracks.append(track)
                recommendations.append(entry)
        else:
            fallback_reason = (
                "Relacionada con tu música reciente y el ambiente actual."
                if language.lower().startswith("es")
                else "Related to your recent music and current vibe."
            )
            for query in self._build_fallback_queries(clean_mood, context):
                needed = clamped_limit - len(recommendations)
                if needed <= 0:
                    break
                found = self._search_unseen(query, seen, limit=needed)
                for track in found:
                    tracks.append(track)
                    recommendations.append(
                        {
                            "title": getattr(track, "name", "") or query,
                            "query": query,
                            "reason": fallback_reason,
                            "url": getattr(track, "_source_url", "") or getattr(track, "_url", ""),
                        }
                    )

        return {
            "source": source,
            "mood": clean_mood,
            "seed": context.get("current_title") or "",
            "recommendations": recommendations,
            "tracks": tracks,
        }

    def get_autoplay_tracks(self, current_track: Track) -> List[Track]:
        """Return the next track(s) for autoplay, or [] if disabled/unavailable."""
        settings = self.cp.ai_toolbox._load_settings()
        if not settings.get("autoplay_enabled", False):
            return []

        mode = str(settings.get("autoplay_mode") or "smart").strip().lower()
        seen = self._seen_keys(current_track=current_track)
        context = self._gather_context(seed_track=current_track)

        picked: List[Track] = []
        if mode == "smart":
            ai_recs = self._ask_gemini_recommendations(
                mood="",
                context=context,
                limit=2,
                language=str(self.cp.config.general.language or "en"),
            )
            for rec in ai_recs:
                found = self._search_unseen(rec["query"], seen, limit=1)
                if found:
                    picked.extend(found)
                    break

        if not picked:
            for query in self._build_fallback_queries("", context):
                found = self._search_unseen(query, seen, limit=1)
                if found:
                    picked.extend(found)
                    break

        if picked:
            self._record_autoplayed(current_track)
            self._record_autoplayed(picked[0])
            logging.info(
                "Autoplay (%s) queued next track: %s",
                mode,
                getattr(picked[0], "name", ""),
            )
        return picked
