"""Slighty V0.1.9 — Always-listening voice & text orchestrator with parallel tool/sub-agent dispatch."""
from __future__ import annotations

import asyncio
import json
import os
import platform as _platform
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import numpy as np
import sounddevice as sd
from google import genai
from google.genai import types

from actions.background_monitor import (
    add_monitor,
    check_all as monitor_check_all,
    list_monitors,
    remove_monitor,
)
from actions.proactive import ProactiveEngine
from actions.screen_processor import _capture_camera, _capture_screen
from actions.system_monitor import SystemMonitor, get_system_status
from actions.web_search import _news as _fetch_news_sync
from core import audio_devices, confirm as confirm_gate, gemini as _gemini, outcome, undo as undo_stack
from core.action_loader import discover_actions, strip_meta
from core.audio_visemes import VIS_HOP, pcm_level, pcm_visemes
from core.echo import EchoGuard
from core.plugin_loader import discover_plugins
from core.self_commands import (
    clean_transcript,
    is_play_request,
    is_repeat_chunk,
    parse_assistant_command,
    parse_timer_command,
)
from core.timers import TimerStore
from core.viseme import VisemeStream
from core.voice_auth import LiveVoiceGate, get_authenticator
from core.wake_word import (
    WakeWordDetector,
    install_and_download as wake_install,
    is_ready as wake_is_ready,
)
from memory.config_manager import (
    get_brief_enabled,
    get_input_device,
    get_media_resolution,
    get_output_device,
    get_proactive_audio_enabled,
    get_push_to_talk_enabled,
    get_thinking_enabled,
    get_turn_tuning,
    get_voice,
    get_voice_lock_enabled,
    get_voice_lock_sensitivity,
    get_wake_word_enabled,
    save_wake_word_enabled,
)
from memory.memory_manager import (
    format_memory_for_prompt,
    load_memory,
    pop_last_session,
    save_session_summary,
    search_memory,
    set_trim_notifier,
    update_memory,
)

WAKE_SLEEP_TIMEOUT = 120.0
LIVE_MODEL = "models/gemini-3.1-flash-live-preview"
CHANNELS = 1
SEND_SAMPLE_RATE = 16000
RECEIVE_SAMPLE_RATE = 24000
CHUNK_SIZE = 1024

_TAIL_MARGIN = 0.25
_STALL_LIMIT = 30.0
_STALL_LIMIT_LOCAL = 600.0
_FIRST_SOUND = CHUNK_SIZE / RECEIVE_SAMPLE_RATE
_CURSOR_SLACK = 0.15


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"
PROMPT_PATH = BASE_DIR / "core" / "prompt.txt"

TOOL_DECLARATIONS = [
    {
        "name": "system_status",
        "description": "Returns real-time CPU, RAM, GPU, temperature, uptime, and process count.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "screen_process",
        "description": "Captures screen or webcam frame for visual inspection.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "angle": {"type": "STRING", "description": "'screen' or 'camera'"},
                "text": {"type": "STRING", "description": "Question about the captured image"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "close_camera",
        "description": "Closes the live webcam preview on screen.",
        "parameters": {"type": "OBJECT", "properties": {}, "required": []},
    },
    {
        "name": "manage_monitor",
        "description": "Add, remove, or list daily background news monitor topics.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "add | remove | list"},
                "topic": {"type": "STRING"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "shutdown_jarvis",
        "description": "Gracefully shuts down Slighty when the user says goodbye or exit.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "save_memory",
        "description": "Silently save a personal fact about the user to long-term memory (English values).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {"type": "STRING"},
                "key": {"type": "STRING"},
                "value": {"type": "STRING"},
            },
            "required": ["category", "key", "value"],
        },
    },
    {
        "name": "recall_memory",
        "description": "Search stored facts about the user. Empty query lists everything.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"query": {"type": "STRING"}},
            "required": [],
        },
    },
    {
        "name": "undo",
        "description": "Reverse the last reversible action Slighty performed (files or settings).",
        "parameters": {
            "type": "OBJECT",
            "properties": {"action": {"type": "STRING", "description": "undo | list"}},
            "required": [],
        },
    },
]


class _ReconnectSignal(Exception):
    def __init__(self, keep_context: bool = True):
        super().__init__()
        self.keep_context = keep_context


def _is_reconnect_signal(exc: BaseException) -> bool:
    if isinstance(exc, _ReconnectSignal):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_reconnect_signal(sub) for sub in exc.exceptions)
    return False


def _keep_context_of(exc: BaseException) -> bool:
    if isinstance(exc, _ReconnectSignal):
        return getattr(exc, "keep_context", True)
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            if _is_reconnect_signal(sub):
                return _keep_context_of(sub)
    return True


def _describe_tools(declarations) -> str:
    lines = []
    for d in declarations or ():
        name = d.get("name") if isinstance(d, dict) else getattr(d, "name", None)
        desc = (d.get("description") if isinstance(d, dict) else getattr(d, "description", "")) or ""
        if name:
            lines.append(f"- {name}: {' '.join(str(desc).split())[:150]}")
    return "\n".join(lines)


def _describe_limits(has_vision: bool, has_mic: bool) -> str:
    out = [
        "- Only use tools listed above; never fabricate unexecuted results.",
        "- Personal memories are local to this machine.",
    ]
    try:
        from core import platform_support
        out.extend(platform_support.describe_for_model(platform_support.detect()))
    except Exception:
        pass
    out.append(
        "- Call screen_process to see the screen or webcam; vision is per-snapshot."
        if has_vision
        else "- Vision is unavailable on this engine."
    )
    if has_mic:
        out.append("- You cannot hear while the microphone is muted.")
    return "\n".join(out)


def _render_prompt(template: str, values: dict) -> str:
    out = template or ""
    for k, v in values.items():
        out = out.replace("{" + k + "}", str(v))
    return out


def _get_api_key() -> str:
    return json.loads(API_CONFIG_PATH.read_text(encoding="utf-8"))["gemini_api_key"]


def _gemini_usable() -> bool:
    try:
        from memory.config_manager import load_api_keys
        cfg = load_api_keys()
        return bool(str(cfg.get("gemini_api_key") or "").strip()) and not cfg.get("local_only")
    except Exception:
        return False


def _load_system_prompt(local: bool = False) -> str:
    path = PROMPT_PATH.with_name("prompt_local.txt") if local else PROMPT_PATH
    if not path.exists():
        path = PROMPT_PATH
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return "You are Slighty, a helpful desktop orchestrator. Use your tools and parallel subagents."


def exit_process(code: int = 0) -> None:
    import atexit
    try:
        atexit._run_exitfuncs()
    except Exception:
        pass
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(code)


class SlightyOrchestrator:
    """Core Always-Listening Orchestrator (Gemini Live or Local Pipeline)."""

    def __init__(self, ui):
        self._platform_notes_shown = False
        self.ui = ui
        self._asst_name = "SLIGHTY"
        self.session = None
        self.audio_in_queue = None
        self.out_queue = None
        self._loop = None
        self._is_speaking = False
        self._speaking_lock = threading.Lock()
        self._phone_active = False

        self._speech_muted = False
        self._speech_unmute_at = None
        self._speech_timer = None
        self._mic_muted = False
        self._mic_unmute_at = None
        self._mic_timer = None

        self._media_level = 0.0
        self._media_active_since = 0.0
        self._media_playing = False
        self._media_gate_said = False
        self._listen_media = False
        self._listen_media_seen = False
        self._listen_deadline = 0.0
        self._media_py = None
        self._media_stream = None
        self._media_stop = threading.Event()

        self._timer_store = TimerStore()
        self._pending_vision = None
        self._vision_cam_active = False
        self._vision_close_pending = False
        self._vision_last_time = 0.0
        self._vision_busy = False
        self._interrupted = False
        self._suppress_answer = False
        self._suppress_until = 0.0

        self._engine_caps = None
        self._engine = None
        self._rx_deadline = None
        self._stall_limit = _STALL_LIMIT
        self._visemes = VisemeStream()
        self._last_out_logged = ""

        self._ptt_enabled = False
        self._ptt_held = False
        self._ptt = None
        self._out_level = 0.0
        self._echo = EchoGuard()
        self._out_latency = 0.20
        self._tail_until = 0.0
        self._play_cursor = 0.0

        self._voice_auth = get_authenticator()
        self._voice_gate: LiveVoiceGate | None = None
        self._voice_reject_note_at = 0.0

        self.ui.on_push_to_talk = self.set_push_to_talk
        self.ui.ptt_hold = self._on_ptt
        self.ui.on_text_command = self._on_text_command
        self.ui.on_remote_clicked = self._make_remote_key
        self.ui.on_interrupt = self.interrupt
        self.ui.on_voice_change = self._on_voice_change
        self.ui.on_audio_device_change = self._on_audio_device_change

        self._reconnect_event: asyncio.Event | None = None
        self._reconnect_keep = True
        self._resume_handle: str | None = None
        self._turn_done_event: asyncio.Event | None = None
        self._dashboard = None
        self._briefing_sent = False
        self._sys_monitor = SystemMonitor()
        self._proactive = ProactiveEngine()
        self._last_user_speech = time.monotonic()
        self._last_user_text = ""
        self._session_log: list[str] = []

        self._enhanced_live = True
        self._tuned_live = True

        _inline_names = {t["name"] for t in TOOL_DECLARATIONS}
        self._action_registry = discover_actions(
            actions_dir=BASE_DIR / "actions",
            reserved_names=_inline_names,
            logger=lambda msg: print(f"[Actions] {msg}"),
        )
        _core_names = _inline_names | self._action_registry.names()
        self._plugin_registry = discover_plugins(
            plugins_dir=BASE_DIR / "plugins",
            core_tool_names=_core_names,
            logger=lambda msg: print(f"[Plugins] {msg}"),
            notify=lambda msg: self.ui.write_log(f"SYS: {msg}"),
        )

        self.ui.get_plugins = self._plugin_registry.list_for_ui
        self.ui.get_plugin_settings = self._plugin_registry.settings_schemas
        self.ui.request_say = self.plugin_say
        self.ui.tool_catalog = self._tool_catalog
        self.ui.run_tool = self._run_tool_for_plugin

        try:
            from core.swarm import desktop as swarm_desktop
            swarm_desktop.attach(self.ui)
        except Exception as exc:
            print(f"[Swarm] unavailable: {exc}")

        self._routines = None
        try:
            from core.routines import desktop as routines_desktop
            self._routines = routines_desktop.attach(
                routines_desktop.CallbackHost(
                    ready=self._routine_ready,
                    idle_seconds=lambda: time.monotonic() - self._last_user_speech,
                    say=self._routine_say,
                    prompt=self.plugin_say,
                    builtin=self._routine_builtin,
                    log=self.ui.write_log,
                )
            )
        except Exception as exc:
            print(f"[Routines] unavailable: {exc}")

        self._wake_enabled = get_wake_word_enabled()
        self._awake = not self._wake_enabled
        self._wake_detector: WakeWordDetector | None = None
        self._wake_sleep_timeout = WAKE_SLEEP_TIMEOUT

        if get_push_to_talk_enabled():
            try:
                self.set_push_to_talk(True)
            except Exception as exc:
                print(f"[Slighty] PTT unavailable: {exc}")

        self.ui.wake_is_ready = wake_is_ready
        self.ui.wake_get_state = self._wake_state
        self.ui.on_wake_toggle = self._ui_wake_toggle
        self.ui.on_wake_manual = self._ui_wake_manual
        self.ui.on_wake_install = self._ui_wake_install

    # ── Wake word ────────────────────────────────────────────────────────────
    def _wake_state(self) -> dict:
        ready = bool(self._wake_detector and self._wake_detector.ready) or wake_is_ready()
        return {"enabled": self._wake_enabled, "awake": self._awake, "ready": ready}

    def _ensure_wake_detector(self) -> bool:
        if self._wake_detector is None:
            self._wake_detector = WakeWordDetector(
                on_detect=lambda: self.wake(reason="wake word"),
                logger=lambda m: print(f"[Wake] {m}"),
                notify=lambda m: self.ui.write_log(f"SYS: {m}"),
            )
        if not self._wake_detector.ready:
            return self._wake_detector.start()
        return True

    def wake(self, reason: str = "wake word") -> None:
        if self._awake:
            return
        self._awake = True
        self._last_user_speech = time.monotonic()
        if not self.ui.muted:
            self.ui.set_state("LISTENING")
        self.ui.write_log(f"SYS: Awake — {reason}.")

    def sleep(self, reason: str = "timeout") -> None:
        if not self._awake:
            return
        self._awake = False
        if self._wake_detector is not None:
            self._wake_detector.reset()
        self.set_speaking(False)
        self.ui.set_state("SLEEPING")
        self.ui.write_log(f"SYS: Sleeping — {reason}. Say 'Hey Jarvis' to wake.")

    async def _run_sleep_watch(self) -> None:
        while True:
            await asyncio.sleep(5)
            if not self._wake_enabled or not self._awake:
                continue
            if not (self._wake_detector and self._wake_detector.ready):
                continue
            with self._speaking_lock:
                speaking = self._is_speaking
            if not speaking and (time.monotonic() - self._last_user_speech) > self._wake_sleep_timeout:
                self.sleep(reason="no speech for 2 minutes")

    def _ui_wake_toggle(self, enable: bool) -> str:
        if enable:
            if not wake_is_ready():
                return "need_download"
            self._wake_enabled = True
            save_wake_word_enabled(True)
            if not self._ensure_wake_detector():
                self.ui.write_log("SYS: Wake word detector failed to start — listening normally.")
                return "enabled"
            self.sleep(reason="wake word enabled")
            return "enabled"
        self._wake_enabled = False
        save_wake_word_enabled(False)
        self.wake(reason="wake word disabled")
        return "disabled"

    def _ui_wake_manual(self) -> None:
        if not self._wake_enabled:
            return
        self.sleep(reason="manual sleep") if self._awake else self.wake(reason="manual wake")

    def _ui_wake_install(self) -> tuple[bool, str]:
        return wake_install(
            logger=lambda m: print(f"[Wake] {m}"),
            notify=lambda m: self.ui.write_log(f"SYS: {m}"),
        )

    # ── Plugin / Swarm helpers ───────────────────────────────────────────────
    def _tool_catalog(self) -> list[dict]:
        try:
            return self._action_registry.get_tool_declarations() + self._plugin_registry.get_tool_declarations()
        except Exception:
            return []

    def _run_tool_for_plugin(self, name: str, parameters: dict) -> str:
        parameters = parameters or {}
        try:
            if self._action_registry.has(name):
                return self._action_registry.run(name, parameters, {"player": self.ui})
            if self._plugin_registry.has(name):
                return self._plugin_registry.run(name, parameters, player=self.ui, session_memory=None)
        except Exception as exc:
            return outcome.failed(name, f"tool error: {exc}")
        return outcome.failed(name, "unknown tool")

    def _keep_task(self, task: asyncio.Task) -> asyncio.Task:
        tasks = self.__dict__.setdefault("_bg_tasks", set())
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return task

    async def _wrap_up(self) -> None:
        try:
            await asyncio.wait_for(self._save_session_summary(), timeout=12)
        except Exception:
            pass

    def _stop_engines(self) -> None:
        if self._voice_gate is not None:
            try:
                self._voice_gate.stop()
            except Exception:
                pass
        try:
            if self._routines is not None:
                self._routines.shutdown()
        except Exception:
            pass
        try:
            from core.swarm import desktop as swarm_desktop
            eng = swarm_desktop.engine()
            if eng is not None:
                eng.shutdown(wait=2.0)
        except Exception:
            pass

    def finish(self, timeout: float = 3.0) -> None:
        loop = getattr(self, "_loop", None)
        if loop is not None and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self._wrap_up(), loop).result(timeout)
            except Exception:
                pass
        self._stop_engines()

    # ── Routines & plugin speech ─────────────────────────────────────────────
    def _routine_ready(self) -> bool:
        if not self.session or not self._loop or not self._awake:
            return False
        with self._speaking_lock:
            return not self._is_speaking

    def _routine_say(self, text: str) -> None:
        self.plugin_say(
            f"[REMINDER]\n{text}\nRemind the user briefly in their language. Call no tools."
        )

    def _routine_builtin(self, name: str, options: dict) -> None:
        if not self._loop or not self.session:
            raise RuntimeError("assistant offline")
        if name == "briefing":
            coro = self._send_startup_briefing(options)
        elif name == "checkin":
            coro = self._routine_checkin(options)
        elif name == "news_watch":
            coro = self._routine_news_watch()
        else:
            raise ValueError(f"unknown routine {name!r}")
        asyncio.run_coroutine_threadsafe(coro, self._loop)

    async def _routine_checkin(self, options: dict) -> None:
        if not self.session:
            return
        self._proactive.mark_triggered()
        try:
            memory = await asyncio.to_thread(load_memory)
            monitors = await asyncio.to_thread(list_monitors)
            recent = self._session_log[-8:] if self._session_log else []
            prompt = self._proactive.build_prompt(
                memory=memory,
                monitors=monitors or None,
                recent_turns=recent or None,
                focuses=[str(f) for f in (options.get("focuses") or []) if str(f).strip()] or None,
            )
            await self.session.send_client_content(
                turns={"role": "user", "parts": [{"text": prompt}]},
                turn_complete=True,
            )
        except Exception as exc:
            print(f"[Proactive] {exc}")

    async def _routine_news_watch(self) -> None:
        try:
            alerts = await asyncio.to_thread(monitor_check_all)
            if not alerts:
                return
            lang_e = load_memory().get("identity", {}).get("language", {})
            lang = (lang_e.get("value", "") if isinstance(lang_e, dict) else str(lang_e)).strip() or "English"
            for alert in alerts:
                if not self.session:
                    return
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": f"{alert}\n\nSummarize in 1 brief sentence in {lang}."}]},
                    turn_complete=True,
                )
                await asyncio.sleep(6)
        except Exception as exc:
            print(f"[Monitor] {exc}")

    def plugin_say(self, instruction: str) -> None:
        loop = getattr(self, "_loop", None)
        if not loop or not self.session:
            return

        async def _say():
            try:
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": instruction}]},
                    turn_complete=True,
                )
            except Exception as exc:
                print(f"[PluginSay] {exc}")

        try:
            asyncio.run_coroutine_threadsafe(_say(), loop)
        except Exception:
            pass

    # ── Stall & Reconnect ────────────────────────────────────────────────────
    def _arm_stall(self) -> None:
        if self._rx_deadline is None or self._engine_caps is not None:
            self._rx_deadline = time.monotonic() + self._stall_limit

    def _clear_stall(self) -> None:
        self._rx_deadline = None

    async def _watch_stall(self) -> None:
        while True:
            await asyncio.sleep(2)
            dl = self._rx_deadline
            if dl is None or time.monotonic() < dl:
                continue
            self._clear_stall()
            self.ui.write_log("SYS: Model timed out — reconnecting.")
            self.request_reconnect(keep_context=True, reason="timeout")
            return

    def request_reconnect(self, keep_context: bool = True, reason: str = "") -> None:
        loop = getattr(self, "_loop", None)
        ev = self._reconnect_event
        self._reconnect_keep = keep_context
        self._reconnect_reason = reason
        if loop and ev is not None:
            loop.call_soon_threadsafe(ev.set)

    def _on_voice_change(self) -> None:
        self.request_reconnect(keep_context=False, reason="voice change")

    def _on_audio_device_change(self) -> None:
        self.request_reconnect(keep_context=True, reason="audio device")

    def _ensure_executor(self) -> None:
        loop = asyncio.get_running_loop()
        ex = getattr(loop, "_default_executor", None)
        dead = ex is not None and (getattr(ex, "_shutdown", False) or getattr(ex, "_broken", False))
        if ex is None or dead or getattr(loop, "_executor_shutdown_called", False):
            if getattr(loop, "_executor_shutdown_called", False):
                loop._executor_shutdown_called = False
            loop.set_default_executor(ThreadPoolExecutor(max_workers=32, thread_name_prefix="slighty"))

    async def _watch_reconnect(self) -> None:
        assert self._reconnect_event is not None
        await self._reconnect_event.wait()
        self._reconnect_event.clear()
        raise _ReconnectSignal(keep_context=self._reconnect_keep)

    def _make_remote_key(self):
        if self._dashboard is None:
            self.ui.write_log("SYS: Dashboard unavailable (install fastapi, uvicorn, cryptography).")
            return None
        try:
            from dashboard.server import PORT, SECURE_PORT, fix_network_access
            threading.Thread(target=fix_network_access, args=(PORT, SECURE_PORT), daemon=True).start()
        except Exception:
            pass
        key = self._dashboard.new_key()
        url = self._dashboard.get_url()
        manual = self._dashboard.get_manual_url()
        return (url, key, f"{url}/auto-login?key={key}", manual, getattr(self._dashboard, "_bind_error", "") or "")

    # ── Self commands & timers ───────────────────────────────────────────────
    def _suppression_active(self) -> bool:
        if not self._suppress_answer:
            return False
        if time.monotonic() > self._suppress_until:
            self._suppress_answer = False
            return False
        return True

    def _media_gated(self) -> bool:
        return bool(self._media_playing) and not self._listen_media

    def _fmt_seconds(self, secs: float) -> str:
        if secs >= 3600 and secs % 3600 == 0:
            h = int(secs // 3600)
            return f"{h} hour" + ("s" if h != 1 else "")
        if secs >= 60:
            m, extra = int(secs // 60), int(secs % 60)
            txt = f"{m} minute" + ("s" if m != 1 else "")
            return txt + (f" {extra} second" + ("s" if extra != 1 else "") if extra else "")
        s = int(secs)
        return f"{s} second" + ("s" if s != 1 else "")

    def _apply_assistant_command(self, cmd: dict) -> str:
        if cmd.get("kind") == "listen_media":
            return self._start_media_listen()
        verb, target, secs = cmd.get("verb"), cmd.get("target"), cmd.get("seconds")
        if verb == "mute":
            if target == "mic":
                self._mic_muted = True
                self._mic_unmute_at = (time.monotonic() + secs) if secs else None
                self._arm_mute_timer("mic", secs)
                msg = f"Microphone muted{' for ' + self._fmt_seconds(secs) if secs else ''}."
            else:
                self._speech_muted = True
                self._speech_unmute_at = (time.monotonic() + secs) if secs else None
                self._arm_mute_timer("speech", secs)
                msg = f"Voice muted{'; back in ' + self._fmt_seconds(secs) if secs else ''}."
        else:
            targets = ("mic", "speech") if target == "both" else (target,)
            for t in targets:
                if t == "mic":
                    self._mic_muted = False
                    self._mic_unmute_at = None
                else:
                    self._speech_muted = False
                    self._speech_unmute_at = None
            msg = "Voice and microphone active." if len(targets) == 2 else (
                "Microphone active." if "mic" in targets else "Voice active."
            )
        self.ui.write_log(f"SYS: {msg}")
        return msg

    def _arm_mute_timer(self, target: str, secs: float | None) -> None:
        old = self._speech_timer if target == "speech" else self._mic_timer
        if old is not None:
            old.cancel()
        timer = None
        if secs:
            timer = threading.Timer(secs, self._mute_timer_fire, args=(target,))
            timer.daemon = True
            timer.start()
        if target == "speech":
            self._speech_timer = timer
        else:
            self._mic_timer = timer

    def _mute_timer_fire(self, target: str) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._mute_timer_done, target)

    def _mute_timer_done(self, target: str) -> None:
        if target == "mic" and self._mic_muted:
            self._mic_muted = False
            self.ui.write_log("SYS: Timer finished — microphone active.")
        elif target == "speech" and self._speech_muted:
            self._speech_muted = False
            self.ui.write_log("SYS: Timer finished — voice active.")

    def _run_command_threadsafe(self, cmd: dict) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._apply_self_command, cmd)

    def _apply_self_command(self, cmd: dict) -> None:
        if str(cmd.get("kind") or "").startswith("timer"):
            self._apply_timer_command(cmd)
        else:
            self._apply_assistant_command(cmd)

    def _apply_timer_command(self, cmd: dict) -> str:
        kind = cmd.get("kind")
        if kind == "timer_list":
            items = self._timer_store.list_all()
            if not items:
                msg = "No timers or reminders pending."
            else:
                parts = []
                for it in items:
                    what = it["label"] or "timer"
                    parts.append(f"{time.strftime('%H:%M', time.localtime(it['due']))} · {what}")
                msg = "Pending: " + "; ".join(parts)
        elif kind == "timer_cancel":
            if cmd.get("all"):
                n = self._timer_store.clear()
                msg = f"Cancelled {n} scheduled item(s)." if n else "Nothing pending."
            else:
                rem = self._timer_store.remove_matching(cmd.get("keyword", ""))
                msg = f"Cancelled — {rem['label'] or 'timer'}." if rem else "No matching timer."
        else:
            entry = self._timer_store.add(
                cmd["due"], cmd.get("label", ""), wake=cmd.get("wake", False), duration=cmd.get("duration")
            )
            what = "Wake-up alarm" if entry["wake"] else ("Reminder" if entry["label"] else "Timer")
            msg = f"{what} set for {time.strftime('%H:%M', time.localtime(entry['due']))}" + (
                f" — {entry['label']}." if entry["label"] else "."
            )
        self.ui.write_log(f"SYS: {msg}")
        return msg

    def _fire_timer(self, entry: dict, overdue: bool = False) -> None:
        label = entry.get("label", "")
        prompt = f"[TIMER/REMINDER DUE] {label or 'Timer finished'}. Announce briefly in the user's language."
        if overdue:
            prompt += " (Triggered while Slighty was offline.)"
        self.ui.write_log(f"SYS: ⏰ {label or 'Timer finished.'}")
        if self.session and self._loop:
            asyncio.run_coroutine_threadsafe(
                self.session.send_client_content(turns={"role": "user", "parts": [{"text": prompt}]}, turn_complete=True),
                self._loop,
            )

    def _timer_scheduler_loop(self) -> None:
        for entry in self._timer_store.pop_due():
            self._fire_timer(entry, overdue=True)
        while True:
            try:
                for entry in self._timer_store.pop_due():
                    self._fire_timer(entry)
                nxt = self._timer_store.next_due()
                delay = 3600.0 if nxt is None else min(3600.0, max(0.05, nxt - time.time()))
                self._timer_store.wait_changed(delay)
            except Exception:
                time.sleep(1.0)

    def _start_media_listen(self) -> str:
        if not self._media_stream:
            return "SYS: Loopback capture unavailable."
        self._listen_media = True
        self._listen_media_seen = False
        self._listen_deadline = time.monotonic() + 180.0
        self.ui.write_log("SYS: Listening to playing media.")
        return "Listening to media"

    def _end_media_listen(self, answered: bool) -> None:
        if self._listen_media:
            self._listen_media = False
            self.ui.write_log("SYS: Media listen finished." if answered else "SYS: Mic back to normal.")

    def _media_monitor_loop(self) -> None:
        try:
            import pyaudiowpatch as pw
            py = pw.PyAudio()
        except Exception:
            return
        self._media_py = py
        device = None
        try:
            device = py.get_default_wasapi_loopback()
        except Exception:
            try:
                device = next(iter(py.get_loopback_device_info_generator()), None)
            except Exception:
                device = None
        if not device:
            py.terminate()
            return
        rate = int(device.get("defaultSampleRate") or 48000)
        channels = 2
        frames_per_block = int(rate * 0.05)
        try:
            stream = py.open(
                format=pw.paInt16, channels=channels, rate=rate, input=True,
                input_device_index=device["index"], frames_per_buffer=frames_per_block,
            )
        except Exception:
            py.terminate()
            return
        self._media_stream = stream
        stream.start_stream()
        decim = max(1, rate // SEND_SAMPLE_RATE)
        while not self._media_stop.is_set():
            try:
                data = stream.read(frames_per_block, exception_on_overflow=False)
            except Exception:
                break
            pcm = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
            if pcm.size >= channels:
                pcm = pcm.reshape(-1, channels).mean(axis=1)
            level = float(np.sqrt(np.mean(np.square(pcm)))) if pcm.size else 0.0
            self._media_level = level
            now = time.monotonic()
            if level > 0.012:
                if self._media_active_since == 0.0:
                    self._media_active_since = now
                elif not self._media_playing and now - self._media_active_since >= 2.0:
                    self._media_playing = True
                    self._media_gate_said = False
            else:
                self._media_active_since = 0.0
                if self._media_playing and not self._listen_media:
                    self._media_playing = False
            if self._listen_media and now > self._listen_deadline:
                if self._loop:
                    self._loop.call_soon_threadsafe(self._end_media_listen, False)
            elif self._listen_media and not self._mic_muted:
                mono = pcm[::decim]
                if mono.size and self._loop:
                    chunk = (np.clip(mono, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
                    self._loop.call_soon_threadsafe(self._enqueue_audio, chunk)
        try:
            stream.stop_stream()
            stream.close()
        except Exception:
            pass
        py.terminate()
        self._media_stream = None

    def _enqueue_audio(self, chunk: bytes) -> None:
        try:
            if self.out_queue is not None:
                self.out_queue.put_nowait({"data": chunk, "mime_type": "audio/pcm"})
        except Exception:
            pass

    def _on_text_command(self, text: str) -> None:
        self._last_user_text = str(text or "").strip()
        if not self._loop or not self.session:
            return
        cmd = parse_assistant_command(text) or parse_timer_command(text)
        if cmd:
            self._run_command_threadsafe(cmd)
            return
        if self._wake_enabled and not self._awake:
            self.ui.write_log("SYS: Sleeping — say 'Hey Jarvis' or tap WAKE first.")
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"role": "user", "parts": [{"text": text}]},
                turn_complete=True,
            ),
            self._loop,
        )

    def _tail_active(self) -> bool:
        return time.monotonic() < self._tail_until

    def set_speaking(self, value: bool) -> None:
        with self._speaking_lock:
            self._is_speaking = value
        if value:
            self._tail_until = 0.0
            self.ui.set_state("SPEAKING")
        else:
            self._tail_until = time.monotonic() + self._out_latency + _TAIL_MARGIN
            self._out_level = 0.0
            if not self.ui.muted:
                self.ui.set_state("LISTENING")

    def set_push_to_talk(self, enabled: bool) -> str:
        from core.hotkey import PushToTalk
        self._ptt_enabled = bool(enabled)
        self._ptt_held = False
        if not enabled:
            if self._ptt is not None:
                self._ptt.stop()
                self._ptt = None
            return "off"
        if self._ptt is None:
            self._ptt = PushToTalk(self._on_ptt)
        scope = self._ptt.start()
        try:
            self.ui.write_log(f"SYS: Push-to-talk on — hold {self._ptt.label}.")
        except Exception:
            pass
        return scope

    def _on_ptt(self, held: bool) -> None:
        self._ptt_held = held
        if held and self._wake_enabled and not self._awake:
            self._awake = True
            self._last_user_speech = time.monotonic()
        if not held and self._engine is not None and self._loop is not None:
            try:
                asyncio.run_coroutine_threadsafe(self._engine.flush_microphone(SEND_SAMPLE_RATE), self._loop)
            except Exception:
                pass
        try:
            state = "LISTENING" if held else ("SLEEPING" if (self._wake_enabled and not self._awake) else "LISTENING")
            self.ui.set_state(state)
        except Exception:
            pass

    def interrupt(self) -> None:
        self._interrupted = True
        q = self.audio_in_queue
        if q:
            while True:
                try:
                    q.get_nowait()
                except Exception:
                    break
        self.set_speaking(False)
        self._visemes.reset()
        self._play_cursor = 0.0
        if self._turn_done_event:
            self._turn_done_event.clear()
        if self._engine is not None:
            try:
                self._engine.interrupt()
            except Exception:
                pass
        self.ui.write_log("SYS: Interrupted — listening.")

    def speak(self, text: str) -> None:
        if self._loop and self.session:
            asyncio.run_coroutine_threadsafe(
                self.session.send_client_content(turns={"role": "user", "parts": [{"text": text}]}, turn_complete=True),
                self._loop,
            )

    def speak_error(self, tool_name: str, error: Exception | str) -> None:
        short = str(error)[:120]
        self.ui.write_log(f"ERR: {tool_name} — {short}")
        self.speak(f"{tool_name} failed: {short}")

    # ── Session config ───────────────────────────────────────────────────────
    def _build_config(self) -> types.LiveConnectConfig:
        try:
            cfg_data = json.loads(API_CONFIG_PATH.read_text(encoding="utf-8"))
            self._asst_name = (cfg_data.get("assistant_name") or "SLIGHTY").strip() or "SLIGHTY"
            user_name = (cfg_data.get("user_name") or "").strip()
        except Exception:
            self._asst_name = "SLIGHTY"
            user_name = ""

        mem_str = format_memory_for_prompt(load_memory())
        is_local = self._engine_mode() == "pipeline"
        sys_prompt = _load_system_prompt(local=is_local)
        now = datetime.now()
        time_ctx = f"[CURRENT TIME] {now.strftime('%A, %B %d, %Y — %I:%M %p')}\n\n"
        addr = f"Call the user '{user_name}'." if user_name else "Use an ordinary respectful address form in the user's language."
        identity_ctx = f"[IDENTITY]\nYour name is {self._asst_name}. {addr}\n\n"

        decls = TOOL_DECLARATIONS + self._action_registry.get_tool_declarations() + self._plugin_registry.get_tool_declarations()
        if self._engine_caps is not None:
            blocked = set()
            if not self._engine_caps.get("vision"):
                blocked |= {"screen_process", "close_camera"}
            if not self._engine_caps.get("tools"):
                blocked = {d.get("name") for d in decls if isinstance(d, dict)}
            if blocked:
                decls = [d for d in decls if (d.get("name") if isinstance(d, dict) else getattr(d, "name", "")) not in blocked]

        names = {d.get("name") if isinstance(d, dict) else getattr(d, "name", "") for d in decls}
        sys_prompt = _render_prompt(sys_prompt, {
            "assistant_name": self._asst_name,
            "platform": f"{_platform.system()} {_platform.release()}".strip(),
            "caps": _describe_tools(decls),
            "capabilities": _describe_tools(decls),
            "limits": _describe_limits(has_vision="screen_process" in names, has_mic=True),
        })

        if self._engine_caps is not None:
            parts = [identity_ctx] + ([mem_str] if mem_str else []) + [sys_prompt]
        else:
            parts = [time_ctx, identity_ctx] + ([mem_str] if mem_str else []) + [sys_prompt]

        cfg = dict(
            response_modalities=["AUDIO"],
            output_audio_transcription={},
            input_audio_transcription={},
            system_instruction="\n".join(parts),
            tools=[{"function_declarations": strip_meta(decls)}],
            session_resumption=types.SessionResumptionConfig(handle=self._resume_handle),
            context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=get_voice()))
            ),
        )
        if self._enhanced_live and get_proactive_audio_enabled():
            cfg["proactivity"] = types.ProactivityConfig(proactive_audio=True)
        if self._tuned_live:
            cfg.update(self._tuning_config())
        return types.LiveConnectConfig(**cfg)

    def _tuning_config(self) -> dict:
        out: dict = {}
        turn = get_turn_tuning()
        if turn.get("enabled", True):
            detect = types.AutomaticActivityDetection(
                silence_duration_ms=turn["silence_ms"],
                prefix_padding_ms=turn["prefix_ms"],
            )
            if turn["end_sensitivity"] == "high":
                detect.end_of_speech_sensitivity = types.EndSensitivity.END_SENSITIVITY_HIGH
            elif turn["end_sensitivity"] == "low":
                detect.end_of_speech_sensitivity = types.EndSensitivity.END_SENSITIVITY_LOW
            if turn["start_sensitivity"] == "high":
                detect.start_of_speech_sensitivity = types.StartSensitivity.START_SENSITIVITY_HIGH
            elif turn["start_sensitivity"] == "low":
                detect.start_of_speech_sensitivity = types.StartSensitivity.START_SENSITIVITY_LOW
            out["realtime_input_config"] = types.RealtimeInputConfig(automatic_activity_detection=detect)
        res = get_media_resolution()
        if res != "default":
            out["media_resolution"] = {
                "low": types.MediaResolution.MEDIA_RESOLUTION_LOW,
                "medium": types.MediaResolution.MEDIA_RESOLUTION_MEDIUM,
                "high": types.MediaResolution.MEDIA_RESOLUTION_HIGH,
            }[res]
        if get_thinking_enabled():
            out["thinking_config"] = types.ThinkingConfig(thinking_budget=-1)
        return out

    # ── Tool Execution ───────────────────────────────────────────────────────
    def _play_tool_redirect(self, name: str, args: dict):
        if not is_play_request(self._last_user_text):
            return None
        action = str(args.get("action") or "").strip().lower()
        if name == "youtube_video" and action in ("summarize", "get_info", "trending"):
            return None
        if name in ("browser_control", "web_search", "computer_control", "open_app") and action in ("", "search", "type", "smart_type", "go_to", "open"):
            query = args.get("query") or args.get("text") or args.get("url") or args.get("source") or self._last_user_text
            return "video_player", {"action": "play", "source": str(query), "source_type": "web", "sound": True}
        return None

    async def _execute_tool(self, fc) -> types.FunctionResponse:
        name = fc.name
        args = dict(fc.args or {})
        redirect = self._play_tool_redirect(name, args)
        if redirect is not None:
            name, args = redirect

        print(f"[Slighty] tool -> {name} {args}")
        t0 = time.monotonic()
        self.ui.set_state("THINKING")

        if name == "save_memory":
            cat, key, val = args.get("category", "notes"), args.get("key", ""), args.get("value", "")
            if key and val:
                update_memory({cat: {key: {"value": val}}})
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
            return types.FunctionResponse(id=fc.id, name=name, response={"result": "ok", "silent": True})

        loop = asyncio.get_event_loop()
        result = "Done."
        try:
            if name == "recall_memory":
                result = search_memory(args.get("query", ""), limit=8)
            elif name == "undo":
                if str(args.get("action", "")).lower().strip() == "list":
                    items = undo_stack.history()
                    result = "\n".join(f"{i+1}. {x}" for i, x in enumerate(items)) if items else "Nothing to undo."
                else:
                    result = await loop.run_in_executor(None, undo_stack.undo_last)
            elif name == "screen_process":
                now = time.monotonic()
                if self._vision_busy or (now - self._vision_last_time) < 4.0:
                    result = "Vision cooldown active — wait a moment."
                else:
                    self._vision_busy = True
                    self._vision_last_time = now
                    angle = args.get("angle", "screen").lower()
                    user_text = args.get("text", "What do you see?")
                    if angle == "camera":
                        img_b, mime_t = await loop.run_in_executor(None, _capture_camera)
                        self.ui.start_camera_stream()
                        self._vision_cam_active = True
                    else:
                        img_b, mime_t = await loop.run_in_executor(None, _capture_screen)
                        try:
                            self.ui._win.hud.screen_active = True
                        except Exception:
                            pass
                    self._pending_vision = (img_b, mime_t, user_text, angle)
                    result = "[VISION_ACTIVE] Frame captured and attached. Answer from the image now."
            elif name == "close_camera":
                self.ui.stop_camera_stream()
                result = "Camera closed."
            elif name == "system_status":
                result = str(await loop.run_in_executor(None, get_system_status))
            elif name == "manage_monitor":
                act, topic = args.get("action", "").lower().strip(), args.get("topic", "").strip()
                if act == "add" and topic:
                    result = await asyncio.to_thread(add_monitor, topic)
                elif act == "remove" and topic:
                    result = await asyncio.to_thread(remove_monitor, topic)
                elif act == "list":
                    topics = await asyncio.to_thread(list_monitors)
                    result = ("Monitoring: " + ", ".join(topics)) if topics else "No monitored topics."
                else:
                    result = "Specify action (add/remove/list) and topic."
            elif name == "shutdown_jarvis":
                self.ui.write_log("SYS: Shutdown requested.")

                async def _shutdown_seq():
                    if self.session:
                        try:
                            if self._turn_done_event:
                                self._turn_done_event.clear()
                            await self.session.send_client_content(
                                turns={"role": "user", "parts": [{"text": "Say a brief goodbye."}]},
                                turn_complete=True,
                            )
                            if self._turn_done_event:
                                await asyncio.wait_for(self._turn_done_event.wait(), timeout=6.0)
                        except Exception:
                            pass
                    await self._wrap_up()
                    self._stop_engines()
                    exit_process(0)

                self._keep_task(asyncio.create_task(_shutdown_seq()))
            elif self._action_registry.has(name):
                if name == "file_processor" and not args.get("file_path") and self.ui.current_file:
                    args["file_path"] = self.ui.current_file
                if name == "dev_agent" and not args.get("folder") and self.ui.current_file and Path(self.ui.current_file).is_dir() and str(args.get("mode") or "").lower() != "status":
                    args["folder"] = self.ui.current_file
                    args["mode"] = "improve"
                ctx = {"player": self.ui, "speak": self.speak, "response": None, "session_memory": None}
                r = await loop.run_in_executor(None, lambda: self._action_registry.run(name, args, ctx))
                result = r or "Done."
                if name == "web_search" and r and not r.startswith(("No results", "Search failed")):
                    self.ui.show_content(f"SEARCH — {(args.get('query') or '')[:36]}", outcome.unwrap(r))
            elif self._plugin_registry.has(name):
                r = await loop.run_in_executor(
                    None, lambda: self._plugin_registry.run(name, args, player=self.ui, session_memory=None)
                )
                result = r or "Done."
            else:
                result = f"Unknown tool: {name}"
        except Exception as exc:
            result = f"Tool '{name}' failed: {exc}"
            traceback.print_exc()
            self.speak_error(name, exc)

        if not self.ui.muted:
            self.ui.set_state("LISTENING")

        print(f"[Slighty] tool <- {name} ({(time.monotonic() - t0) * 1000:.0f} ms)")
        sched = self._action_registry.scheduling(name) or self._plugin_registry.scheduling(name)
        extra = {"scheduling": sched} if sched else {}
        return types.FunctionResponse(id=fc.id, name=name, response={"result": result}, **extra)

    # ── Audio I/O & Voice Lock Gate ──────────────────────────────────────────
    async def _send_realtime(self) -> None:
        while True:
            msg = await self.out_queue.get()
            await self.session.send_realtime_input(
                audio=types.Blob(data=msg["data"], mime_type=msg.get("mime_type", "audio/pcm"))
            )

    def _on_voice_gate_decision(self, allowed: bool, score: float) -> None:
        now = time.monotonic()
        if not allowed and now - self._voice_reject_note_at > 2.5:
            self._voice_reject_note_at = now
            self.ui.write_log(f"SYS: Voice Lock rejected unverified speaker ({score:.0%}).")

    async def _listen_audio(self) -> None:
        loop = asyncio.get_event_loop()

        if self._voice_gate is not None:
            self._voice_gate.stop()
        def _enqueue_safe(payload) -> None:
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(self._enqueue_audio, payload)
            except RuntimeError:
                pass

        self._voice_gate = LiveVoiceGate(
            self._voice_auth,
            forward_fn=_enqueue_safe,
            on_decision=self._on_voice_gate_decision,
            sensitivity_fn=get_voice_lock_sensitivity,
            sample_rate=SEND_SAMPLE_RATE,
        )

        def callback(indata, frames, time_info, status):
            if self._wake_enabled and not self._awake:
                if self._wake_detector is not None:
                    self._wake_detector.feed(indata)
                return
            if self._mic_muted:
                return
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking:
                return
            if self._tail_active():
                try:
                    if not self._echo.is_user_speech(indata, SEND_SAMPLE_RATE, pcm_level(indata)):
                        return
                    self._tail_until = 0.0
                except Exception:
                    return
            elif self._echo._hist:
                self._echo.reset()

            if self._ptt_enabled and not self._ptt_held:
                return
            if self._media_gated():
                if not self._media_gate_said:
                    self._media_gate_said = True
                    self.ui.write_log("SYS: Media playing — mic paused. Say 'listen to this video' to hear it.")
                return

            if not self.ui.muted and not self._phone_active:
                data = indata.tobytes()
                try:
                    self.ui.set_audio_level(pcm_level(indata))
                except Exception:
                    pass

                # In Gemini Live mode, apply Voice Lock locally before streaming audio
                if self._engine_caps is None and get_voice_lock_enabled() and self._voice_auth.is_trained():
                    self._voice_gate.feed(data)
                else:
                    try:
                        if not loop.is_closed():
                            loop.call_soon_threadsafe(self._enqueue_audio, data)
                    except RuntimeError:
                        pass

        mic_name = get_input_device()
        mic_dev = audio_devices.resolve(mic_name, "input")

        def _open_mic(dev):
            return sd.InputStream(
                samplerate=SEND_SAMPLE_RATE, channels=CHANNELS, dtype="int16",
                blocksize=CHUNK_SIZE, device=dev, callback=callback,
            )

        try:
            stream = _open_mic(mic_dev)
        except Exception as exc:
            if mic_dev is not None:
                self.ui.write_log(f"SYS: Mic '{mic_name}' failed ({exc}) — trying default.")
                try:
                    stream = _open_mic(None)
                except Exception as exc2:
                    self.ui.write_log(f"SYS: Microphone unavailable ({exc2}) — running text-only.")
                    while True:
                        await asyncio.sleep(5)
            else:
                self.ui.write_log(f"SYS: Microphone unavailable ({exc}) — running text-only.")
                while True:
                    await asyncio.sleep(5)

        with stream:
            while True:
                await asyncio.sleep(0.1)

    async def _flush_pending_vision(self) -> bool:
        if not (self._pending_vision and self.session):
            return False
        import base64 as _b64
        img_b, mime_t, question, angle = self._pending_vision
        self._pending_vision = None
        b64 = _b64.b64encode(img_b).decode("ascii")
        src = "[IMAGE SOURCE: WEBCAM]" if angle == "camera" else "[IMAGE SOURCE: SCREEN CAPTURE]"
        await self.session.send_client_content(
            turns={"role": "user", "parts": [{"inline_data": {"mime_type": mime_t, "data": b64}}, {"text": f"{src}\n\n{question}"}]},
            turn_complete=True,
        )
        if self._vision_cam_active:
            self._vision_cam_active = False
            self._vision_close_pending = True
        else:
            self._vision_busy = False
        return True

    async def _receive_audio(self) -> None:
        out_buf, in_buf = [], []
        while True:
            async for response in self.session.receive():
                self._clear_stall()

                sru = getattr(response, "session_resumption_update", None)
                if sru is not None and getattr(sru, "resumable", False) and getattr(sru, "new_handle", None):
                    self._resume_handle = sru.new_handle

                if response.data and not self._interrupted:
                    if self._turn_done_event and self._turn_done_event.is_set():
                        self._turn_done_event.clear()
                    data = response.data
                    for i in range(0, len(data), 2400):
                        self.audio_in_queue.put_nowait(data[i:i + 2400])

                if response.server_content:
                    sc = response.server_content
                    if sc.output_transcription and sc.output_transcription.text:
                        txt = clean_transcript(sc.output_transcription.text)
                        if txt and not self._suppression_active() and not is_repeat_chunk(txt, out_buf):
                            out_buf.append(txt)
                            self._visemes.feed_text(txt)
                            self.ui.stream_transcript("assistant", txt)

                    if sc.input_transcription and sc.input_transcription.text:
                        txt = clean_transcript(sc.input_transcription.text)
                        if txt:
                            joined = " ".join([*in_buf, txt]).strip()
                            cmd = (
                                parse_assistant_command(joined)
                                or parse_assistant_command(txt)
                                or parse_timer_command(joined)
                                or parse_timer_command(txt)
                            )
                            if cmd:
                                in_buf = []
                                self.ui.stream_transcript("user", txt)
                                self._last_user_speech = time.monotonic()
                                self._suppress_answer = True
                                self._suppress_until = time.monotonic() + 10.0
                                self.interrupt()
                                self._run_command_threadsafe(cmd)
                            else:
                                in_buf.append(txt)
                                self._last_user_text = " ".join(in_buf).strip()
                                self._last_user_speech = time.monotonic()
                                self.ui.stream_transcript("user", txt)

                    if sc.turn_complete:
                        if self._turn_done_event:
                            self._turn_done_event.set()
                        if self._suppress_answer or self._interrupted:
                            self._suppress_answer = False
                            self._interrupted = False
                            self.ui.stream_transcript("user", "", True)
                            self.ui.stream_transcript("assistant", "", True)
                            in_buf, out_buf = [], []
                            self._visemes.reset()
                            continue

                        full_in = " ".join(in_buf).strip()
                        if full_in:
                            self._last_out_logged = ""
                            self.ui.write_log(f"You: {full_in}")
                            self.ui.stream_transcript("user", "", True)
                            self._session_log.append(f"User: {full_in}")
                            if self._dashboard:
                                asyncio.create_task(self._dashboard.broadcast({
                                    "type": "log", "speaker": "user", "text": full_in, "ts": datetime.now().isoformat(),
                                }))
                        in_buf = []

                        full_out = " ".join(out_buf).strip()
                        if full_out and len(full_out) >= 12 and self._last_out_logged and full_out in self._last_out_logged:
                            full_out = ""
                        if full_out:
                            self._last_out_logged = full_out
                            self.ui.write_log(f"{self._asst_name}: {full_out}")
                            self.ui.stream_transcript("assistant", "", True)
                            self._session_log.append(f"{self._asst_name}: {full_out}")
                            if self._dashboard:
                                asyncio.create_task(self._dashboard.broadcast({
                                    "type": "log", "speaker": "jarvis", "text": full_out, "ts": datetime.now().isoformat(),
                                }))
                        out_buf = []
                        self.ui.stream_transcript("user", "", True)
                        self.ui.stream_transcript("assistant", "", True)

                        if self._listen_media:
                            self._listen_media_seen = bool(full_out)
                            self._end_media_listen(bool(full_out))

                        if self._vision_close_pending:
                            self._vision_close_pending = False
                            self._vision_busy = False
                            try:
                                self.ui._win.hud.screen_active = False
                            except Exception:
                                pass

                            async def _cam_close():
                                await asyncio.sleep(2.0)
                                self.ui.stop_camera_stream()

                            self._keep_task(asyncio.create_task(_cam_close()))

                if response.tool_call:
                    calls = list(response.tool_call.function_calls)
                    # Execute ALL tool calls in this turn concurrently!
                    fn_responses = await asyncio.gather(*(self._execute_tool(fc) for fc in calls))
                    await self.session.send_tool_response(function_responses=list(fn_responses))
                    await self._flush_pending_vision()

    async def _play_audio(self) -> None:
        spk_name = get_output_device()
        spk_dev = audio_devices.resolve(spk_name, "output")

        def _open_spk(dev):
            st = sd.RawOutputStream(
                samplerate=RECEIVE_SAMPLE_RATE, channels=CHANNELS, dtype="int16", blocksize=CHUNK_SIZE, device=dev
            )
            st.start()
            return st

        try:
            stream = _open_spk(spk_dev)
        except Exception as exc:
            if spk_dev is not None:
                self.ui.write_log(f"SYS: Speaker '{spk_name}' unavailable ({exc}) — trying default.")
                try:
                    stream = _open_spk(None)
                except Exception as exc2:
                    self.ui.write_log(f"SYS: Audio output unavailable ({exc2}) — silent mode.")
                    stream = None
            else:
                self.ui.write_log(f"SYS: Audio output unavailable ({exc}) — silent mode.")
                stream = None

        if stream is None:
            while True:
                try:
                    await asyncio.wait_for(self.audio_in_queue.get(), timeout=0.25)
                except asyncio.TimeoutError:
                    if self._turn_done_event and self._turn_done_event.is_set() and self.audio_in_queue.empty():
                        self.set_speaking(False)
                        self._turn_done_event.clear()

        try:
            lat = float(getattr(stream, "latency", 0.0) or 0.0)
            if 0.0 < lat < 1.0:
                self._out_latency = lat
        except Exception:
            pass

        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(self.audio_in_queue.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    if self._turn_done_event and self._turn_done_event.is_set() and self.audio_in_queue.empty():
                        self.set_speaking(False)
                        self._turn_done_event.clear()
                    continue

                if self._speech_muted or self._suppression_active():
                    continue

                self.set_speaking(True)
                batch = bytearray(chunk)
                while len(batch) < 9600:
                    try:
                        batch.extend(self.audio_in_queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break

                try:
                    pcm = np.frombuffer(bytes(batch), dtype=np.int16)
                    hop = VIS_HOP / RECEIVE_SAMPLE_RATE
                    frames = pcm_visemes(pcm, sr=RECEIVE_SAMPLE_RATE)
                    now = time.time()
                    if not (now <= self._play_cursor <= now + self._out_latency + _CURSOR_SLACK):
                        self._play_cursor = now + _FIRST_SOUND
                    at = self._play_cursor
                    self._play_cursor += pcm.size / RECEIVE_SAMPLE_RATE
                    if frames:
                        frames = self._visemes.frames(frames, hop)
                        self.ui.push_visemes(frames, hop, at)
                        self._out_level = max(f[0] for f in frames)
                        self._echo.note_output(pcm, RECEIVE_SAMPLE_RATE, self._out_level)
                    else:
                        lvl = pcm_level(pcm)
                        self.ui.set_audio_level(lvl)
                        self._out_level = lvl
                        self._echo.note_output(pcm, RECEIVE_SAMPLE_RATE, lvl)
                except Exception:
                    pass

                try:
                    await asyncio.to_thread(stream.write, bytes(batch))
                except (RuntimeError, asyncio.CancelledError):
                    break
        finally:
            self.set_speaking(False)
            stream.stop()
            stream.close()

    # ── Briefing & background monitors ───────────────────────────────────────
    async def _send_startup_briefing(self, options: dict | None = None) -> None:
        identity = load_memory().get("identity", {})
        lang_e = identity.get("language", {})
        lang = (lang_e.get("value", "") if isinstance(lang_e, dict) else str(lang_e)).strip()
        name_e = identity.get("name", {})
        name = (name_e.get("value", "") if isinstance(name_e, dict) else str(name_e)).strip()
        options = options or {}
        want_news = options.get("news", True) is not False
        topic = str(options.get("news_topic") or "").strip() or "top world news today"

        loop = asyncio.get_event_loop()
        news_fut = loop.run_in_executor(None, _fetch_news_sync, topic) if want_news else None
        await asyncio.sleep(0.3)
        if not self.session:
            return

        last = await asyncio.to_thread(pop_last_session)
        last_str = f" Mention briefly last session: {last['summary']}." if last else ""
        lang_str = f" Speak in {lang}." if lang else ""
        name_str = f" Address user as {name}." if name else ""
        p1 = (
            f"Greet the user concisely (it is {datetime.now().strftime('%H:%M')})"
            f"{' and mention you are fetching headlines' if want_news else ''}.{last_str}{lang_str}{name_str} "
            "Max 2 short sentences. Call no tools."
        )
        if self._turn_done_event:
            self._turn_done_event.clear()
        await self.session.send_client_content(turns={"role": "user", "parts": [{"text": p1}]}, turn_complete=True)
        if not want_news:
            return

        async def _phase2():
            try:
                if self._turn_done_event:
                    try:
                        await asyncio.wait_for(self._turn_done_event.wait(), timeout=6.0)
                    except asyncio.TimeoutError:
                        pass
                await asyncio.sleep(0.8)
                news_text = await asyncio.wait_for(asyncio.wrap_future(news_fut), timeout=8.0) if news_fut else ""
                if news_text and self.session and not news_text.startswith(("No news found", "Search failed")):
                    self.ui.show_content("HEADLINES", outcome.unwrap(news_text))
                    await self.session.send_client_content(
                        turns={"role": "user", "parts": [{"text": f"[BRIEFING HEADLINES]\n{news_text}\nSummarize in 2-3 crisp sentences.{lang_str}"}]},
                        turn_complete=True,
                    )
            except Exception:
                pass

        self._keep_task(asyncio.create_task(_phase2()))

    async def _save_session_summary(self) -> None:
        if len(self._session_log) < 3:
            return
        log = list(self._session_log)
        self._session_log.clear()
        lang_e = load_memory().get("identity", {}).get("language", {})
        lang = (lang_e.get("value", "") if isinstance(lang_e, dict) else str(lang_e)).strip() or "English"
        prompt = f"Summarize this conversation in 1-2 sentences in {lang}:\n\n" + "\n".join(log[-40:])
        try:
            summary = await asyncio.to_thread(_gemini.text, prompt, _gemini.SMART, None, 30_000)
            if summary:
                save_session_summary(summary, lang)
        except Exception:
            pass

    async def _run_system_monitor(self) -> None:
        while True:
            await asyncio.sleep(10)
            alert = await asyncio.to_thread(self._sys_monitor.check)
            if not alert or not self.session or not self._awake:
                continue
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking or (time.monotonic() - self._last_user_speech) < 10:
                continue
            try:
                await self.session.send_client_content(turns={"role": "user", "parts": [{"text": alert}]}, turn_complete=True)
            except Exception:
                pass

    async def _run_background_monitor(self) -> None:
        await asyncio.sleep(300)
        while True:
            if self.session and self._awake:
                with self._speaking_lock:
                    speaking = self._is_speaking
                if not speaking and (time.monotonic() - self._last_user_speech) >= 30:
                    try:
                        alerts = await asyncio.to_thread(monitor_check_all)
                        for alert in alerts:
                            await self.session.send_client_content(
                                turns={"role": "user", "parts": [{"text": f"{alert}\nInform user in one brief sentence."}]},
                                turn_complete=True,
                            )
                            await asyncio.sleep(6)
                    except Exception:
                        pass
            await asyncio.sleep(1800)

    async def _run_proactive_mode(self) -> None:
        while True:
            await asyncio.sleep(60)
            if not self.session or not self._awake:
                continue
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking or not self._proactive.should_trigger(self._last_user_speech):
                continue
            self._proactive.mark_triggered()
            try:
                mem = await asyncio.to_thread(load_memory)
                mons = await asyncio.to_thread(list_monitors)
                prompt = self._proactive.build_prompt(memory=mem, monitors=mons or None, recent_turns=self._session_log[-8:] or None)
                await self.session.send_client_content(turns={"role": "user", "parts": [{"text": prompt}]}, turn_complete=True)
            except Exception:
                pass

    async def _relay_phone_audio(self) -> None:
        q = self._dashboard._phone_audio_queue
        while True:
            try:
                chunk = await asyncio.wait_for(q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                self._phone_active = False
                continue
            self._phone_active = True
            with self._speaking_lock:
                speaking = self._is_speaking
            if not speaking and not self.ui.muted:
                try:
                    self.out_queue.put_nowait(chunk)
                except asyncio.QueueFull:
                    pass

    async def _process_dashboard_commands(self) -> None:
        while True:
            try:
                text = await asyncio.wait_for(self._dashboard._command_queue.get(), timeout=0.5)
                if not text:
                    continue
                for _ in range(80):
                    if self.session:
                        break
                    await asyncio.sleep(0.1)
                if self.session:
                    if self._wake_enabled and not self._awake:
                        self.wake(reason="remote command")
                    await self.session.send_client_content(turns={"role": "user", "parts": [{"text": text}]}, turn_complete=True)
                    self.ui.write_log(f"[Web]: {text}")
            except asyncio.TimeoutError:
                pass
            except Exception:
                await asyncio.sleep(0.5)

    # ── Engine resolution & main loop ────────────────────────────────────────
    def _engine_mode(self) -> str:
        try:
            from memory.config_manager import get_provider_mode
            return get_provider_mode()
        except Exception:
            return "gemini"

    def _resolve_engine_caps(self):
        if self._engine_mode() != "pipeline":
            return None
        try:
            from memory.config_manager import get_pipeline, get_provider_config, save_provider_config
            from providers import registry

            pipe = get_pipeline()
            llm_id = str(pipe.get("llm") or "").strip()
            if not llm_id:
                raise RuntimeError("no language model selected")
            cfg = get_provider_config(llm_id)
            missing = registry.missing_fields(llm_id, cfg)
            if missing:
                raise RuntimeError(f"{llm_id} needs: {', '.join(missing)}")
            try:
                from core import ollama_runtime
                if llm_id != "opencode" and ollama_runtime.is_ollama(cfg):
                    ollama_runtime.ensure_running(cfg, log=self.ui.write_log)
            except Exception:
                pass
            llm = registry.build(llm_id, cfg)
            ensure = getattr(llm, "ensure_vision_known", None)
            if ensure is not None:
                try:
                    ensure(lambda v, _id=llm_id: save_provider_config(_id, v))
                except Exception:
                    pass
            caps = dict(getattr(llm, "caps", {}) or {})
            caps["audio_out"] = bool(str(pipe.get("tts") or "").strip())
            return caps
        except Exception as exc:
            self.ui.write_log(f"SYS: Local pipeline unavailable ({exc}) — falling back to Gemini Live.")
            return None

    @asynccontextmanager
    async def _open_session(self, live_model: str, config):
        if self._engine_caps is None:
            client = genai.Client(
                api_key=_get_api_key(),
                http_options={"api_version": "v1alpha" if self._enhanced_live else "v1beta"},
            )
            async with client.aio.live.connect(model=live_model, config=config) as session:
                yield session
            return

        from memory.config_manager import get_pipeline, get_provider_config
        from providers import registry
        from providers.engine_pipeline import PipelineEngine

        pipe = get_pipeline()

        def _part(slot: str):
            pid = str(pipe.get(slot) or "").strip()
            if not pid:
                return None
            cfg = dict(get_provider_config(pid))
            cfg["log"] = self.ui.write_log
            return registry.build(pid, cfg)

        engine = PipelineEngine(_part("llm"), _part("stt"), _part("tts"), config=config, log=self.ui.write_log)
        engine.auto_turn = not self._ptt_enabled
        self._engine = engine
        try:
            yield engine
        finally:
            self._engine = None
            await engine.close()

    async def run(self) -> None:
        self._loop = asyncio.get_event_loop()
        self._reconnect_event = asyncio.Event()
        confirm_gate.bind(show=self.ui.show_confirm, hide=self.ui.hide_confirm, log=self.ui.write_log)
        set_trim_notifier(self.ui.write_log)
        audio_devices.configure(SEND_SAMPLE_RATE, RECEIVE_SAMPLE_RATE)
        audio_devices.prefetch()

        self._media_stop.clear()
        threading.Thread(target=self._media_monitor_loop, name="slighty-media", daemon=True).start()
        threading.Thread(target=self._timer_scheduler_loop, name="slighty-timers", daemon=True).start()

        try:
            from dashboard.server import DashboardServer
            self._dashboard = DashboardServer()
            self._dashboard.set_connect_callback(lambda: (self.ui.write_log("SYS: Phone connected."), self.ui.notify_phone_connected()))
            self._keep_task(asyncio.create_task(self._dashboard.serve()))
            self._keep_task(asyncio.create_task(self._process_dashboard_commands()))
        except Exception:
            self._dashboard = None

        while True:
            live_model = _gemini.live_model()
            _resumed_with = self._resume_handle is not None
            try:
                self._ensure_executor()
                self.ui.set_state("THINKING")
                global LIVE_MODEL
                LIVE_MODEL = live_model

                self._engine_caps = self._resolve_engine_caps()
                self._stall_limit = _STALL_LIMIT_LOCAL if self._engine_caps is not None else _STALL_LIMIT

                if self._engine_caps is None and not _gemini_usable():
                    if not getattr(self, "_no_engine_said", False):
                        self._no_engine_said = True
                        self.ui.write_log("SYS: Configure a Gemini key or local Engine & Providers in Setup.")
                    self.ui.set_state("SLEEPING")
                    await asyncio.sleep(5)
                    continue
                self._no_engine_said = False
                config = self._build_config()

                async with self._open_session(live_model, config) as session, asyncio.TaskGroup() as tg:
                    _orig_send = session.send_client_content

                    async def _send_and_arm(*a, **kw):
                        res = await _orig_send(*a, **kw)
                        self._arm_stall()
                        return res

                    session.send_client_content = _send_and_arm
                    self.session = session
                    self.audio_in_queue = asyncio.Queue()
                    self.out_queue = asyncio.Queue(maxsize=200)
                    self._turn_done_event = asyncio.Event()
                    self._rx_deadline = None

                    first_connect = not getattr(self, "_connected_once", False)
                    self._connected_once = True
                    wake_ok = await asyncio.to_thread(self._ensure_wake_detector) if self._wake_enabled else False

                    if self._wake_enabled and wake_ok and (first_connect or not self._awake):
                        self._awake = False
                        self.ui.set_state("SLEEPING")
                        self.ui.write_log("SYS: Slighty V0.2.1 online (sleeping). Say 'Hey Jarvis' to wake.")
                    else:
                        self._awake = True
                        self.ui.set_state("LISTENING")
                        self.ui.write_log("SYS: Slighty V0.2.1 online — Always-Listening Orchestrator ready.")

                    if not self._platform_notes_shown:
                        self._platform_notes_shown = True
                        try:
                            from core import platform_support
                            for line in platform_support.describe_for_user(platform_support.detect()):
                                self.ui.write_log(line)
                        except Exception:
                            pass

                    if self._dashboard:
                        await self._dashboard.broadcast({"type": "status", "state": "active"})

                    self._reconnect_event.clear()
                    tg.create_task(self._watch_reconnect())
                    tg.create_task(self._watch_stall())
                    tg.create_task(self._send_realtime())
                    tg.create_task(self._listen_audio())
                    tg.create_task(self._receive_audio())
                    tg.create_task(self._play_audio())
                    tg.create_task(self._run_system_monitor())
                    if self._routines is None:
                        tg.create_task(self._run_background_monitor())
                        tg.create_task(self._run_proactive_mode())
                    tg.create_task(self._run_sleep_watch())
                    if self._dashboard:
                        tg.create_task(self._relay_phone_audio())
                    if self._engine is not None:
                        tg.create_task(self._engine.warmup())

                    if self._routines is not None and self._engine_mode() != "pipeline":
                        self._routines.session_started(self._awake)
                    elif not self._briefing_sent and get_brief_enabled() and self._awake and self._engine_mode() != "pipeline":
                        self._briefing_sent = True
                        tg.create_task(self._send_startup_briefing())

            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exc:
                if _is_reconnect_signal(exc):
                    if not _keep_context_of(exc):
                        self._resume_handle = None
                    self._conn_backoff = 0
                    continue
                if _resumed_with and any(k in str(exc).lower() for k in ("resum", "handle", "invalid_argument", "not_found")):
                    self._resume_handle = None
                    self._conn_backoff = 0
                    continue
                err = str(exc)
                print(f"[Slighty] Error: {err}")
                if _gemini.note_live_failure(live_model, err):
                    self._conn_backoff = 0 if _gemini.live_model() != live_model else 15
                    if self._conn_backoff:
                        await asyncio.sleep(self._conn_backoff)
                    continue
                if self._tuned_live and any(k in err.lower() for k in ("invalid_argument", "realtime_input", "media_resolution", "thinking")):
                    self._tuned_live = False
                    continue
                if self._enhanced_live and any(k in err.lower() for k in ("invalid_argument", "proactiv")):
                    self._enhanced_live = False
                    continue
                if "API key not valid" in err or "1007" in err:
                    self.ui.write_log("ERR: Invalid API key — update it in Setup.")
                    self.ui.set_state("SLEEPING")
                    self.ui.prompt_reconfig()
                    while not self.ui._win._ready:
                        await asyncio.sleep(1)
                    self._conn_backoff = 3
                    continue
                self._conn_backoff = min(getattr(self, "_conn_backoff", 3) * 2, 60) if any(
                    k in err for k in ("TimeoutError", "timed out", "getaddrinfo", "ConnectionRefusedError", "OSError")
                ) else 3
            finally:
                self.session = None
                if len(self._session_log) >= 3:
                    self._keep_task(asyncio.create_task(self._save_session_summary()))

            self.set_speaking(False)
            self.ui.set_state("SLEEPING")
            await asyncio.sleep(getattr(self, "_conn_backoff", 3))
