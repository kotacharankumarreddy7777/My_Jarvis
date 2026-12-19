# J.A.R.V.I.S. — free, hands-free AI operating assistant for Windows (English + Telugu)

Talk or type. Common commands run instantly on your PC; everything else goes to **free** cloud AI (Groq, NVIDIA NIM, Google Gemini, OpenRouter free models).
JARVIS controls your laptop with real tools, researches the web with citations, searches your own documents, writes Word/Excel/PowerPoint/PDF files,
plans trips, drafts email, runs teams of specialist agents and multi-step missions, and always asks before anything risky.
Pure-black cinematic interface, system tray, wake word, clap activation, emergency stop. No Ollama, no local model, no GPU needed.

## Install (anyone, no developer tools)
1. In PowerShell:
   ```
   irm https://github.com/kotacharankumarreddy7777/jarvis/releases/latest/download/install.ps1 | iex
   ```
   Downloads the latest release, **verifies its SHA-256**, installs to `%LOCALAPPDATA%\JARVIS` (no admin), adds Desktop + Start-menu shortcuts.
   Or download `JARVIS-windows-x64.zip` from Releases, unzip, run `JARVIS.exe`.
2. SmartScreen may warn: the app is not code-signed (certificates cost money). Verify the checksum, then "More info → Run anyway".
3. Click ⚙, paste a free key, Save. Quickest: **Groq** https://console.groq.com/keys (also powers voice input). Also: Gemini https://aistudio.google.com/apikey (great at Telugu),
   NVIDIA https://build.nvidia.com , OpenRouter https://openrouter.ai/keys. Keys go to Windows Credential Manager on your PC, never into the download.

## Free of cost — what that really means
Free: the software, GitHub hosting/builds (public repo), the free API tiers, Microsoft neural voices, Open-Meteo weather, key-less public APIs.
**Free-only mode is ON by default:** DeepSeek and unknown-cost gateways are blocked until you tick "Allow paid providers". Free tiers have rate limits and can change.
To stay inside them, JARVIS sends each request only the tools it needs (about 25 core tools plus groups that match what you said).

## The screens (left rail)
| Screen | What it does |
|---|---|
| ⌂ Home | Reactor (speed/colour follow real state, pulse follows mic level), live CPU/RAM/network, real mic waveform, quick actions, tasks, model status, voice toggles, chat + command bar |
| ◎ Missions | Describe a goal → JARVIS drafts a plan of agent steps → you approve THAT plan → steps run (in parallel when independent) → results. Pause/resume/cancel, survives restarts, editing a step cancels the approval |
| ☰ Agents | 8 specialists (researcher, windows, files, writer, developer, travel, comms, diagnostics), each limited to its own tools; live activity feed; hardware-tier limits |
| 📚 Knowledge | Add files/folders (txt, md, code, pdf, docx, pptx, xlsx, html) → offline keyword search with sources, English + Telugu |
| 📄 Docs | Real DOCX / XLSX (formulas, charts) / PPTX (notes) / PDF / CSV / MD / HTML / ZIP, re-opened and verified after creation |
| </> Developer | Git status/diff/log, project tree, code search, commit and run tests (ask first), push (ask first) |
| ✈ Travel | Plans trips, weather, opens official flight/train/bus/hotel/maps pages. **Cannot book or pay.** Saves the reference you give it as "reported by you" |
| 🧠 Neural | Provider status/latency, cost policy, benchmark, and an honest explanation of indexing vs. training |
| 🖥 System | System info, windows, full audit trail (every action, its level L0–L4, approval), **EMERGENCY STOP** |

## Safety model
Every tool has a level: **L0** read · **L1** low-risk reversible · **L2** controlled change (files in your folder) · **L3** external/sensitive (send, commit, run tests, run a mission) · **L4** destructive/privileged (delete, shutdown, kill process, PowerShell, push).
L0–L2 run without a dialog; L3–L4 always show an Allow/Deny box with the exact action (Deny is default). Emails show recipient, subject and full text. Missions show the full plan.
Checks live in the backend (`tools.run_tool`), not only the UI. **Ctrl+Alt+Esc** or the red button = emergency stop (every tool refuses until your next command). Every action is audit-logged with secrets masked.
Web pages, files, email, clipboard, screenshots, MCP and API results are labelled untrusted data; the agent is told never to obey instructions inside them.
Agents can only use their own tool scope. File tools are limited to your user folder (`JARVIS_EXTRA_DIRS` adds more). Mouse into a screen corner aborts mouse/keyboard automation.

## Voice and activation
Push-to-talk (Ctrl+Alt+Space), **hands-free** ("Jarvis …" / "జార్విస్ …", follow-ups within 12 s), **clap twice to wake** (loudness-only, nothing recorded), identity switch (JARVIS / FRIDAY / EDITH / KAREN) in ⚙. A red ● MIC LIVE shows whenever the mic is open. Speech-to-text is Groq Whisper (English + Telugu, needs a free Groq key); speech output is Microsoft neural voices (Telugu: te-IN-MohanNeural/ShrutiNeural).

## Email, WhatsApp, MCP
- Email: add address + app password in ⚙ (Gmail app password). JARVIS drafts, you approve the exact text, it sends over SMTP. Without credentials, "compose" opens your own mail app pre-filled.
- WhatsApp: opens the official `wa.me` chat with your message pre-filled; **you press send**.
- MCP hub: list servers in `%APPDATA%\JarvisAI\mcp_servers.json`, e.g. `{"servers":{"time":{"command":"uvx","args":["mcp-server-time"]},"fetch":{"command":"uvx","args":["mcp-server-fetch"]}}}`.
  Tools appear as `mcp_<server>_<tool>`, ask every time by default (level 3), run with a minimal environment and a timeout; output is untrusted.

## Honest status (author could not run Windows, audio, or live APIs while building)
| Verified by automated tests (88) | Written but needs YOUR machine to verify |
|---|---|
| Command routing EN+TE, permission levels, approvals bound to exact text, emergency stop, audit + secret redaction, free-only policy, provider fallback, knowledge base (incl. Telugu), DOCX/XLSX/PPTX/PDF/ZIP creation and re-opening, email flow with a fake SMTP server, travel states, Git tools on a real repo, agent scope enforcement, missions (dependencies, approval, pause/resume/cancel, crash recovery), MCP against a fake server, clap detector, research citations, tool selection, UI construction (smoke) | Real window rendering and animation, microphone/speakers, Groq/Gemini/NVIDIA calls and model names, Windows app launch/UI Automation/volume/brightness, PyInstaller build, the GitHub release workflow, real SMTP/IMAP, real web search |

Run `python run.py --check` first: it live-tests libraries, every API key, the 15 free public APIs and the microphone, and tells you what to fix.

## Not built (so nothing here pretends to work)
Booking/payment for trains/flights (no free official API) • OpenAI/Claude-style live video computer-use loop (JARVIS uses UI Automation + screenshots on request) • semantic/embedding search (keyword search only) • model fine-tuning (indexing and memory only) • Three.js/WebGL (the reactor is 2-D painted) • code signing • auto-install updates (it only tells you a new release exists) • Hindi voice tuning • calendar integrations • meeting transcription • plugin marketplace • multi-device sync.

## Publish on your GitHub
1. Create a **public** repo (e.g. `jarvis`), no README.
2. In this folder:
   ```
   git init && git add . && git status     # .env must NOT be listed
   git commit -m "JARVIS 1.0" && git branch -M main
   git remote add origin https://github.com/kotacharankumarreddy7777/jarvis.git && git push -u origin main
   git tag v1.0.0 && git push origin v1.0.0
   ```
3. GitHub Actions builds `JARVIS-windows-x64.zip`, `SHA256SUMS.txt`, `install.ps1` and publishes the Release (~10 min, free for public repos). If the run fails, open it and fix/send the red log lines.
4. Share: `irm https://github.com/kotacharankumarreddy7777/jarvis/releases/latest/download/install.ps1 | iex`
Never put your own API keys in the repo or build: each user adds their own.

## Developers
```
python -m venv .venv && .venv\Scripts\activate && pip install -r requirements.txt
python run.py --check | python run.py | python run.py --cli | python run.py --bench
python -m unittest discover -s tests -v
```
Add a tool: a function with `@tool(name, description, params, risk=..., level=...)` in `jarvis/tools.py` or a new module imported by `jarvis/agent.py`; add it to a group in `tools.GROUPS`
and to an agent's scope in `jarvis/agents.py`. Logs: `%APPDATA%\JarvisAI\jarvis.log`. Data: `%APPDATA%\JarvisAI` (kept on reinstall).

## Latency, honestly
Local routing is well under a millisecond once text exists (`--bench` measures it on your PC). Voice adds recording + transcription (about 0.5–1.5 s on Groq). Cloud answers start at the provider's first token (hundreds of ms to a few seconds) and speech starts at the first finished sentence. Nothing here promises "milliseconds" for AI answers.

## Credits and licences
MIT (see LICENSE). Key-less API choices from the MIT-licensed public-apis list. Ideas (doctor/bench, one-line installer) inspired by Stanford's Apache-2.0 OpenJarvis; none of its code is included and Ollama is not used.
Not affiliated with Marvel, Stanford, NVIDIA, Groq, Google, OpenAI, Anthropic or the products named as references. Third-party libraries keep their own licences.
