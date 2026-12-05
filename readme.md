# Slighty V0.1.9

An independent, always-listening floating reactor-core AI orchestrator with a **parallel sub-agent swarm**, **3-mode engine setup & Engine & Providers selector** (**Gemini Live**, **Local AI / Ollama**, or **OpenCode**), **speaker verification (Voice Lock)**, and **personal-data-preserving GitHub auto-updates**.

## What's New in V0.1.9

- **OpenCode First-Class Card in Engine & Providers (`gui/providers_panel.py`, `providers/llm_opencode.py`)**
  - Switch cleanly between **Gemini Live**, **My Own Setup (Local Ollama/STT/TTS)**, and **OpenCode** directly inside **Engine & Providers** as well as first-launch Setup, with automatic OpenCode CLI detection & model dropdown population.

- **Floating Reactor Core Experience & 3-Mode Setup**
  - Runs strictly as the sleek floating reactor core and compact glass popups (no full-screen HUD window).
  - First-launch setup features three color-coded choices: **Red (Gemini API)**, **Blue (Local AI via Ollama)**, and **Black (OpenCode CLI / Server)** — powering both the always-listening orchestrator and parallel sub-agent swarm cleanly.
- **GitHub Auto-Updater (`core/updater.py`, `gui/update_panel.py`)**
  - Checks GitHub automatically at launch with a clickable notification banner and adds **Check for Updates** in Settings, preserving API keys, config, Voice Lock profile, memories, reports, and voices.

- **Always-Listening Orchestrator + Parallel Sub-Agents (`core/swarm/`, `core/orchestrator.py`)**
  - The main voice/chat model acts as an always-listening orchestrator. Ask it to *"find me the best PC parts under $600"*, *"make a Python maze game using pygame"*, and *"what is the best Espressif MCU?"* back-to-back or in one breath — each task spawns an independent sub-agent running **concurrently** (`max_parallel=6`, configurable up to 12) while you keep talking.
  - **Parallel Tool Execution inside Sub-Agents:** Every sub-agent executes multi-tool rounds concurrently via `ThreadPoolExecutor` and includes `parallel_search` (up to 8 concurrent searches) and `parallel_fetch` (up to 6 concurrent page fetches). Deep research (`researcher`) investigates sub-questions in parallel.
  - **Autonomous Coder Sub-Agent (`coder`):** Builds, tests, and verifies complete projects inside `Desktop\slight works\<project>` using OpenCode when installed or Slighty's native parallel file writer & test runner.
  - **Live Swarm Monitor (`gui/swarm_panel.py`):** Switch between `CHAT` and `SWARM (n)` right inside the floating glass overlay to inspect active sub-agents, rounds, elapsed timers, live steps, wrap-up, or cancel.
- **Voice Lock — Personal Speaker Verification (`core/voice_auth.py`, `gui/voice_trainer.py`)**
  - Separate toggleable option in **Controls** (`🔒 VOICE LOCK`) and **Setup** (`🔒 VOICE LOCK & TRAIN`).
  - Train Slighty locally on 2–4 short voice samples (MFCC + delta + pitch + spectral shape voiceprint stored in `config/voice_profile.npz`).
  - When enabled, Slighty verifies the speaker locally before forwarding audio in both Gemini Live and Local Pipeline modes, ignoring other voices and room chatter. Includes live **Test My Voice** scoring and `Relaxed` / `Balanced` / `Strict` thresholds.
- **Custom Slighty Core & UI Architecture**
  - Clean modular Slighty V0.1.9 components (`core/orchestrator.py`, `core/self_commands.py`, `core/audio_visemes.py`, `core/swarm/`, `core/voice_auth.py`, `core/updater.py`, `providers/llm_opencode.py`).

## Quick Start

```powershell
python setup.py
python main.py
```

Or launch the standalone floating overlay:

```powershell
python jarvis_overlay.py
```

## Sub-Agent Roles (`agents/*.md`)

| Role | Purpose | Tools |
| --- | --- | --- |
| `search` | Fast parallel hardware, price, spec & MCU lookups | `parallel_search`, `parallel_fetch`, `search_web`, `fetch_page`, `notes`, `write_file` |
| `researcher` | Multi-question parallel deep research with quote verification | `parallel_search`, `parallel_fetch`, `search_web`, `fetch_page`, `file_processor` |
| `coder` | Builds and tests runnable projects in `Desktop\slight works` | `write_project_file`, `read_project_file`, `list_project_files`, `run_project_cmd`, `parallel_search` |
| `analyst` | Analyzes uploaded files, PDFs, spreadsheets & code | `file_processor`, `notes`, `write_file`, `recall_memory` |
| `general` | General multi-step autonomous background tasks | `parallel_search`, `parallel_fetch`, `notes`, `write_file`, `file_processor` |

## License & Independence

This project has been developed independently and is **not a fork of any other project**. Licensed under CC BY-NC 4.0 — see [LICENSE](LICENSE).
