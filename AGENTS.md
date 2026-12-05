# Rules for coding agents working on Slighty V0.1.7

The built-in coding agent (`actions/dev_agent.py`) and coder sub-agents read this file before changing the codebase.

## Architecture Overview

- `main.py` launches `SlightyUI` (`ui.py`) on the **Qt main thread** and `SlightyOrchestrator` (`core/orchestrator.py`) on a background asyncio thread.
- Tools (`actions/*.py` and `plugins/*.py`) run on **worker threads**, never on the Qt main thread.
- There is exactly **one** `QApplication`, created by `ui.py`.
- Parallel background sub-agents live in `core/swarm/` (profiles in `agents/*.md`), spawned via `actions/subagents.py`.
- Speaker verification / Voice Lock lives in `core/voice_auth.py` with its UI in `gui/voice_trainer.py`.

## Threading Rules

Code in `actions/` and `plugins/` must **never create or touch a Qt widget** directly.
Always call thread-safe signal-backed methods on `player` (`SlightyUI`):
- `player.write_log(text)`
- `player.show_content(title, text)`
- `player.show_swarm_update(snap)`
- `player.show_quiz(topic, questions, grade=None)`
- `player.show_review(title, summary, findings)`
- `player.show_video(source, title)`

## Model Calls

Use `core.gemini` for one-shot side calls:
```python
from core import gemini
text = gemini.text(prompt, tier=gemini.FAST)
data = gemini.as_json(prompt, tier=gemini.SMART)
```

## UI Conventions

- Colours come from `C` in `gui/theme.py` so live re-theming applies automatically.
- Fonts come from `gui/style.py` (`hud_font`, `mono_font`, `px_font`).
- Never write `config/api_keys.json` directly; use `memory/config_manager.py`.
