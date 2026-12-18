"""Slighty V0.1.7 — Local self-command, timer, and playback parsers."""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta

_CTRL_RE = re.compile(r"<ctrl\d+>", re.IGNORECASE)
REPEAT_MIN_CHARS = 12

_DURATION_UNITS = {
    "second": 1, "sec": 1, "s": 1,
    "minute": 60, "min": 60, "m": 60,
    "hour": 3600, "hr": 3600, "h": 3600,
}

_WORD_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "half": 0.5,
}
_TIME_WORDS = "|".join(sorted(_WORD_NUMBERS, key=len, reverse=True))

_PLAY_VERB = (
    r"play|put on|listen to|hear|watch|start|cue|queue up|"
    r"çal|oynat|izle|dinle|müzik aç|şarkı aç|"
    r"riproduci|reproduce|escuchar|ouvir|assistir|spielen|lire"
)
_PLAY_NOUN = (
    r"song|music|track|album|artist|band|video|clip|concert|"
    r"playlist|şarkı|müzik|parça|video|klip|albüm|sanatçı|"
    r"música|canción|vidéo|musique|lied|musica"
)


def clean_transcript(text: str) -> str:
    txt = _CTRL_RE.sub("", text or "")
    return re.sub(r"[\x00-\x08\x0b-\x1f]", "", txt).strip()


def is_repeat_chunk(txt: str, buf: list[str]) -> bool:
    if len(txt) < REPEAT_MIN_CHARS:
        return bool(buf) and txt == buf[-1]
    return txt in " ".join(buf)


def parse_assistant_command(text: str) -> dict | None:
    t = " ".join(str(text or "").split()).lower().strip(" .!?")
    if not t:
        return None
    if re.search(r"\blisten to (this|the|my|that) (video|audio|song|music|sound|clip)\b", t) \
            or re.search(r"\bhear (this|the|that) (video|audio|song|music)\b", t):
        return {"kind": "listen_media"}

    m = re.search(r"\b(mute|unmute)\b", t)
    if not m:
        return None
    if re.match(r"^(how|why|when|where|who)\b", t) or re.match(r"^(what|is|does|should)\b.*\b(mute|unmute)\b", t):
        return None
    verb = m.group(1)
    if re.search(r"\b(mic|microphone)\b", t):
        target = "mic"
    elif re.search(r"\b(your ?self|your (voice|speech|speakers|sound|mouth))\b", t):
        target = "speech"
    else:
        target = "speech" if verb == "mute" else "both"

    dur = None
    dm = re.search(r"\bfor\s+(\d+(?:[.,]\d+)?)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)\b", t)
    if dm:
        try:
            val = float(dm.group(1).replace(",", "."))
            unit = dm.group(2).rstrip("s")
            dur = max(1.0, val * _DURATION_UNITS.get(unit, 60))
        except ValueError:
            dur = None
    return {"kind": "mute", "verb": verb, "target": target, "seconds": dur}


def is_play_request(text: str) -> bool:
    t = " ".join(str(text or "").split()).lower()
    if not t:
        return False
    if re.search(r"\b(search|find|look up|look for|ara|buscar|chercher|suchen)\b", t) \
            and not re.search(r"\b(play|put on|listen to|watch|çal|oynat|izle|dinle)\b", t):
        return False
    if re.match(rf"^(please\s+)?({_PLAY_VERB})\b", t):
        if re.search(r"\b(game|games|chess|cards|football|cricket|sport|puzzle|minecraft)\b", t):
            return False
        return True
    return bool(re.search(rf"\b({_PLAY_VERB})\b", t) and re.search(rf"\b({_PLAY_NOUN})\b", t))


def _next_clock_time(hour: int, minute: int, ampm: str | None, force_tomorrow: bool) -> datetime:
    now = datetime.now()
    if ampm:
        hh = hour % 12 + (12 if ampm == "pm" else 0)
        cand = now.replace(hour=hh, minute=minute, second=0, microsecond=0)
        if force_tomorrow or cand <= now:
            cand += timedelta(days=1)
        return cand
    if hour >= 13:
        cand = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if force_tomorrow or cand <= now:
            cand += timedelta(days=1)
        return cand
    for hh, day_off in ((hour, 0), (hour % 12 + 12, 0), (hour, 1)):
        cand = (now + timedelta(days=day_off)).replace(hour=hh, minute=minute, second=0, microsecond=0)
        if cand > now:
            return cand
    return now + timedelta(days=1)


def parse_timer_command(text: str) -> dict | None:
    t = " ".join(str(text or "").split()).lower().strip(" .!?")
    if not t:
        return None
    if re.search(r"\b(what|list|show)\b.*\b(timers?|reminders?|alarms?)\b", t) \
            and not re.search(r"\b(set|start|cancel|remove|stop|delete|clear)\b", t):
        return {"kind": "timer_list"}
    if re.search(r"\b(cancel|remove|delete|clear|stop)\b", t) \
            and re.search(r"\b(timers?|reminders?|alarms?|wake ?up)\b", t):
        keyword = ""
        km = re.search(
            r"\b(?:cancel|remove|delete|clear|stop)\s+(?:the|my|all|this)?\s*"
            r"([a-z][a-z ]*?)\s*(?:timers?|reminders?|alarms?|wake ?up)",
            t,
        )
        if km:
            keyword = re.sub(r"^(the|my|all|this|for|to)\s+", "", km.group(1).strip())
        return {"kind": "timer_cancel", "all": bool(re.search(r"\ball\b", t)), "keyword": keyword}
    if re.match(r"^(how|why|when|where|who)\b", t):
        return None

    is_remind = re.search(r"\bremind(?:ing)?(?: me)?\b|\bremember to\b", t)
    is_wake = re.search(r"\bwake me(?: up)?\b|\balarm\b", t)
    is_timer = re.search(r"\b(set|start|create)\s+(?:a|an|the)?\s*timer\b|\btimer\s+for\b", t)
    if not (is_remind or is_wake or is_timer):
        return None

    force_tomorrow = bool(re.search(r"\btomorrow\b", t))
    when = None
    duration = None
    dm = re.search(
        rf"\b(\d+(?:[.,]\d+)?|{_TIME_WORDS})(?:\s+({_TIME_WORDS}))?\s*"
        r"(seconds?|secs?|s\b|minutes?|mins?|m\b|hours?|hrs?|h\b)",
        t,
    )
    tm = None
    if dm:
        try:
            nums = [dm.group(1)] + ([dm.group(2)] if dm.group(2) else [])
            val = 0.5 if "half" in nums else sum(
                float(n.replace(",", ".")) if n[0].isdigit() else _WORD_NUMBERS.get(n, 0) for n in nums
            )
            if val <= 0:
                val = 1.0
            unit = dm.group(3)
            key = unit if unit in ("s", "m", "h") else unit.rstrip("s")
            duration = max(5.0, min(val * _DURATION_UNITS.get(key, 60), 30 * 86400.0))
            when = time.time() + duration
        except (ValueError, KeyError):
            when = None
    if when is None:
        tm = re.search(r"\b(?:at|by|for)\s+(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m?\.?)?(?=\s|$|\b)", t)
        if tm:
            ampm = tm.group(3).lower().replace(".", "").strip() if tm.group(3) else None
            when = _next_clock_time(int(tm.group(1)), int(tm.group(2) or 0), ampm, force_tomorrow).timestamp()
    if when is None:
        return None

    rm = re.search(r"\bremind me (?:to|about|that)\s+(.+)$", t)
    label = rm.group(1) if rm else t
    if dm:
        label = label.replace(dm.group(0), " ")
    if tm:
        label = label.replace(tm.group(0), " ")
    label = re.sub(
        r"\b(remind(?:ing)?(?: me)?|remember to|wake me(?: up)?|set|start|create|an?\s+alarm|alarm|a\s+timer|timer|please|can you|could you)\b",
        " ",
        label,
    )
    label = re.sub(r"\btomorrow\b|\b(at|by|in|after|for)\b", " ", label)
    label = re.sub(r"^(?:to|about|that|me|i\s+have|i\s+need\s+to)\s+", "", " ".join(label.split())).strip(" ,.")[:200]
    return {"kind": "timer_set", "due": when, "label": label, "wake": bool(is_wake), "duration": duration}
