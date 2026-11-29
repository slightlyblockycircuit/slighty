# Slighty 0.1.5

Inspired by MARK LVI and its successor [MARK LVII (JARVIS)](https://github.com/FatihMakes/Mark-LVII), Slighty pulls the reactor core out of the main window and puts it on the desktop.

In MARK LVII the reactor was one element inside a 130 KB dashboard: the HUD, the gauges, the chat and the core all lived in the same window. Slighty makes the core its own window. It sits in a corner as a 44 px orb, always on top, and the conversation happens around it when you hover or click. The old dashboard still exists, but it is the engine room now — it starts hidden and only comes back when a setup page or a log is actually needed.

Under the hood, Slighty fixes the parts of running a model locally that made it painful, and adds a plugin that hands coding work to OpenCode.

## What's new in 0.1.5

- **Editable model slider.** Click any of the three names under the local model slider to type your own Ollama tag, a quick-change label and whether it sees images. Saving that dialog also switches to that slot. The choices survive restarts.
- **Settings behave.** Closing a sub-page in the gear menu now closes the parent settings menu with it, instead of leaving it on screen for a moment and closing it later.
- **Play means play.** "Play a song by …", "put on some music", "watch …" now go to the media player, with sound on for songs. The model is told never to use a browser search for those requests, and there is a backstop that redirects it if it does anyway. The video window is raised while something is playing.
- **A fresh clone starts again.** The upstream `actions/` tools were missing from 0.1.0; they are back.

## The floating window

`gui/overlay.py` is the window, and `jarvis_overlay.py` is the launcher the desktop shortcut points at. It is a real top-level window — frameless, translucent, always on top, `Tool` style — so it survives minimising everything else and behaves like a Rainmeter skin rather than an app you alt-tab to.

It has three states:

- **Minimized** — a 44 px reactor with no plate or border. That is the whole window most of the time.
- **Hover** — the core grows to 88 px and four controls appear on its circle: mic, stop, quick settings, gear. When the orb is pinned to a screen edge the controls use the nearest open arc instead of hanging off-screen.
- **Expanded** — a glass panel about 30% of the screen wide and 44% tall. Live transcript, text input, a bottom row with mic / stop / settings / gear / power, and the reactor rendered in the header with its platform.

A few details that took the most work:

- **It expands toward free space.** The window measures which half of the screen the core is in and grows the other way. Near the centre it opens as a centred panel. It never teleports the core, and it never resizes beyond the usable area.
- **Click-through is a keyboard-only escape.** `Ctrl+right-click` on the core makes the window ignore input so clicks pass to whatever is underneath. A click-through window cannot receive the click that would undo that, so `core/win_mouse_hook.py` installs a low-level Windows mouse hook that watches for the same gesture over the core and restores input. The hit test uses `GetWindowRect` because Qt's geometry is DPI-virtualised and the hook reports physical pixels — on a scaled display they differ by hundreds of pixels.
- **The core is drawn, not an image.** `gui/reactor.py` projects a sphere of latitude lines with numpy and caches the front and back halves separately. In the orb state the platform is dropped and only the far-side lines are kept (`platform=False`), which is what lets a 44 px core stay readable. The same renderer feeds the ring that reacts to your microphone level and the viseme mouth shapes.
- **The transcript follows the voice.** While the assistant speaks, the current word in the glass chat is highlighted at roughly 3.1 words per second, so the text moves with the audio rather than appearing all at once.
- **Small things.** Drag it anywhere and the position is saved to `config/api_keys.json` and clamped to a screen that still exists next launch. Activity dots show mic, camera and screen use, because the main HUD is normally hidden and this is the only surface you see. Dropping a file on the overlay hands it to the assistant and opens the chat. The tray icon can show, open settings or quit. A second launch of the shortcut raises the existing window through a `QLocalServer` instead of starting a second core. The Appearance page has an opacity slider that the glass reads live.

The overlay can also host the setup and settings pages in its own glass shell, so most of the time the dashboard never needs to appear at all.

## Tuning the local path

These are the changes that made a CPU-only setup usable:

- **Ollama starts itself.** If the thinking model points at Ollama, the app makes sure the server is up before the first turn. On Windows it launches the tray app and closes its window straight away, so you get the icon and not the chat app. A headless `ollama serve` is left alone; `ollama serve` is the fallback if the tray app is missing.
- **Thinking is off on local endpoints.** `providers/llm_openai.py` sends `reasoning_effort: "none"` for loopback addresses. With qwen3 that is the difference between 11–49 seconds and under a second for the same question.
- **The slider.** The local thinking service shows three measured models — fast and dumb, best overall, smart and slow — instead of a dropdown of forty names with no hint which one is worth running. Click a name to replace it with your own model and label.
- **Warmup.** A 5,000-token system prompt plus tools takes minutes to prefill on a CPU. The app primes the cache at connect, and stamps the clock on the last user turn only so the cached prefix stays valid.
- **OpenCode bridge.** `plugins/opencode_bridger.py` turns coding requests into `opencode run` calls, discovers free models at runtime, rotates to the next one on a rate limit, and keeps every file it writes inside the projects folder.

## Requirements

- Python 3.11 or 3.12. 3.13 is untested.
- Windows 10 or 11 for the overlay. The frameless top-level window, the click-through hook and the DPI handling are Windows code. The rest of the app runs on macOS and Linux, but the floating overlay is the part that has had the least testing there.
- 16 GB of RAM if you want a local 3B-ish model. Gemini-only is fine on 8 GB.

Optional:

- [Ollama](https://ollama.com) for local thinking.
- `pip install faster-whisper` for local hearing. No ffmpeg needed.
- `pip install piper-tts` for a local neural voice. Voices are about 60 MB each and download on demand.
- [OpenCode](https://opencode.ai) for the coding bridge.

## One-click start (Windows)

Double-click `START.bat`. It does the whole first-run setup:

- finds Python 3.11, or installs it with winget if it is missing;
- installs every Python library through `setup.py`, plus `faster-whisper` and `piper-tts` for the local hearing and voice;
- asks whether to install Ollama and pull `qwen3:1.7b` for offline use;
- starts Slighty with `pythonw.exe`, so there is no console window left behind.

It is safe to run again — pip and setup skip what is already installed. On the first launch, pick a Gemini key or **NO KEY — USE A LOCAL MODEL** in the setup screen. If winget is not on the machine, install Python from python.org and run `START.bat` again.

## Install (manual)

```
git clone https://github.com/slightlyblockycircuit/slighty.git
cd slighty
python setup.py
python main.py
```

`setup.py` installs the dependencies for your OS and fetches the Playwright browsers. The heavy optional extras stay out, which is why faster-whisper and piper-tts are listed separately.

On first launch you get the setup screen. Paste a Gemini API key, or press **NO KEY — USE A LOCAL MODEL** and configure the engines afterwards. Either way, what appears after setup is the floating core, not a dashboard.

To put it on the desktop, use the shortcut action in the overlay's gear menu. It creates `JARVIS.lnk` on the Desktop and in the Start Menu, targeting `pythonw.exe jarvis_overlay.py`, so it opens without a console window.

## Running it fully local

1. Install Ollama and pull a model. `qwen3:1.7b` is what this build is tuned around: about 1.3 GB and reliable with tools.
   ```
   ollama pull qwen3:1.7b
   ```
2. `pip install faster-whisper`
3. Open the gear page, choose **MY OWN SETUP**, set hearing to `whisper@local` and thinking to the Ollama entry. Speaking can stay on `system_tts@system`, which needs no download.
4. Move the slider to the model you pulled.

The first turn after a fresh start spends a while caching the prompt on a CPU-only machine. After that a short turn is about a second on a Ryzen 5 7520U. Change the system prompt, the tool list or the model and expect one slow turn again.

qwen3 thinks before answering by default; the app turns that off for local endpoints. If you use it directly in Ollama's CLI, start the message with `/no_think` or it will take much longer.

## Coding tasks through OpenCode

```
npm install -g opencode-ai
opencode auth login
```

The plugin loads at startup; look for `Plugin loaded: opencode_bridger` in the log. Its settings are behind the plugin settings button: fast model, big model, auto-pick, projects folder. Model IDs are checked against `opencode models` before use, so a removed model does not break it. Only `opencode/*` free models are used — a paid ID in the config is replaced, not billed.

Everything the bridge writes stays under `Desktop\slight works` unless you change the folder, and the finished file or folder opens when the job finishes.

## Configuration

`config/api_keys.json` is created on first run and is not in the repository. The panel writes to it, so hand-editing is rarely needed. Useful keys:

| key | meaning |
| --- | --- |
| `assistant_name` | what it calls itself |
| `user_name` | what it calls you, empty by default |
| `reactor_core_pos` | last position of the floating core |
| `providers.mode` | `gemini` or `pipeline` |
| `providers.pipeline` | which provider fills hearing, thinking and speaking |
| `use_opencode` | send coding work to the bridge |
| `opencode_projects_dir` | where the bridge may write |
| `wake_word_enabled` | the optional "Hey Jarvis" listener |

Do not commit that file. It holds your API key.

## Known limitations

- The overlay is Windows-first. Anything that depends on the window flags, the mouse hook or the DPI workaround degrades rather than breaks elsewhere.
- Click-through needs the global hook to be installable. If the log says the guard is unavailable, the mode is one-way until you restart.
- Local models on a CPU are useful, not fast. A 1.7B model answers quickly and follows simple tool calls; 3B is noticeably better and noticeably slower.
- Small models make tool mistakes. A bigger model fixes that more reliably than a better prompt does.
- Gemini Live and the local pipeline are separate paths. Switching modes needs a restart.

## Credits

Slighty is built on [MARK LVII by FatihMakes](https://github.com/FatihMakes/Mark-LVII). The architecture, tool system, original reactor renderer and engine panel come from his project. Watch his setup video for the original experience: <https://www.youtube.com/@FatihMakes>.

What this version adds is the floating overlay, the Ollama startup, the `reasoning_effort` change and the OpenCode bridge. Those are also the pieces that could go upstream.

## Versions

`main` is the current release. Numbered branches hold the work for a version while it is being made, and every finished version gets a tag and a GitHub release, so older builds stay downloadable:

- `v0.1.5.1` — `START.bat` one-click Python + library installer and launcher
- `v0.1.5` — editable model slider, settings close fix, play requests go to the player
- `v0.1.0` — first public version, the floating reactor core

```
git clone --branch v0.1.0 https://github.com/slightlyblockycircuit/slighty.git
```

Or download the source zip from the Releases page. Tags point at a fixed commit, so they always give you that exact version.

## License

CC BY-NC 4.0, same as the original. You can use, change and share it; you cannot sell it. See [LICENSE](LICENSE), which keeps the upstream copyright notice alongside this project's.
