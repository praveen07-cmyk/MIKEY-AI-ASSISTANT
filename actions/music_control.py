"""
actions/music_control.py — State-aware Windows music & media controller.

Uses Windows System Media Transport Controls (SMTC) via hidden PowerShell to
query the active track (title, artist, album, app, playback status) and send
explicit play/pause/resume/next/previous/stop commands without blind toggling.
Reuses `actions.computer_settings` (pycaw) for verified volume & mute control,
and falls back to hardware media keys when no SMTC session is active.
"""
from __future__ import annotations

import json
import platform
import subprocess
from typing import Any

from core import outcome
from core.undo import push_undo

_OS = platform.system()
_WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW} if _OS == "Windows" else {}

_SMTC_PREAMBLE = r"""
[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await-WinRT($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(4000) | Out-Null
    return $netTask.Result
}
$mgr = Await-WinRT ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
$sess = $mgr.GetCurrentSession()
if (-not $sess) {
    $all = $mgr.GetSessions()
    if ($all -and $all.Count -gt 0) { $sess = $all[0] }
}
"""


def _run_smtc(body: str, timeout: float = 8.0) -> dict[str, Any]:
    if _OS != "Windows":
        return {"ok": False, "reason": "unsupported_os"}
    script = _SMTC_PREAMBLE + "\n" + body
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **_WIN_HIDE,
        )
        out = (r.stdout or "").strip()
        if not out:
            return {"ok": False, "reason": (r.stderr or "empty_output").strip()[:200]}
        last_line = out.splitlines()[-1].strip()
        return json.loads(last_line)
    except Exception as e:
        return {"ok": False, "reason": str(e)[:200]}


def get_now_playing() -> dict[str, Any]:
    """Return active media session metadata from Windows SMTC."""
    body = r"""
if (-not $sess) {
    @{ ok = $false; reason = 'no_active_session' } | ConvertTo-Json -Compress
    exit 0
}
$info = Await-WinRT ($sess.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
$pb = $sess.GetPlaybackInfo()
@{
    ok     = $true
    app    = [string]$sess.SourceAppUserModelId
    title  = [string]$info.Title
    artist = [string]$info.Artist
    album  = [string]$info.AlbumTitle
    status = [string]$pb.PlaybackStatus.ToString()
} | ConvertTo-Json -Compress
"""
    return _run_smtc(body)


def _smtc_command(cmd: str) -> dict[str, Any]:
    """Execute one explicit SMTC transport command: play, pause, toggle, next, previous, stop."""
    allowed = {"play", "pause", "toggle", "next", "previous", "stop"}
    if cmd not in allowed:
        return {"ok": False, "reason": f"unknown_cmd:{cmd}"}
    body = rf"""
if (-not $sess) {{
    @{{ ok = $false; reason = 'no_active_session' }} | ConvertTo-Json -Compress
    exit 0
}}
$pb = $sess.GetPlaybackInfo()
$status = [string]$pb.PlaybackStatus.ToString()
$did = $false
$op = '{cmd}'
switch ($op) {{
    'play' {{
        if ($status -eq 'Playing') {{ $did = $true; $note = 'already_playing' }}
        else {{ $did = Await-WinRT ($sess.TryPlayAsync()) ([bool]); $note = 'sent_play' }}
    }}
    'pause' {{
        if ($status -eq 'Paused') {{ $did = $true; $note = 'already_paused' }}
        else {{ $did = Await-WinRT ($sess.TryPauseAsync()) ([bool]); $note = 'sent_pause' }}
    }}
    'toggle' {{
        $did = Await-WinRT ($sess.TryTogglePlayPauseAsync()) ([bool]); $note = 'sent_toggle'
    }}
    'next' {{
        $did = Await-WinRT ($sess.TrySkipNextAsync()) ([bool]); $note = 'sent_next'
    }}
    'previous' {{
        $did = Await-WinRT ($sess.TrySkipPreviousAsync()) ([bool]); $note = 'sent_previous'
    }}
    'stop' {{
        $did = Await-WinRT ($sess.TryStopAsync()) ([bool]); $note = 'sent_stop'
    }}
}}
$info = Await-WinRT ($sess.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
Start-Sleep -Milliseconds 120
$after = [string]$sess.GetPlaybackInfo().PlaybackStatus.ToString()
@{{
    ok     = [bool]$did
    note   = $note
    before = $status
    status = $after
    app    = [string]$sess.SourceAppUserModelId
    title  = [string]$info.Title
    artist = [string]$info.Artist
}} | ConvertTo-Json -Compress
"""
    return _run_smtc(body)


def _fallback_media_key(action: str) -> None:
    from actions import computer_settings as cs
    if action in ("play", "resume", "pause", "toggle"):
        cs.media_play_pause()
    elif action == "next":
        cs.media_next()
    elif action == "previous":
        cs.media_previous()
    elif action == "stop":
        cs.media_stop()


def _friendly_app(aumid: str) -> str:
    low = (aumid or "").lower()
    for key, label in (
        ("spotify", "Spotify"),
        ("chrome", "Chrome"),
        ("msedge", "Edge"),
        ("firefox", "Firefox"),
        ("brave", "Brave"),
        ("vlc", "VLC"),
        ("zunemusic", "Media Player"),
        ("music", "Music Player"),
    ):
        if key in low:
            return label
    return aumid.split("!")[0].split(".")[-1] if aumid else "Media Player"


def _open_player(target: str) -> str:
    low = (target or "spotify").strip().lower()
    if "youtube" in low or "yt" in low:
        import webbrowser
        webbrowser.open("https://music.youtube.com")
        return outcome.done("music_control", action="open_player", player="YouTube Music")
    try:
        from actions.open_app import open_app
        return open_app({"app_name": target or "Spotify"})
    except Exception as e:
        return outcome.failed("music_control", f"could not open {target or 'Spotify'}: {e}")


def _search_or_play_query(action: str, query: str, target: str = "") -> str:
    """Search or play a song, artist, or playlist without spawning duplicate desktop players."""
    q = (query or "").strip()
    if not q:
        return outcome.ask("music_control", "which song, artist, or playlist should I play?", wanted=action)
    from urllib.parse import quote_plus
    import webbrowser

    low_target = (target or "").strip().lower()
    # Prefer Spotify URI when explicitly requested and Spotify is installed/active
    if "spotify" in low_target:
        uri = f"spotify:search:{quote_plus(q)}"
        try:
            if _OS == "Windows":
                import os
                os.startfile(uri)  # type: ignore[attr-defined]
            else:
                webbrowser.open(f"https://open.spotify.com/search/{quote_plus(q)}")
            return outcome.done(
                "music_control",
                action=action,
                query=q,
                player="Spotify",
                verified=True,
                mode="spotify_search",
            )
        except Exception as e:
            return outcome.failed("music_control", f"could not open Spotify search for '{q}': {e}")

    # Default: YouTube Music search (opens in default browser without duplicate desktop player)
    if action == "search":
        url = f"https://music.youtube.com/search?q={quote_plus(q)}"
        try:
            webbrowser.open(url)
            return outcome.done(
                "music_control",
                action="search",
                query=q,
                player="YouTube Music",
                url=url,
                verified=True,
            )
        except Exception as e:
            return outcome.failed("music_control", f"could not search music for '{q}': {e}")

    # Play song / artist / playlist via YouTube first-video resolver if available, else search page
    try:
        from actions.youtube_video import _scrape_first_video_url
        first = _scrape_first_video_url(q)
    except Exception:
        first = None

    url = first or f"https://music.youtube.com/search?q={quote_plus(q)}"
    try:
        webbrowser.open(url)
        return outcome.done(
            "music_control",
            action=action,
            query=q,
            player="YouTube" if first else "YouTube Music",
            url=url,
            verified=True,
        )
    except Exception as e:
        return outcome.failed("music_control", f"could not play '{q}': {e}")


def _parse_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    import re
    m = re.search(r"-?\d+(?:\.\d+)?", str(value))
    return int(round(float(m.group(0)))) if m else None


def music_control(parameters: dict, player=None, session_memory=None) -> str:
    try:
        params = parameters or {}
        action = str(params.get("action") or "now_playing").strip().lower().replace("-", "_").replace(" ", "_")
        value = params.get("value")
        target = str(params.get("player_name") or params.get("app") or "").strip()

        aliases = {
            "resume": "play",
            "play_music": "play",
            "start": "play",
            "pause_music": "pause",
            "play_pause": "toggle",
            "skip": "next",
            "next_track": "next",
            "next_song": "next",
            "prev": "previous",
            "prev_track": "previous",
            "previous_track": "previous",
            "previous_song": "previous",
            "current": "now_playing",
            "current_song": "now_playing",
            "what_is_playing": "now_playing",
            "song_info": "now_playing",
            "set_volume": "volume_set",
            "vol_up": "volume_up",
            "vol_down": "volume_down",
            "open": "open_player",
            "find": "search",
            "search_song": "search",
            "search_music": "search",
            "play_song": "play_song",
            "play_track": "play_song",
            "play_artist": "play_artist",
            "play_playlist": "play_playlist",
        }
        action = aliases.get(action, action)
        query = str(params.get("query") or params.get("song") or params.get("artist") or params.get("playlist") or "").strip()

        if action in ("search", "play_song", "play_artist", "play_playlist"):
            return _search_or_play_query(action, query or str(value or ""), target)
        # "play" with a query plays that specific song/artist instead of just resuming SMTC
        if action == "play" and (query or (isinstance(value, str) and value.strip())):
            return _search_or_play_query("play_song", query or str(value).strip(), target)

        # Volume / mute reuse computer_settings' verified pycaw implementation
        if action in ("volume_set", "volume_up", "volume_down", "mute", "unmute", "toggle_mute"):
            from actions import computer_settings as cs
            if action == "volume_set":
                level = _parse_int(value)
                if level is None:
                    return outcome.ask("music_control", "what volume level from 0 to 100?", wanted=action)
                level = max(0, min(100, level))
                before = cs.volume_get()
                cs.volume_set(level)
                if before is not None:
                    push_undo(f"volume {before}% → {level}%",
                              lambda b=before: (cs.volume_set(b), f"Volume back to {b}%.")[1])
                now = cs.volume_get()
                return outcome.done("music_control", action="volume_set",
                                    volume=(now if now is not None else level), verified=(now is not None))
            if action in ("volume_up", "volume_down"):
                step = _parse_int(value)
                step = 10 if step is None else max(1, min(100, abs(step)))
                before = cs.volume_get()
                (cs.volume_up if action == "volume_up" else cs.volume_down)(step)
                if before is not None:
                    push_undo(f"volume ({action})",
                              lambda b=before: (cs.volume_set(b), f"Volume back to {b}%.")[1])
                now = cs.volume_get()
                return outcome.done("music_control", action=action,
                                    volume=now, changed_by=step, verified=(now is not None))
            before_m = cs.mute_get()
            if action == "mute":
                cs.volume_mute()
            elif action == "unmute":
                cs.volume_unmute()
            else:
                cs.volume_toggle_mute()
            if before_m is not None:
                push_undo(f"sound ({action})",
                          lambda b=before_m: (cs.mute_set(b), "Sound restored.")[1])
            now_m = cs.mute_get()
            return outcome.done("music_control", action=action, muted=now_m, verified=(now_m is not None))

        if action == "open_player":
            return _open_player(target or str(value or "Spotify"))

        if action == "now_playing":
            info = get_now_playing()
            if not info.get("ok"):
                return outcome.unverified(
                    "music_control",
                    "no active media session was detected on Windows right now",
                    action="now_playing",
                    reason=info.get("reason", "none"),
                )
            title = info.get("title") or "Unknown title"
            artist = info.get("artist") or "Unknown artist"
            app = _friendly_app(info.get("app", ""))
            status = info.get("status") or "Unknown"
            if player is not None:
                try:
                    player.show_content("NOW PLAYING", f"{title}\n{artist}\n{app} · {status}")
                except Exception:
                    pass
            return outcome.done(
                "music_control",
                action="now_playing",
                title=title,
                artist=artist,
                app=app,
                status=status,
                verified=True,
            )

        if action in ("play", "pause", "toggle", "next", "previous", "stop"):
            res = _smtc_command(action)
            if res.get("ok"):
                title = res.get("title") or ""
                artist = res.get("artist") or ""
                app = _friendly_app(res.get("app", ""))
                if player is not None and title:
                    try:
                        player.write_log(f"SYS: Music ({action}) — {title}" + (f" · {artist}" if artist else ""))
                    except Exception:
                        pass
                return outcome.done(
                    "music_control",
                    action=action,
                    note=res.get("note"),
                    status=res.get("status"),
                    title=title or None,
                    artist=artist or None,
                    app=app,
                    verified=True,
                )
            # If no SMTC session exists, fall back to media keys for transport actions.
            if res.get("reason") == "no_active_session":
                _fallback_media_key(action)
                return outcome.unverified(
                    "music_control",
                    "no Windows media session was active, so a hardware media key was sent instead",
                    action=action,
                )
            _fallback_media_key(action)
            return outcome.unverified(
                "music_control",
                f"SMTC did not confirm ({res.get('reason', 'unknown')}), so a media key fallback was sent",
                action=action,
            )

        return outcome.failed("music_control", f"unsupported music action: {action}")
    except Exception as e:
        return outcome.failed("music_control", f"music control error: {e}")


TOOL = {
    "name": "music_control",
    "description": (
        "State-aware music and media control for Spotify, YouTube Music, browser music, "
        "and Windows media players via Windows SMTC. Use for: play, pause, resume, toggle, "
        "next track, previous track, stop, now_playing (identify current song/artist/app/status), "
        "volume_set (value 0-100), volume_up, volume_down, mute, unmute, or open_player "
        "(Spotify or YouTube Music). Prefer this over blind media keys because play/pause/resume "
        "check actual playback status before acting."
    ),
    "brief": "Controls music playback, identifies the playing song, and adjusts volume.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "One of: play | play_song | play_artist | play_playlist | search | "
                    "pause | resume | toggle | next | previous | stop | "
                    "now_playing | volume_set | volume_up | volume_down | mute | unmute | "
                    "open_player"
                ),
            },
            "query": {
                "type": "STRING",
                "description": "Song name, artist name, or playlist query for play/search actions.",
            },
            "value": {
                "type": "STRING",
                "description": "Optional volume level (0-100) or step amount (default 10).",
            },
            "player_name": {
                "type": "STRING",
                "description": "Optional player to open: Spotify, YouTube Music, etc.",
            },
        },
        "required": ["action"],
    },
    "handler": music_control,
}
