# Third-Party Licenses & Dependency Notices

Slighty itself is licensed under **Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)** — see [`SLIGHTY_LICENSE_CC_BY_NC_4.0.txt`](SLIGHTY_LICENSE_CC_BY_NC_4.0.txt).

To avoid redistributing third-party or copyleft binaries inside Slighty's repository or `.exe` wrappers:
- **`SLIGHTY_Setup.exe`** and **`Slighty.exe`** are compiled strictly from Slighty's own small C# bootstrap source (`launcher/SlightySetup.cs`, `launcher/SlightyLauncher.cs`). They contain **zero** bundled Python runtimes or third-party DLLs.
- All Python packages listed in `app/requirements.txt` are downloaded and installed on the end user's own system at setup time directly from PyPI.

## Key Runtime Dependencies & Their Upstream Licenses

| Component | Purpose | Upstream License | Notes |
| --- | --- | --- | --- |
| `PyQt6` | Desktop Qt UI framework | **GPL v3** (or Riverbank commercial) | Installed dynamically on user machine via `pip`; not bundled into Slighty binaries |
| `google-genai` | Gemini Live & API SDK | Apache-2.0 | Official Google SDK |
| `httpx`, `beautifulsoup4`, `requests`, `ddgs` | HTTP client & web search | BSD / MIT / MPL-2.0 | Network & parsing helpers |
| `playwright` | Web automation runtime | Apache-2.0 | Browsers downloaded separately to `%LOCALAPPDATA%\ms-playwright` |
| `numpy`, `sounddevice`, `pillow`, `opencv-python`, `mss`, `psutil` | Audio I/O, math, capture, telemetry | BSD / MIT / Apache-2.0 | Standard Python packages |
| `fastapi`, `uvicorn`, `cryptography` | Local dashboard & TLS | MIT / BSD / Apache-2.0 | Optional local dashboard |
| `yt-dlp` | Media stream lookup | Unlicense | Optional media resolution |
| `faster-whisper`, `piper-tts` *(optional local voice)* | Local STT & neural TTS | MIT (phonemizer / `espeak-ng` uses GPL v3 where present) | Installed dynamically on demand |

> This file documents upstream package licenses for transparency and attribution; consult each package's upstream distribution for full license texts.
