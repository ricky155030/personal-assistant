<p align="center">
  <img src="assets/readme-banner.jpg" alt="Personal Assistant Banner" width="100%">
</p>

<h1 align="center">Personal Assistant</h1>

<p align="center">
  <strong>Always-On Personal AI Assistant & Multi-Agent Orchestration Hub for Your Home Server</strong><br>
  Uniting a persistent Mac mini brain, hands-free iOS Voice App, Apple Watch, HomePod, and Telegram for sub-second responses.
</p>

<p align="center">
  <a href="https://github.com/ricky155030/personal-assistant/actions/workflows/test.yml"><img src="https://img.shields.io/github/actions/workflow/status/ricky155030/personal-assistant/test.yml?branch=main&style=flat-square&label=CI" alt="CI Status"></a>
  <a href="https://github.com/ricky155030/personal-assistant/releases"><img src="https://img.shields.io/github/v/release/ricky155030/personal-assistant?style=flat-square&color=0ea5e9&label=iOS%20App" alt="Latest iOS Release"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/iOS-SwiftUI%2017%2B-F05138?style=flat-square&logo=swift&logoColor=white" alt="SwiftUI iOS 17+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-22c55e?style=flat-square" alt="License: MIT"></a>
</p>

<p align="center">
  <strong>English</strong> | <a href="README.zh-TW.md">繁體中文</a>
</p>

---

## 🌟 Core Architecture Highlights

1. **⚡ Multi-Core Persistent Brain Engine (`brain_engine.py`)**:
   - Supports persistent process pools for **Antigravity CLI (`agy_singleton.py`)**, **Claude Code CLI (`claude_singleton.py`)**, and **OMP (`omp_singleton.py`)**, keeping warm connections for millisecond-level time-to-first-token.
   - Provides Low / Med / High thinking-depth routing and a built-in **Context Guard** that automatically rotates and restarts sessions when thresholds or idle timeouts are reached.
2. **🎙️ Native Hands-Free iOS Voice Assistant (`ios/MacMiniAssistant`)**:
   - **Low-Latency Streaming Voice Chat**: Combines Apple live speech recognition, smart silence VAD segmentation, and Edge-TTS neural voices for continuous hands-free conversations while walking or driving.
   - **Keyword-Triggered Barge-in**: Instead of interrupting blindly on ambient volume, playback only stops when on-device `SFSpeechRecognizer` detects specific wake/stop phrases (`"等一下"` / `"等下"`), cleanly resetting to listening mode.
   - **Action Queue**: Collects approval/clarification cards from background agents at the top of the UI; tap an option or reply by voice to `relay` decisions straight back to the target terminal without getting buried in chat.
   - **GitHub Releases + SideStore Auto-Updates**: Checks `ios/apps.json` on startup and shows an update banner with one-tap SideStore redirect whenever a new build is available.
3. **🧑‍✈️ Cross-Project Herdr Coordinator & Auto-Verification (`scripts/herdr_coordinator.py`)**:
   - Dispatches cross-project engineering tasks to local `agy` / `omp` terminal panes, injects structured escalation rules, and attaches background supervision.
   - Automatically triggers stateless `agy -p` verification loops with failure retries upon completion, and syncs outcomes to history and idle main-brain memory.
4. **📱 Four-Channel Formatting & 1:1 Mirror Sync**:
   - **Terminal CLI**: Full technical deep-dives and code generation with no length limits.
   - **iOS Voice App**: Three voice-length modes (Standard / Detailed / Deep) paired with embedded HTML/SVG visual cards (`<widget_html>`).
   - **Apple Watch & HomePod**: Concise structured cards (under 200 chars) on Watch, zero-symbol plain spoken output on HomePod, and 1:1 mirrored sync with **Telegram Bot**.
5. **🧠 Modular Long-Term Memory & Background Supervision (`memory/` & `task_manager.py`)**:
   - Splits long-term memory into `profile.md`, `preferences.md`, `projects.md`, and `notes.md` with scheduled daily review and archiving; uses Google Calendar as the single source of truth for to-dos.
   - Decouples long-running monitors and CI tracking via `task_manager.py` and `task_supervisor.py` with heartbeat health checks and automatic restarts.
6. **🛡️ Browser Relay Real Chrome Automation**:
   - Automates a dedicated profile in real local Google Chrome across macOS, Windows, and Linux—zero browser extension dependencies and high resilience against anti-bot shields.

---

## 🏛️ System Architecture

```mermaid
flowchart LR
    subgraph Clients ["Client Devices"]
        iOS["iOS Voice App\n(Live Voice / Action Queue)"]
        AW["Apple Watch / HomePod"]
        TG["Telegram Bot"]
        CLI["Terminal CLI"]
    end

    subgraph Release ["App Distribution & Updates"]
        GH["GitHub Releases\n(.ipa + ios/apps.json)"]
        SS["SideStore"]
    end

    subgraph Core ["Host Persistent Service (FastAPI :8899)"]
        API["FastAPI + TurnQueue"]
        Fast["fast_intent Fast Path"]
        Brain["3-Engine Persistent Brain\n(AGY / Claude / OMP)"]
        Herdr["Herdr Coordinator\n(Dispatch / Verify / Action Queue)"]
        TM["TaskManager + Supervisor"]
        Mem["memory/ Modular Memory"]
    end

    subgraph Skills ["Pluggable Skills (.agents/skills/)"]
        BR["browser-relay"]
        CP["coupang-tracker"]
        FB["fb-group-monitor"]
        GSuite["Calendar / Sheets / Gmail"]
        HA["home-assistant / location"]
        Life["shopping-list / bill-auditor / baby-supplies"]
    end

    iOS <-->|Tailscale| API
    AW -->|Tailscale| API
    TG <--> API
    CLI --> Brain
    GH --> SS --> iOS
    iOS -.->|Check Updates| GH

    API --> Fast
    API --> Brain
    Brain <--> Mem
    Brain --> Herdr
    Brain --> TM
    Brain --> Skills
    TM --> Skills
```

---

## 📦 Modular Skills Library (`skills/` ➔ `.agents/skills/`)

Skills live in `skills/` and are dynamically mounted into `.agents/skills/` via relative symlinks only when enabled—keeping prompt token usage low and intent routing accurate.

| Skill Module | Category | Default | Core Capabilities |
| :--- | :--- | :--- | :--- |
| **`setup-wizard`** | Core | 🔒 **Required** | Interactive & conversational setup wizard for identity, tokens, skill toggles, and dependency checks |
| **`browser-relay`** | Core | 🔒 **Required** | Controls real local Chrome for DOM inspection, form filling, clicking, and batch actions |
| **`google-calendar`** | Productivity | 🟢 **Enabled** | Queries and creates Google Calendar events in a unified To-Do calendar |
| **`google-sheets`** | Productivity | 🟢 **Enabled** | Reads/writes Google Sheets with dynamic header alignment search and batch appends |
| **`gmail`** | Productivity | 🟢 **Enabled** | Searches and summarizes emails safely via Google Workspace CLI |
| **`shopping-list`** | Productivity | 🟢 **Enabled** | General shopping list manager with context categories, batch add, and quick check-off |
| **`ios-app-release`** | Dev | ⚪ *Optional* | Semantic version bumping, `.ipa` packaging, `ios/apps.json` updates, and GitHub Releases |
| **`home-assistant`** | IoT | ⚪ *Optional* | Controls and queries Home Assistant smart home devices and climate sensors |
| **`current-location`** | Utility | ⚪ *Optional* | Reverse-geocodes GPS coordinates into neighborhood and nearby landmarks |
| **`bill-auditor`** | Finance | ⚪ *Optional* | Local decryption & auditing of credit card PDF statements, Google Sheets sync, and subscription radar |
| **`personal-briefing`** | Productivity | ⚪ *Optional* | Morning personal briefing summarizing calendar to-dos and project progress |
| **`imessage`** | Messaging | ⚪ *Optional* | Sends messages via native macOS iMessage with strict allowlist protection |
| **`coupang-tracker`** | E-Commerce | ⚪ *Optional* | Dual-track Coupang price monitoring (cart direct + site-wide comparison) with drop alerts |
| **`fb-group-monitor`** | Social | ⚪ *Optional* | Periodically checks Facebook Group posts and filters notifications via LLM semantic rules |
| **`shopee-seller`** | E-Commerce | ⚪ *Optional* | Image-based product recognition, SEO listing copy generation, and batch upload workflow |
| **`baby-supplies`** | Lifestyle | ⚪ *Optional* | Baby & maternity supply inventory tracking with photo archiving and spreadsheet lookup |

```bash
# List skills and enabled status / run dependency doctor
python3 setup.py skills list
python3 setup.py skills doctor

# Enable or disable specific skills
python3 setup.py skills enable ios-app-release home-assistant
python3 setup.py skills disable coupang-tracker
```

---

## 🚀 Quick Start

### 1. System & Requirements
- **Operating Systems**: Cross-platform native support for **macOS** (Apple Silicon / Intel), **Windows 10/11**, and **Linux**.
- **Dependencies**:
  - Python 3.11+ ([uv](https://github.com/astral-sh/uv) recommended)
  - [Google Chrome](https://www.google.com/chrome/) (for Browser Relay real-browser automation)
  - Antigravity CLI (`agy`) / Claude Code CLI (`claude`) / OMP (`omp`)
  - [Tailscale](https://tailscale.com/) (for encrypted mobile and wearable connectivity)

### 2. Installation & Setup
```bash
# Clone the repository
git clone https://github.com/ricky155030/personal-assistant.git
cd personal-assistant

# Create a virtual environment and install dependencies
uv venv
source .venv/bin/activate   # Windows: .venv\Scripts\Activate.ps1
uv pip install -e .

# Launch the interactive setup wizard (identity, tokens, Tailscale, and secrets)
python3 setup.py
```

### 3. Start the Daemon Service
```bash
# Start in the foreground (recommended for development/debugging)
./start.sh                  # Windows: .\start.ps1

# Or run multiple isolated instances with a custom env file (e.g., testing Claude brain)
ENV_FILE=.env.test ./start.sh
```
> For auto-start on macOS boot via `launchd`, see `scripts/com.user.personal-assistant.plist.example`.

---

## 📱 iOS App Installation & Release (SideStore + GitHub Releases)

1. **Subscribe to the SideStore Source on iPhone**:
   Add the raw URL of `ios/apps.json` from this repository to SideStore Sources to download and install `MacMiniAssistant.ipa` directly from GitHub Releases.
2. **Semantic Bump & One-Command Release**:
   ```bash
   # Local preflight build check only (no release published)
   ./package_ios.sh --local-only "Local build verification"

   # Bump version (patch / minor / major), increment Build, update ios/apps.json, and publish GitHub Release
   ./package_ios.sh --bump patch "Fix barge-in UX and update checker"
   ```

---

## ⌚ Apple Watch Shortcuts Setup

Create a voice shortcut in Apple **Shortcuts** on iPhone and bind it to the Apple Watch Action Button:
1. **Dictate Text**: Set language to your preferred locale and stop listening `After Pause`.
2. **Get Contents of URL**: `POST` to `http://<YOUR_TAILSCALE_DOMAIN>:8899/api/chat` with header `X-Agent-Key` and JSON body `{"query": "<Dictated Text>"}`.
3. **Get Dictionary Value**: Extract the `reply` field from the JSON response and pass it to `Show Result`.

---

## 🛠️ Maintenance & Development Commands

```bash
# Run full cross-platform test suite
uv run pytest

# Inspect or terminate background tasks (TaskManager)
python3 task_manager.py list
python3 task_manager.py kill <task_id>

# Manually trigger memory review and archiving
python3 memory_scheduler.py --once

# Check GitHub Actions CI status
gh run list -L 3
```

---

## 📄 License

[MIT License](LICENSE)
