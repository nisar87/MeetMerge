# MeetMerge: Requirements

Version 1.0, 25 December 2026

## 1. Purpose

A single Windows desktop application that records any meeting from the PC's own audio, turns it into an accurate transcript with speaker labels, stores everything locally, and lets an AI assistant (Claude or ChatGPT) read the meetings to write summaries, requirements lists and action items, and pass them on to other applications.

The owner's three firm goals:

1. **Free to run.** No paid service is required for any core function.
2. **Recording is fully reliable.** A meeting is never lost.
3. **Generic.** Nothing about the AI assistant, the transcription engine or the machine is hardcoded. Everything is chosen in settings.

## 2. Typical use

1. The user joins a meeting in any app (Zoom, Teams, Meet, WhatsApp, a browser, a phone call on speaker).
2. They press Start in the tray. The app records what they hear and what they say.
3. They press Stop. The app transcribes the audio with the configured engine and labels the speakers.
4. They open Claude or ChatGPT and ask for a summary. The assistant reads the meeting through the app's connector, writes the summary, and saves it back into the app.
5. Optionally, the assistant sends the result on to email, Notion, Jira and so on, using its own connectors.

## 3. Scope

**In scope:** Windows 10/11 desktop app; recording; transcription; speaker labels; local storage; meeting library window; connector for AI assistants; export; settings.

**Out of scope for version 1:** live transcription during the meeting; mobile app; cloud sync; joining meetings as a bot; identifying speakers by real name automatically; video recording.

## 4. Functional requirements

Priority: **M** = must have in version 1, **S** = should have, **L** = later.

### 4.1 Recording

| ID | Pri | Requirement |
|---|---|---|
| REC-1 | M | Record the system output audio (what plays in the headphones or speakers) using Windows loopback capture. No virtual audio driver or extra hardware. |
| REC-2 | M | Record the microphone at the same time, as a separate stream. |
| REC-3 | M | The two streams stay time-aligned for the whole meeting, including when the system audio is silent (Windows sends no data during silence; the gap must be filled so the timeline stays correct). |
| REC-4 | M | Audio is written to disk continuously. If the app or PC crashes, at most 5 seconds of audio are lost. |
| REC-5 | M | On the next start, an interrupted recording is detected and recovered into a normal meeting automatically. |
| REC-6 | M | If the output device or microphone changes or disconnects mid-meeting (headphones unplugged, Bluetooth drops), recording continues on the new default device and the event is logged in the meeting. |
| REC-7 | M | Start, Stop and Pause from the tray icon and from the main window. The tray icon clearly shows "recording". |
| REC-8 | M | The user can choose the output device and microphone in settings; the default is "follow Windows default". |
| REC-9 | M | While recording, the app shows live level meters for both streams and warns if either stream has been silent for a configurable time (default 60 seconds), so a wrong device is noticed at once. |
| REC-10 | M | Before recording starts the app checks free disk space and warns below a configurable limit. While recording it stops safely and keeps the file if the disk is nearly full. |
| REC-11 | S | Global hotkey for Start/Stop, configurable. |
| REC-12 | S | Optional consent reminder when pressing Start, and a "consent given" tick stored with the meeting. |
| REC-13 | M | The original audio is kept after transcription until the user deletes it. A retention setting (keep forever / delete audio after N days) is available; default is keep forever. |
| REC-14 | M | The PC is kept awake while a recording is in progress. |
| REC-15 | L | Auto-start when a known meeting app begins using the microphone. |

### 4.2 Transcription

| ID | Pri | Requirement |
|---|---|---|
| TR-1 | M | Transcription runs after the meeting ends. It is a background job; the user can keep working or start another recording. |
| TR-2 | M | The engine is a setting, not code. Version 1 ships two engines: **Local PC** and **Remote GPU job**. Adding another engine means adding one module that implements the same interface. |
| TR-3 | M | **Local PC engine:** Whisper on this machine. The model size, device (auto / CPU / GPU), precision and language are all settings. |
| TR-4 | M | **Remote GPU job engine:** uploads the audio to a remote GPU machine, runs the job there, downloads the result. The command used to launch the job is a template in settings. A ready-made preset for "Google Colab L4 via gpu-job" is included. The GPU type, time limit and model are settings. |
| TR-5 | M | A default engine and a fallback order are configurable (for example: remote first, local if the remote is not available). |
| TR-6 | M | Each meeting can be marked **Private**. A private meeting is only ever processed on the local PC, whatever the default engine is. Before the first upload of any meeting to a remote engine, the app tells the user plainly that the audio will leave the PC. |
| TR-7 | M | No password, API key or token is ever uploaded to a remote GPU job. The remote job must work with models that download without credentials. |
| TR-8 | M | Only one remote job runs at a time. Other meetings wait in a queue. |
| TR-9 | M | If a job fails or no remote GPU is free, the meeting stays in the queue with a clear status and reason. Retries are limited and spaced out (configurable; default 3 tries, 30 minutes apart), then the job waits for the user or falls back as configured. The audio is never touched by a failure. |
| TR-10 | M | The transcript has a start time, end time, speaker and text for every segment. Word-level timestamps are stored when the engine gives them. |
| TR-11 | M | Language is a setting: auto-detect, or a fixed language. Mixed-language meetings must not crash the job. |
| TR-12 | M | A meeting can be re-transcribed with a different engine or model at any time. The previous transcript is kept until the new one succeeds. |
| TR-13 | S | A custom vocabulary list (names, product terms) is passed to the engine to improve accuracy. |
| TR-14 | S | Third engine: any OpenAI-compatible speech API (URL, key and model in settings). Covers Groq, OpenAI and self-hosted servers. |
| TR-15 | M | Job progress and the engine used are visible in the meeting list. |

### 4.3 Speakers

| ID | Pri | Requirement |
|---|---|---|
| SP-1 | M | Everything from the microphone stream is labelled as the user ("Me"; the name is a setting). |
| SP-2 | M | Voices in the system audio stream are separated into "Speaker 1", "Speaker 2" and so on. |
| SP-3 | M | The user can rename a speaker in a meeting; the new name applies to all of that speaker's lines in that meeting. |
| SP-4 | M | Speaker separation can be switched off in settings; then all system audio is one speaker ("Others"). |
| SP-5 | S | The user can merge two speakers, or reassign one line to another speaker. |
| SP-6 | S | If the user is on loudspeakers (not headphones), their mic also hears the other people. The app removes these duplicate lines from the mic stream. |
| SP-7 | L | Remember a voice across meetings: the app suggests the name of a speaker the user named before, and the user confirms. Off by default. Voices stay on this PC, and the user can delete them. |

### 4.4 Storage

| ID | Pri | Requirement |
|---|---|---|
| ST-1 | M | All data lives in one local data folder chosen in settings: audio files, a SQLite database, logs. Nothing is stored anywhere else. |
| ST-2 | M | Each meeting has: title, date, duration, tags, notes, privacy flag, consent flag, status, engine used, audio files, transcript, speakers, summaries. |
| ST-3 | M | Full-text search across all transcripts and summaries. |
| ST-4 | M | The database survives a crash without corruption (write-ahead logging, transactions). |
| ST-5 | M | Deleting a meeting moves it to the recycle bin, after a confirmation. From there it can be deleted for good, with its audio, transcript and summaries. |
| ST-6 | M | Export a meeting as Markdown, plain text and JSON. |
| ST-7 | S | Export subtitles (SRT) and a Word document. |
| ST-8 | S | One-click backup of all meetings to a chosen folder, and an automatic daily backup. A backup can be opened as a data folder. |
| ST-9 | S | A deleted meeting stays in a recycle bin for 30 days and can be brought back. Assistants cannot see it. |

### 4.5 Meeting library window

| ID | Pri | Requirement |
|---|---|---|
| UI-1 | M | A list of meetings, newest first, with title, date, duration, status and a search box. |
| UI-2 | M | A meeting page showing the transcript with speaker and time on each line, and the summaries. |
| UI-3 | M | Clicking any transcript line plays the audio from that moment. Both streams play together. |
| UI-4 | M | Edit the meeting title, tags and notes. Correct the text of a transcript line. |
| UI-5 | M | A settings window covering every setting in this document. No setting requires editing a file by hand. |
| UI-6 | M | Clear status and error messages in plain language. An error always says what the user can do next. |
| UI-7 | M | The app starts in the tray and can start with Windows (setting). Closing the window does not stop a recording. |
| UI-8 | S | Light and dark theme, following Windows. |
| UI-9 | S | Keyboard access to all main actions. |

### 4.6 AI assistant connection

The app must work with **both Claude and ChatGPT**, and with other assistants, through three routes. None is hardcoded to one vendor.

| ID | Pri | Requirement |
|---|---|---|
| AI-1 | M | **MCP server, local (stdio).** For Claude Desktop, Claude Code and any other MCP client that launches a local program. |
| AI-2 | M | **MCP server, HTTP.** For ChatGPT and other clients that connect to a URL. It listens on localhost by default, on a configurable port, and requires a secret token. Exposing it to the internet (needed for ChatGPT's connectors) is the user's explicit choice, never automatic, and the settings page explains the risk. |
| AI-3 | M | MCP tools: list meetings, search meetings, get meeting details, get transcript (whole, or a time range, or one speaker), get summaries, save a summary, rename a speaker, change the title, add tags and notes. |
| AI-4 | M | The MCP server offers the summary templates as MCP prompts, so every assistant produces the same structure. |
| AI-5 | M | The settings page shows ready-to-copy setup steps for Claude Desktop, Claude Code and ChatGPT, generated for this install's paths and port. |
| AI-6 | M | **Copy for AI.** One button copies the transcript plus the summary template to the clipboard, for pasting into any assistant. This works with no setup at all and is always free. |
| AI-7 | S | **Built-in summary by API.** Optional. The user picks a provider (Anthropic, OpenAI, or any OpenAI-compatible URL including a local model), enters a key and model, and the app writes the summary itself after transcription. Off by default because it can cost money. |
| AI-8 | M | A meeting marked Private is still readable by the assistant over MCP only if the user allows it in settings ("allow AI access to private meetings", default off). |
| AI-9 | M | The MCP server can read meetings while the desktop app is running, and also when it is not. |
| AI-10 | M | API keys are stored with Windows credential storage, not in a plain file. |

### 4.7 Summaries

| ID | Pri | Requirement |
|---|---|---|
| SUM-1 | M | The default summary template produces: short overview; questions asked (who asked, what, answer if given); requirements stated (who, what, any deadline or number); important discussion (topic, main points, where it ended); decisions; action items (owner, due date); open points; a list of doubtful passages worth checking in the audio. |
| SUM-2 | M | Templates are editable text. The user can add their own (for example "client requirements", "interview notes", "stand-up"). |
| SUM-3 | M | A template includes writing-style guidance: plain, natural language, no filler, facts tied to timestamps. |
| SUM-4 | M | A meeting can hold several summaries. Each records the template, the assistant or model that wrote it, and the time. |
| SUM-5 | M | Summary items can cite a transcript time; in the app, clicking the citation jumps to that moment. |

### 4.8 Settings

| ID | Pri | Requirement |
|---|---|---|
| CFG-1 | M | All settings are stored in one human-readable file in the data folder and are editable from the settings window. |
| CFG-2 | M | Settings cover: data folder; audio devices; hotkey; user's speaker name; default engine and fallback order; local engine options; remote job command template and options; language; vocabulary; speaker separation on/off; retention; MCP HTTP port and token; AI access to private meetings; optional summary API provider; start with Windows; theme. |
| CFG-3 | M | Sensible defaults: the app works after install with no configuration, using the Local PC engine. |
| CFG-4 | M | A "Test" button for each engine and for the MCP server confirms the setup works and reports what is wrong if it does not. |

## 5. Quality requirements

| ID | Requirement |
|---|---|
| Q-1 Reliability | Recording must continue through: transcription jobs running, the window being closed, device changes, a full queue, and loss of network. A 3-hour meeting records without drift or gaps. |
| Q-2 Privacy | No data leaves the PC unless the user has chosen a remote engine, the HTTP connector or the summary API. No telemetry. |
| Q-3 Cost | Every must-have works with free tools only. |
| Q-4 Performance | Recording uses under 5% CPU and under 300 MB of memory on the target PC. The meeting list opens in under 1 second with 1,000 meetings. |
| Q-5 Accuracy | The transcript is linked to audio by timestamps so that any line can be checked. The remote engine uses the largest Whisper model by default. |
| Q-6 Portability of design | Engines, assistants and summary providers are plug-in modules behind small interfaces. Recording is Windows-specific and is isolated in one module. |
| Q-7 Maintainability | Automated tests cover storage, the queue, engines (with a fake engine), the MCP tools and recovery. Tests run without a GPU, a network or an audio device. |
| Q-8 Logs | A rotating log file in the data folder. Logs never contain transcript text or keys. |

## 6. Constraints

- Target PC: Windows 11, 16 GB RAM, NVIDIA GTX 1050 with 2 GB of GPU memory. The largest Whisper model does not fit on this GPU, so the Local PC engine defaults to CPU.
- Python 3.12, managed with `uv`. One program, one language.
- `ffmpeg` is not installed; the app must not depend on it being on the PATH.
- The remote preset uses the owner's existing `gpu-job` command through WSL. It needs relative paths without spaces, saves results in the job's output folder, and allows one job at a time with a 60-minute limit.
- The owner's standing rule: never upload passwords, API keys or customer data to the remote GPU. TR-6 and TR-7 exist to honour this.

## 7. Acceptance checks

1. Play a known audio clip through the speakers while talking into the mic; press Start and Stop. Two aligned audio streams exist and both play back correctly.
2. Kill the app in the middle of a recording. On restart the meeting appears, with at most 5 seconds missing.
3. Record 10 minutes with long silences in the system audio. The system stream's length matches the mic stream's length to within 100 ms.
4. Transcribe a test clip with the Local PC engine and with the Remote GPU job engine. Both give a transcript with timestamps and speaker labels in the same format.
5. Mark a meeting Private with the remote engine as default. It is transcribed locally and nothing is uploaded.
6. Make the remote command fail. The meeting shows a clear reason, retries as configured, then falls back; the audio is intact.
7. From Claude (stdio) list the meetings, read a transcript and save a summary. The summary appears in the app.
8. Connect to the HTTP MCP server without the token: refused. With the token: the same tools work.
9. "Copy for AI" pasted into any assistant gives a summary in the template's structure.
10. Change the engine, model, port and data folder in settings; each takes effect without code changes.
11. All automated tests pass on a machine with no GPU, no network and no audio device.

## 8. Delivery stages

1. **Recorder:** REC must-haves, storage basics, tray.
2. **Transcription:** both engines, queue, speakers.
3. **Library and connector:** meeting window, MCP server (stdio and HTTP), templates, Copy for AI, settings window.
4. **Should-haves:** as agreed after version 1 is in use.

## 9. Risks and open points

| Risk | Plan |
|---|---|
| Loopback capture behaves differently across audio drivers and Bluetooth devices. | Prove it on the target PC first, before other work depends on it. |
| Transcript accuracy on the owner's real meetings is unknown, especially for mixed languages. | Test on a real recording as soon as the recorder works; keep the model and language configurable. |
| Speaker separation without a credentialed model may be less accurate. | Choose a model that needs no token; allow separation to be turned off; allow manual fixes. |
| ChatGPT's rules for connecting to MCP servers change often and may need a public HTTPS address. | Confirm the current rules during design; keep "Copy for AI" as the route that always works. |
| A free remote GPU is not always available. | Queue, limited retries, local fallback. |
| Recording law differs by country and by company. | Consent reminder and consent flag; the user stays responsible for telling participants. |

## 10. Decisions on points raised in design

These settle questions the UI/UX designer raised. They are part of the requirements.

| # | Point | Decision |
|---|---|---|
| D-1 | TR-6: when is the "audio will leave this PC" notice shown? | Once, when the Remote GPU engine is first chosen or tested in settings. An "ask before every upload" option exists and is off by default. A job never stalls silently: if it needs an answer, its status says "Needs your OK". |
| D-2 | AI-2: is the HTTP connector on after install? | Off by default. The user turns it on. Default port 8765. |
| D-3 | AI-2: exposing the connector to the internet | The app does not create a tunnel or public address itself. The settings page explains what is needed and the risk. A single tick allows connections from beyond this PC. |
| D-4 | TR-12: hand corrections and re-transcription | Re-transcribing replaces the text and speaker names. The app warns before it starts. Keeping corrections across a re-transcription is a later feature. |
| D-5 | REC-13 / ST-5: delete audio but keep the text | Added as a must-have: "Delete audio only" keeps the transcript and summaries. |
| D-6 | Playing an old meeting during a recording | Playback is disabled while recording, with a short explanation, because the played sound would be recorded into the current meeting. |
| D-7 | Copy for AI on a very long meeting | The app shows the size before copying and warns when it is large. Splitting into parts is a later feature. |
| D-8 | Meaning of "Private" | The wording must say exactly what it does: the audio is processed only on this PC. It must also say that the text can still leave through Copy for AI, or through the connector if AI access to private meetings is switched on. |
| D-9 | REC-9: microphone silence | The system-audio silence warning is on by default. The microphone silence warning is a separate setting, off by default, since a muted listener is normal. One case is always told, once: a microphone that has given no sound at all since the start (0.3.0). |
| D-10 | Changing the data folder | The app offers "move my meetings" or "start empty", then restarts. Not allowed while recording or while a job runs. |
| D-11 | Summaries in the app | Read-only in version 1. Assistants write them; the user can delete one. |
| D-12 | Theme and style | Changed on 25 December 2026 at the owner's request: the interface follows the style of the owner's NetMerge app (dark navy, cyan and purple accents, sidebar, rounded cards, large numbers), with MeetMerge's own logo and layout. Dark is the default. |

## 11. Team

| Role | Responsibility |
|---|---|
| Supervisor | Requirements, task split, review of every deliverable, final verification. |
| Architect | Technical design, module interfaces, proof of the risky parts on the target PC. |
| UI/UX designer | Screens, flows, wording, states and errors. |
| Developer: audio | Recorder, alignment, crash recovery, devices. |
| Developer: storage and transcription | Database, queue, engines, speaker separation, remote job script. |
| Developer: connector | MCP server, templates, export, Copy for AI, optional summary API. |
| Developer: desktop UI | Tray, library window, settings, playback. |
| Tester | Automated tests, acceptance checks on the target PC. |
| Reviewer | Independent code review for bugs, data-loss paths and security. |
