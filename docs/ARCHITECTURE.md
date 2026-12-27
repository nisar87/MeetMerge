# MeetMerge: Architecture

Version 1.0, 25 December 2026. Written by the architect. Source of truth for requirements: `docs/REQUIREMENTS.md` (including section 10, decisions D-1 to D-12). Screens and wording: `docs/UI-SPEC.md`.

**How to use this document.** Four developers build four groups of modules in parallel. Each developer edits only the files of their own group (section 4). The interfaces between the groups are real Python code in `src/meetmerge/contracts/`. If this document and the contracts code disagree, **the contracts code wins**. Nobody edits the contracts except through the supervisor.

Words used: **verified** means I ran it on the target PC on 25 December 2026. **Not verified** means it is designed from documentation or from reading code and still has to be tried.

---

## 1. Summary of decisions

| Topic | Decision | Why |
|---|---|---|
| Audio capture library | **PyAudioWPatch 0.2.12.9**, callback mode | Verified here: loopback and microphone capture both work at the same time. `soundcard` was not needed. |
| Silence in loopback | **Keep-alive silent playback** (main method) plus **wall-clock gap filling** (safety net) | Verified: without keep-alive Windows delivered 8.2 s of data in 120 s. With keep-alive it delivered a continuous stream. Gap filling made both files exactly the same length in every run. |
| Stored audio | Two files per meeting, **mono, 16-bit, 16 kHz** (rate is a setting). While recording: **WAV journal**, flushed every second. After stop: **FLAC**. | WAV survives a kill (verified: 0.5 s lost). FLAC is lossless, about half the size or less, and is written by `soundfile` with no ffmpeg. |
| Recorder isolation | The recorder runs in **its own process** (setting, default on) | A frozen or crashed window must not stop a recording (Q-1). |
| Local transcription | faster-whisper 1.2.1, default **`small`, CPU, int8** | Verified here: `small` runs at 0.34 x real time on this PC's CPU. The GTX 1050 cannot be used today (driver too old for CUDA 12) and has too little memory for large models. |
| Speaker separation | **sherpa-onnx 2.0.4**: pyannote-segmentation-3.0 (ONNX) + 3D-Speaker CAM++ embedding + clustering | One small pip package, no PyTorch, models download from GitHub without any token, same code runs on the PC and in the remote job. Verified here: 0.10 x real time on CPU, found the 2 voices of the test clip. |
| One pipeline file | `transcription/job_script.py` is used by the local engine **and** uploaded as the remote job | Guarantees the same result format from both engines (acceptance check 4). |
| MCP SDK | **`mcp` 2.4.1** (version 2 of the SDK). Class `MCPServer`, not `FastMCP`. | Verified: `mcp.server.fastmcp` no longer exists. A stdio server and an HTTP server with a bearer check were run and called (spike 06). |
| HTTP auth | Bearer token checked by a small ASGI wrapper in front of the SDK app | Verified: no token gives 401, right token gives 200, wrong Host header gives 421. |
| Database | SQLite, WAL, FTS5, one file | Verified: Python 3.12 on this PC has SQLite 3.42 with FTS5; the full schema runs in a test. |

---

## 2. What the spikes proved

All spikes are in `spikes/` and can be run again with `uv run python spikes/<name>.py`. They write only into `.tmp/`.

Target PC as found: Intel i7-8700K (6 cores, 12 threads), 16 GB RAM, GTX 1050, Windows 11. Default output and microphone: a wireless USB headset. Second microphone: a USB microphone. All devices run at 48 kHz, 2 channels.

| Spike | What it does | Result (all verified by running) |
|---|---|---|
| `01_list_devices.py` | Lists WASAPI devices | 4 output devices, 2 microphones, 4 loopback devices. Default loopback and default microphone found. |
| `02_capture_loopback_mic.py` | Plays a quiet tone twice, captures loopback + mic for 16 s | **Works.** Loopback: no data at all until sound played (first data after 2.2 s), then a 4.6 s hole between the tones: 4.74 s of real data in 16 s. Gap filling added 9.13 s of zeros and the file length matched the clock exactly. The tone appeared in the file about 65 ms after it was sent to the device. Microphone: continuous, 800 callbacks in 16.0 s, longest wait 23 ms. |
| same, `--keepalive` | Same, while the app plays silence to the output device | Loopback became continuous: 801 callbacks in 16.0 s, no holes, longest wait 23 ms. |
| `03_mic_levels.py` | Reads 3 s from each microphone | The headset microphone gives pure digital silence (values -1, 0, 1 only): it is muted or its boom is off. The USB microphone gives a normal noise floor. **So the default microphone on this PC is silent right now.** Capture itself works. |
| `04_drift_cpu_writer.py` (180 s, keep-alive) | Small copy of the planned pipeline: queue, mono mix, resample to 16 kHz, alignment, WAV, flush | Device clock against PC clock: **+0.4 ppm** (loopback) and **+1.9 ppm** (mic). Both files 2,880,742 frames: **0.0 ms difference**. CPU **3.7 % of one core** (0.3 % of the whole CPU). Memory **47 MB**. FLAC of the 3 minutes: 44 KB (silence) and 591 KB (mic noise). |
| same (120 s, no keep-alive, other microphone) | Loopback with real silence, mic on a different device | Loopback delivered 8.24 s of data; 111.8 s were filled; files equal length (0.0 ms difference). Mic clock -1.3 ppm. CPU 1.7 % of one core. |
| `05_imports_check.py` | Imports every key package | All import on Python 3.12.0. ctranslate2 sees **0 CUDA devices** ("CUDA driver version is insufficient", driver 496.76). Windows Credential Manager backend available. libsndfile 1.2.2 with FLAC. |
| `06_mcp_server.py`, `06_mcp_client_check.py` | Minimal MCP server, stdio and HTTP | stdio: tools and prompts listed, tool called. HTTP: 401 without token, 401 with wrong token, 200 with token, tool call works, 421 for a foreign Host header. |
| `07_whisper_diarize.py` | faster-whisper + sherpa-onnx on a 94 s two-voice clip made with Windows text-to-speech | `tiny` int8: 8.1 s (0.09 x real time). `small` int8, 4 threads, beam 5, word times: **32.2 s (0.34 x real time)**. Text correct, word times present. Diarization: 9.4 s with CAM++ (0.10 x), 11.0 s with TitaNet-small (0.12 x); both found exactly 2 speakers with correct turns. Audio was passed as a numpy array read by `soundfile`: no ffmpeg used. |
| `08_kill_recovery.py` | Writes a WAV in real time, flush every 1 s, hard-kills the process | File opened as it was: 8.00 s readable of about 8.5 s. After header repair: the same. **Lost: 0.5 s.** |
| `09_default_device_id.py` | Reads the Windows default device ids | One poll of both ids takes 6 ms. Good enough to poll once per second. |

Two things the spikes showed that shaped the design:

1. **Late data after a pause in delivery.** In spike 04 a microphone stopped delivering for about 100 ms when another stream was opened on the same headset, then delivered the missing audio in a burst. A naive "pad when behind" rule padded zeros and then was 50 ms ahead. The alignment rule in section 5.3 handles this: it pads only when a stream has delivered nothing for a while, and trims when a stream gets ahead.
2. **Starting is not instant.** The first microphone data arrived 40 to 200 ms after opening the device. Both streams therefore start on one shared clock and are padded at the front, not started at their own first sample.

**Not verified, because it cannot be done from here:** unplugging a device during recording (REC-6), Bluetooth profile switching, a 3-hour recording, real human speech in two languages, the remote job on a real GPU (I was told not to run one).

---

## 3. Process model

```
                    ┌──────────────────────────────────────────────┐
                    │ APP PROCESS  (pythonw -m meetmerge.app)│
                    │  Qt UI thread: tray, windows                  │
                    │  AppServices (glue, no Qt)                    │
                    │  JobQueue scheduler thread                    │
                    │  Repository (SQLite, 1 connection per thread) │
                    └───┬──────────────┬──────────────┬─────────────┘
          pipe (commands,│events)      │ starts       │ starts and watches
                    ┌───▼────────┐ ┌───▼──────────┐ ┌─▼───────────────────┐
                    │ RECORDER   │ │ WORKER       │ │ MCP HTTP SERVER     │
                    │ PROCESS    │ │ PROCESS      │ │ PROCESS (optional)  │
                    │ audio only │ │ one job, low │ │ uvicorn, 127.0.0.1  │
                    │ no DB      │ │ priority,    │ │ reads/writes DB     │
                    │ files only │ │ no DB        │ └─────────────────────┘
                    └────────────┘ └──────────────┘
                                                     ┌─────────────────────┐
     Claude Desktop / Claude Code start this one ──▶ │ MCP STDIO SERVER    │
     themselves, whether the app runs or not (AI-9)  │ PROCESS             │
                                                     │ reads/writes DB     │
                                                     └─────────────────────┘
```

| Process | Started by | Does | Touches the database |
|---|---|---|---|
| **App** | The user, or Windows at login | UI, glue, job scheduling. Never does audio capture or transcription itself. | Yes (main writer) |
| **Recorder** | App, when recording starts (`multiprocessing`, spawn). Stays alive between recordings for device lists and level preview. | Captures two streams, writes the journal files, sends events. | **No.** Files only. |
| **Worker** | Job queue, one per running job: `python -m meetmerge.transcription.worker <job_dir>` | Runs one engine on one meeting. Below-normal priority. For the remote engine it starts and watches the remote command. | **No.** Writes `result.json`; the queue stores it. |
| **MCP HTTP server** | App, only when the web connector is switched on: `python -m meetmerge.connector.server --http` | Serves MCP on `127.0.0.1:<port>`. | Yes |
| **MCP stdio server** | The AI client (Claude Desktop, Claude Code, Codex/ChatGPT desktop) | Serves MCP on stdin/stdout. | Yes |

Rules that make this safe:

- **Recording is never disturbed by transcription** because they are different processes, the worker has below-normal priority and a thread limit (`engine.local.cpu_threads`, default physical cores minus 2), and by default a local job is not *started* while a recording is in progress (`transcription.defer_local_while_recording`). A remote job uses almost no CPU and may run during a recording.
- **Recording does not depend on the window.** If the app process dies, the recorder process sees its pipe close, stops cleanly, and writes a complete recording. The next app start finds it and adds it (same path as crash recovery).
- **Several processes share one SQLite file.** WAL mode, `busy_timeout = 5000`, short write transactions (`BEGIN IMMEDIATE`). The app polls `Repository.data_version()` once per second; when it changes, another process wrote something (for example an assistant saved a summary) and the open views reload.
- **The job queue runs only inside the app.** When the app is closed no transcription runs. Jobs found "running" at the next start go back to "queued" with reason `app_closed`.
- **Settings are read by every process from the same file.** The MCP servers re-read `settings.toml` when its modification time changes, so "allow AI access to private meetings" takes effect at once. The app restarts the HTTP server process when port, token or exposure change.
- **One log file per process type** in `<data folder>/logs/`: `app.log`, `recorder.log`, `worker.log`, `mcp.log`. Rotating, 2 MB x 5. This avoids two processes rotating the same file. Logs contain ids, times, sizes and error text. They never contain transcript text, summaries, titles or secrets (Q-8).

---

## 4. Package layout and ownership

`src/meetmerge/` is the package. Tests mirror it under `tests/<same name>/`. **A developer edits only their own packages and their own tests.**

### Architect (frozen): `contracts/`

| File | Job |
|---|---|
| `contracts/types.py` | Shared dataclasses and enums: meetings, segments, speakers, summaries, templates, jobs, reasons, test results. |
| `contracts/settings.py` | The settings schema with every default; `SettingsStore` and `SecretStore` protocols; remote command preset. |
| `contracts/paths.py` | Data folder resolution and `AppPaths` (real code). |
| `contracts/recorder.py` | `RecorderControl`, `StartRequest`, `RecordingResult`, recorder events, `AudioSource`, `Manifest`. |
| `contracts/engines.py` | `TranscriptionEngine`, `TranscriptionRequest`, `Progress`, `EngineError`, `result.json` read/write (real code), remote job constants, `JobParams`. |
| `contracts/storage.py` | `Repository` protocol, `MeetingFilter`, `NewJob`, errors, `schema_sql()`. |
| `contracts/schema.sql` | The database schema (executable copy of section 7). |
| `contracts/jobs.py` | `JobQueueControl`, `JobChanged`. |
| `contracts/connector.py` | MCP tool list and JSON shapes, `ConnectorService`, `HttpServerHandle`, `CopyPayload`, `SetupGuide`. |

### Owner A: audio recorder and recovery — `audio/`

| File | Job |
|---|---|
| `audio/__init__.py` | Exports `create_recorder`, `find_interrupted`, `recover_folder`, `finalize_recording`, `MeetingAudio`. |
| `audio/devices.py` | Lists output and input devices with their Windows endpoint ids (pycaw) and maps an id to a PyAudioWPatch device index. Reads the current default ids. |
| `audio/wasapi.py` | `WasapiSource`: one capture stream in callback mode (loopback or microphone). The only file that imports `pyaudiowpatch`. |
| `audio/keepalive.py` | Plays silence to the output device so loopback data never stops. Also plays the test tone. |
| `audio/timeline.py` | `TimelineClock` (recorded time, pauses excluded) and `StreamAligner` (the pad/trim rule of section 5.3). Pure logic, no devices. |
| `audio/journal.py` | `JournalWriter`: WAV file with flush every N seconds; manifest and `events.jsonl` writing; WAV header repair. |
| `audio/recorder.py` | `Recorder` (implements `RecorderControl` in-process): state machine, writer thread, levels, silence warnings, disk guard, device watcher, keep-awake. |
| `audio/process.py` | `RecorderProcess` (implements `RecorderControl`, runs `Recorder` in a child process) and the child's main loop. |
| `audio/recovery.py` | `find_interrupted(audio_root)`, `recover_folder(folder)`. |
| `audio/finalize.py` | `finalize_recording(folder)`: WAV to FLAC, verify, remove WAV. |
| `audio/reader.py` | `MeetingAudio`: reads a time range of both streams (WAV or FLAC), mixed, for playback. |
| `audio/power.py` | Keeps the PC awake while recording (REC-14). |
| `audio/testing.py` | `FakeSource`, `FakeRecorder`, `make_test_recording(...)` for everybody's tests. |

### Owner B: storage, job queue, engines — `storage/`, `transcription/`

| File | Job |
|---|---|
| `storage/__init__.py` | Exports `open_repository`, `open_settings_store`, `open_secret_store`, `setup_logging`. |
| `storage/repository.py` | `SqliteRepository` (implements `Repository`). Creates the database from `schema_sql()`. |
| `storage/migrations.py` | Schema version check and future upgrades (`PRAGMA user_version`). |
| `storage/settings_store.py` | `TomlSettingsStore`: load, validate, atomic save, keep unknown keys and comments. |
| `storage/secrets.py` | `KeyringSecretStore` (Windows Credential Manager) and `FileSecretStore` (tests only). |
| `storage/logging_setup.py` | `setup_logging(paths, process_name)`: rotating file, redaction filter. |
| `storage/retention.py` | `run_retention(repo, settings)`: deletes audio older than N days (REC-13). |
| `storage/backup.py` | `daily_copy` (database only, `<home>/backups`, 14 days) and `run_backup` (everything, chosen folder) for ST-8. Section 6.5. |
| `storage/datafolder.py` | `move_home(old, new, on_progress)` and `start_empty(new)` for D-10. The database is copied last. The assistants' stdio server reads the pointer file before every use (`ConnectorState._follow_home`) and goes on in the new folder without a restart; the first change an assistant asks for after that is refused once, because meeting ids may be different. |
| `transcription/__init__.py` | Exports `create_job_queue`. |
| `transcription/voices.py` | `read_voices(audio, spans, ...)`: voice profiles of speakers, measured in a process of its own, always on this PC (SP-7). |
| `transcription/queue.py` | `JobQueue` (implements `JobQueueControl`): scheduler thread, state machine, worker processes, retries, fallback. |
| `transcription/worker.py` | Worker process entry point: loads the request, runs the engine, reports progress, writes the result. |
| `transcription/registry.py` | `get_engine(engine_id, settings, paths)`, `engine_ids()`. Adding an engine = one line here plus one module (TR-2). |
| `transcription/local_engine.py` | `LocalEngine`: calls `job_script.run(...)` in the worker; chooses device and precision; maps errors to reasons. |
| `transcription/remote_engine.py` | `RemoteJobEngine`: builds the job folder, fills the command template, runs it, reads progress lines, classifies exit codes, validates the result. |
| `transcription/job_script.py` | The self-contained pipeline (section 9). Imported locally, uploaded as `job.py` remotely. Imports nothing from `meetmerge`. |
| `transcription/models.py` | Downloads and caches Whisper and diarization models into `<data folder>/models/` (local engine only). |
| `transcription/sample.py` | Gives the path of the bundled 10-second test clip (`transcription/assets/sample.flac`). |
| `transcription/testing.py` | `FakeEngine` (instant, scripted results and failures) for everybody's tests. |

### Owner C: connector — `connector/`, `export/`

| File | Job |
|---|---|
| `connector/__init__.py` | Exports `create_connector_service`. |
| `connector/server.py` | Entry point `meetmerge-mcp`: `--stdio` (default) or `--http`. Builds the `MCPServer`. |
| `connector/tools.py` | The MCP tools of `contracts.connector.MCP_TOOLS`, written once, used by both transports. |
| `connector/prompts.py` | Registers one MCP prompt per template (AI-4). |
| `connector/http_app.py` | The ASGI app: SDK streamable-HTTP app wrapped by the token check; host/exposure settings. |
| `connector/http_process.py` | `HttpServerHandle` implementation: start, stop and watch the HTTP server child process. |
| `connector/templates.py` | Builtin template text (SUM-1, SUM-3) and `install_builtin_templates`. |
| `connector/copy_for_ai.py` | Builds the clipboard text and its size (AI-6, D-7). |
| `connector/setup_steps.py` | Builds the setup guides for Claude Desktop, Claude Code, ChatGPT, others (AI-5). |
| `connector/selftest.py` | `test_stdio`, `test_http` (CFG-4). |
| `connector/service.py` | `ConnectorServiceImpl`: the one object the UI talks to. |
| `connector/summary_api.py` | Later (AI-7). Not built in version 1; file reserved. |
| `export/markdown.py`, `export/text.py`, `export/json_export.py` | ST-6. |
| `export/render.py` | Shared helpers: time formatting `H:MM:SS`, transcript line layout (also used by the MCP tools and Copy for AI). |

### Owner D: desktop UI and wiring — `ui/`, `app/`

| File | Job |
|---|---|
| `app/main.py` | Entry point `meetmerge`: single-instance check, logging, builds everything, starts Qt. |
| `app/services.py` | `AppServices` (no Qt): start/stop/pause a meeting, recovery at start-up, finalize, auto-enqueue, retention sweep, data-folder change. Section 6.5. |
| `app/voices.py` | `Voices` (SP-7): saves the voice of a speaker the user named, compares unnamed speakers with the saved voices. Section 6.5. |
| `app/bridge.py` | Qt objects that turn recorder events, job events and database changes into Qt signals (queued to the UI thread). |
| `app/autostart.py` | "Start with Windows": HKCU Run entry (UI-7). |
| `ui/tray.py` | Tray icon and menu (3.1 of the UI spec). |
| `ui/recording_panel.py`, `ui/level_meter.py` | Recording panel and meters. |
| `ui/main_window.py`, `ui/meeting_list.py` | Library window, list with delegate, search, filters. |
| `ui/meeting_page.py`, `ui/transcript_view.py`, `ui/summaries_view.py` | Meeting page. |
| `ui/playback.py` | `AudioPlayer`: plays `MeetingAudio` through `QAudioSink`; disabled while recording (D-6). |
| `ui/jobs_window.py` | Transcription jobs window. |
| `ui/settings/` | One file per settings page: `general.py`, `audio.py`, `transcription.py`, `assistants.py`, `templates.py`, `storage.py`, `about.py`, and `window.py`. |
| `ui/dialogs.py` | Confirmations and notices (3.10 to 3.17 of the UI spec). |
| `ui/theme.py`, `ui/widgets.py`, `ui/texts.py` | Tokens and stylesheet; shared widgets (`Banner`, `StatusBadge`, `CopyField`, `TestRow`); all UI strings by id. |

### Who calls whom

```
ui, app (D) ──▶ contracts ◀── audio (A)
     │              ▲  ▲
     │              │  └────── storage, transcription (B)
     │              └───────── connector, export (C)
     └──▶ the factory functions below, and nothing else from other owners
```

The only functions an owner may call in another owner's package are these. Their signatures are fixed.

```python
# Owner A — meetmerge.audio
def create_recorder(isolate: bool = True) -> RecorderControl: ...
def find_interrupted(audio_root: Path) -> list[Path]: ...            # folders whose manifest says 'recording' and whose recorder is not alive
def recover_folder(folder: Path) -> RecordingResult | None: ...      # None = nothing usable in it
def finalize_recording(folder: Path) -> RecordingResult: ...         # WAV -> FLAC; safe to call twice
class MeetingAudio:                                                  # playback and export
    def __init__(self, folder: Path) -> None: ...
    sample_rate: int
    duration_ms: int
    has_system: bool
    has_mic: bool
    def read(self, start_ms: int, frames: int) -> "numpy.ndarray": ...  # int16, shape (n,), both streams mixed; shorter at the end
    def close(self) -> None: ...
# meetmerge.audio.testing
class FakeRecorder(RecorderControl): ...                             # scripted events, writes a tiny real recording on stop()
def make_test_recording(folder: Path, seconds: float = 3.0, *, final: bool = True, speech: bool = False) -> RecordingResult: ...

# Owner B — meetmerge.storage
def open_repository(paths: AppPaths) -> Repository: ...              # creates the database if missing
def open_settings_store(paths: AppPaths) -> SettingsStore: ...
def open_secret_store(paths: AppPaths) -> SecretStore: ...
def setup_logging(paths: AppPaths, process_name: str) -> None: ...   # 'app' | 'recorder' | 'worker' | 'mcp'
# meetmerge.storage.retention / datafolder
def run_retention(repo: Repository, settings: Settings) -> int: ...  # number of meetings whose audio was deleted
def move_home(old: Path, new: Path, on_progress: Callable[[int, int], None]) -> None: ...  # copy, verify, write pointer; old folder is left in place
def start_empty(new: Path) -> None: ...
# meetmerge.transcription
def create_job_queue(paths: AppPaths, repo: Repository, settings_store: SettingsStore) -> JobQueueControl: ...
# meetmerge.transcription.testing
class FakeEngine(TranscriptionEngine): ...
def use_fake_engines(monkeypatch, *, local: FakeEngine | None = None, remote: FakeEngine | None = None) -> None: ...

# Owner C — meetmerge.connector
def create_connector_service(paths: AppPaths, repo: Repository, settings_store: SettingsStore, secrets: SecretStore) -> ConnectorService: ...
```

Console commands (in `pyproject.toml`): `meetmerge` and `meetmerge-gui` call `meetmerge.app.main:main`; `meetmerge-mcp` calls `meetmerge.connector.server:main`.

---

## 5. Audio design (owner A)

### 5.1 Data flow

```
WASAPI loopback ─callback─▶ queue ─┐                       ┌─▶ system.wav (journal)
                                    ├─▶ WRITER THREAD ──────┤
WASAPI microphone ─callback─▶ queue ┘  every 100 ms:        └─▶ mic.wav (journal)
                                       mono mix, resample,      events.jsonl, manifest.json
keep-alive: silence ──▶ output device  align, write, levels  ─▶ events to the app
```

- The PortAudio callbacks do nothing except put `(bytes, frame_count, arrival_time)` on a queue. They never block, never touch files.
- One writer thread per recording wakes every 100 ms. For each stream it: takes everything from the queue, mixes the channels to mono, resamples to the stored rate with `soxr.ResampleStream` (streaming, quality "HQ"), applies the alignment rule, appends to the WAV, updates levels. Every `flush_seconds` (default 1.0) it flushes both files (`SoundFile.flush()`, which also updates the WAV header) and every 5 flushes it calls `os.fsync`.
- Levels are sent 10 times per second: peak and RMS in dBFS for both streams.

### 5.2 Silence in the loopback stream (REC-3)

Windows sends no loopback packets when nothing is playing (verified). Two mechanisms, both always on:

1. **Keep-alive (setting `recording.keepalive_silence`, default on).** While recording, the app plays digital silence to the same output device. Windows then delivers loopback packets all the time (verified: 801 callbacks in 16 s instead of 237). The user hears nothing. The keep-alive stream follows the output device when it changes.
2. **Wall-clock gap filling.** Independent of keep-alive: if a stream delivers nothing, the writer inserts zeros so the file keeps up with the clock. This covers a failed keep-alive, a device that vanished, and the time before the first packet.

### 5.3 The alignment rule (REC-3, Q-1)

One `TimelineClock` per recording: `now_ms()` = monotonic time since the start, minus all paused time. The **expected** number of frames in each file is `now_ms * rate / 1000`. For each stream, each writer tick, after the queue has been emptied:

```
deficit = expected_frames - frames_written            # positive: file is behind the clock

if deficit > tolerance and the stream delivered nothing for at least 300 ms:
    write (deficit - tolerance/2) zero frames          # real gap: fill it, leave room for data on its way
    log event 'gap_filled' if the gap is longer than 1 s (one event per gap, written when the gap ends)
elif deficit < -tolerance:
    drop the newest (-deficit - tolerance/2) frames of this tick   # stream ran ahead (late burst or clock drift)
    log event 'drift_trim'
```

`tolerance` = `recording.align_tolerance_ms` (default 100 ms). At **stop** and at **pause** both streams are padded or cut to exactly the same frame count, so **the two files always have the same length** (verified in every spike run: 0.0 ms difference). Inside a meeting each stream stays within the tolerance of the clock, so a line of the transcript is never more than about 0.1 s away from its true time.

Drift: measured device clocks differ from the PC clock by under 2 ppm here, which is 20 ms in 3 hours, inside the tolerance. A bad device with 50 ppm would get one small correction about every 30 minutes, logged as an event.

### 5.4 Files of one meeting

`<data folder>/audio/<YYYY>/<uid>/` where `uid` is `YYYYMMDD-HHMMSS-<6 hex>` (local time at start).

| File | While recording | After stop | After finalize |
|---|---|---|---|
| `system.wav`, `mic.wav` | growing, PCM 16-bit mono at `recording.sample_rate` | complete | deleted |
| `system.flac`, `mic.flac` | - | - | lossless copy of the WAV, verified |
| `manifest.json` | `state: "recording"`, pid, start time, rate, device names | `state: "stopped"`, frames, duration, peaks, stop reason | `state: "final"` |
| `events.jsonl` | one JSON line per event, flushed at once | complete | kept |

Sizes: the journal uses 115 MB per hour per stream (230 MB per hour together). FLAC measured here: digital silence about 1 MB per hour, microphone noise about 12 MB per hour, dense speech about 48 MB per hour. A 3-hour meeting is at most about 300 MB as FLAC, usually much less.

Why 16 kHz mono: it is exactly what Whisper and the speaker models use, it is enough for clear speech playback, and it keeps uploads small. The rate is a setting (16000, 24000 or 48000); the pipeline resamples to 16 kHz itself when needed.

If there is no microphone at all, recording still works: `mic.wav` is written as zeros, `had_device` is false, and the transcription skips that stream. The same for a stream whose peak is below -90 dBFS for the whole meeting.

### 5.5 Crash safety (REC-4) and recovery (REC-5)

- Data reaches the operating system at least every `flush_seconds` (1 s). A killed process therefore loses at most about 1 s plus the 100 ms writer tick (verified: 0.5 s lost on a hard kill). `os.fsync` every 5 s limits the loss on a power cut to about 5 s. **REC-4 is met for an app crash and, with the fsync, for a PC crash on a normal disk.**
- The WAV header is refreshed at every flush. If it is stale after a crash, recovery repairs it from the file size (verified).

Recovery, at every app start, in `AppServices.recover_interrupted()`:

1. `audio.find_interrupted(paths.audio_root)` returns folders whose manifest says `recording` and whose recorder pid is not running.
2. `audio.recover_folder(folder)`: repair both WAV headers from the file sizes; cut each file to whole frames; pad the shorter file with zeros to the length of the longer (they can differ by at most one flush interval); read `events.jsonl` and ignore a broken last line; compute peaks; rewrite the manifest (`state: "stopped"`, `was_recovered: true`, `stop_reason: "recovered"`); return a `RecordingResult`.
3. The app finds the meeting row by uid (creates one if it is missing), calls `repo.finish_recording`, then finalize, then queues transcription. The meeting appears as a normal meeting with the "recovered" mark, and the user sees the recovery notice (UI spec 3.10).
4. A meeting row in state `recording` with no usable folder gets `repo.mark_audio_missing`.
5. A meeting in state `saving` (crash during FLAC conversion) simply gets finalize again; finalize is safe to repeat.

Finalize (`audio.finalize_recording`): encode each WAV to `<name>.flac.part`, read the FLAC back and compare the frame count with the WAV, rename to `.flac`, delete the WAV, set the manifest to `final`. If anything fails the WAV stays and the meeting is still usable. Finalize runs in a background thread of the app after stop (measured: 0.1 s for 3 minutes of audio, so about 6 s for 3 hours).

### 5.6 Device changes (REC-6) — not verified on hardware

The writer thread checks once per second:

- If the stream follows the Windows default: has the default endpoint id changed? (6 ms per check, verified.)
- Is the PortAudio stream still active, and did it deliver data in the last 2 s? (For the system stream this test is only valid while keep-alive runs.)

On a change or a dead stream: close the source, create a **new** PyAudio instance (PortAudio only sees new devices after a re-initialisation), open the new default device, create a new resampler for its rate, restart keep-alive on the new output. The time in between is filled with zeros by the alignment rule. An event `device_changed` (old name, new name, time) is written to `events.jsonl` and sent to the app. If no device can be opened, the stream records zeros and tries again every 2 s; an event `stream_lost` is logged. A fixed device chosen in settings that disappears is replaced by the Windows default, as REC-6 says.

### 5.7 Other recorder behaviour

| Topic | Behaviour |
|---|---|
| Pause (REC-7) | Both streams are padded to the same frame, the clock stops, nothing is written. Resume continues the same files. Events `paused` / `resumed`. The capture streams stay open so resume is instant. |
| Silence warning (REC-9, D-9) | Per stream, if enabled: peak below `silence_threshold_db` for `silence_warn_seconds` sends `SilenceWarning(active=True)`; the first sound sends `active=False`. With the microphone warning off, one case is still sent, once: a microphone that has given no sound at all since the start. A stream without any sound in the whole recording gives the event `silent_stream`; the meeting page shows it. |
| Another device for calls | Windows has a second default device for calls. When a stream follows the Windows default and the call device is another one, `CallDevice` is sent (banner and one tray message). A device chosen in the settings is not questioned. |
| Sleep | When nothing ran and no audio arrived for 10 s or more, the PC was asleep. That time is left out of both files, the clock goes on where it stood, event `slept` (seconds) is logged and `PcSlept` is sent. A slow disk alone is not taken for sleep, because audio keeps arriving. |
| Disk (REC-10) | Before start: the app compares free space with `storage.disk_warn_gb` and warns (owner D). The recorder refuses to start below `disk_stop_mb`. While recording it checks every 10 s; below the limit it stops safely (`stop_reason: "disk_full"`), keeps the files and sends `DiskLow(will_stop=True)`. |
| Keep awake (REC-14) | `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` on the writer thread while recording; cleared at stop. The display may still switch off. |
| Forgotten recording | Stops by itself after `recording.max_hours` (default 12). |
| Preview | `start_preview()` opens the devices and sends `Levels` without writing files (Settings > Audio). |
| Playback while recording (D-6) | Owner D disables playback while the recorder state is not `idle`. |

### 5.8 Recorder process protocol

`RecorderProcess` starts the child with `multiprocessing.get_context("spawn")` and a duplex `Pipe`. Messages are small pickled tuples: commands `("start", StartRequest)`, `("pause",)`, `("resume",)`, `("stop",)`, `("preview", sys_id, mic_id)`, `("stop_preview",)`, `("devices",)`, `("tone", id, seconds)`, `("close",)`; replies `("ok", value)` or `("error", code, message)`; events `("event", RecorderEvent)`. A listener thread in the app reads the pipe and calls the subscribers. If the pipe closes (app died), the child stops any recording cleanly and exits. If the child dies, `RecorderProcess` sends `RecorderProblem(PROCESS_DIED, fatal=True)`, runs `recover_folder` on the open meeting, and sends `RecordingStopped` with the recovered result.

---

## 6. Interfaces

The exact signatures are in `src/meetmerge/contracts/`. This section explains them and adds the rules that code cannot show.

### 6.1 Recorder (`contracts/recorder.py`)

```python
class RecorderControl(Protocol):
    def state(self) -> RecorderState                      # idle | starting | recording | paused | stopping
    def subscribe(self, listener: Callable[[RecorderEvent], None]) -> Callable[[], None]
    def list_devices(self) -> DeviceList
    def start(self, request: StartRequest) -> None        # raises RecorderError(code, message)
    def pause(self) -> None
    def resume(self) -> None
    def stop(self) -> RecordingResult
    def start_preview(self, system_device_id: str = "", mic_device_id: str = "") -> None
    def stop_preview(self) -> None
    def play_test_tone(self, device_id: str = "", seconds: float = 2.0) -> None
    def close(self) -> None
```

Events (`RecorderEvent` is the union of these frozen dataclasses):

| Event | Fields | When |
|---|---|---|
| `StateChanged` | `state, meeting_uid, elapsed_ms` | Every state change. |
| `Levels` | `system_peak_db, system_rms_db, mic_peak_db, mic_rms_db, elapsed_ms` | 10 per second while recording or previewing. |
| `SilenceWarning` | `stream, active, silent_seconds` | A stream became silent for too long, or sound came back. |
| `DeviceChanged` | `stream, old_name, new_name, t_ms` | Device replaced during recording. |
| `DiskLow` | `free_bytes, will_stop` | Disk nearly full. |
| `RecorderProblem` | `code, message, fatal` | A problem. `fatal` means the recorder is idle again. |
| `RecordingStopped` | `result: RecordingResult` | Once after every recording, however it ended. |

`RecordingResult`: `meeting_uid, folder, started_at, sample_rate, duration_ms, streams (system, mic: path, frames, peak_db, had_device), events, stop_reason, was_recovered, is_final`.

Events arrive on a recorder thread. The UI must forward them with a queued Qt signal (`app/bridge.py`).

### 6.2 Transcription engines (`contracts/engines.py`)

```python
class TranscriptionEngine(Protocol):
    id: str                 # 'local' | 'remote' | later 'speech_api'
    is_remote: bool
    def model_name(self) -> str
    def transcribe(self, request: TranscriptionRequest, on_progress: Callable[[Progress], None],
                   is_cancelled: Callable[[], bool]) -> TranscriptResult      # raises EngineError(reason, detail)
    def self_test(self, sample_audio: Path, work_dir: Path, on_progress: Callable[[Progress], None]) -> TestResult
```

`TranscriptionRequest`: `job_id, meeting_uid, system_audio, mic_audio, duration_ms, work_dir, models_dir, model, language, diarize, max_speakers, vocabulary, options`.

**Result format** (`TranscriptResult`, stored as `result.json`; the same for every engine):

```json
{
  "schema_version": 1,
  "engine": "remote",
  "model": "large-v3",
  "language": "en",
  "duration_ms": 3605000,
  "diarized": true,
  "speakers": ["me", "S1", "S2"],
  "segments": [
    {"start_ms": 1200, "end_ms": 4800, "speaker": "S1", "stream": "system",
     "text": "Good morning everyone.",
     "words": [{"start_ms": 1200, "end_ms": 1500, "text": "Good", "prob": 0.98}]},
    {"start_ms": 5100, "end_ms": 6000, "speaker": "me", "stream": "mic", "text": "Morning.", "words": []}
  ],
  "stats": {"device": "cuda", "compute_type": "float16", "seconds": 212.4, "gpu": "L4"}
}
```

Rules: segments are sorted by `start_ms`; `speaker` is `me` for every microphone segment (SP-1), `S1`, `S2`, ... for separated system speakers numbered by first appearance (SP-2), or `others` when separation is off (SP-4); `words` may be empty (TR-10); text is trimmed. `result_from_json` checks all of this and raises `ValueError` on anything wrong, which becomes reason `bad_result`.

### 6.3 Storage (`contracts/storage.py`)

`Repository` is the only way to the database. Method groups: meetings (`create_meeting`, `finish_recording`, `set_audio_final`, `mark_audio_missing`, `get_meeting`, `get_meeting_by_uid`, `list_meetings`, `count_meetings`, `update_meeting`, `delete_meeting`, `delete_audio`, `meetings_for_retention`, `unfinished_recordings`, `list_tags`), transcript (`save_transcript`, `get_transcript_info`, `get_segments`, `update_segment_text`, `list_speakers`, `rename_speaker`), summaries and templates (`add_summary`, `list_summaries`, `delete_summary`, `list_templates`, `get_template`, `save_template`, `delete_template`, `reset_builtin_templates`), `search`, jobs (`create_job`, `get_job`, `list_jobs`, `update_job`), state (`get_state`, `set_state`), `add_events`, `data_version`, `stats`, `close`.

How `MeetingRow.status` is computed (the repository does this in SQL, nobody else):

| Condition, checked in this order | Status |
|---|---|
| `rec_state = 'recording'` | `recording` |
| `rec_state = 'saving'` | `saving` |
| has current transcript | `ready` (and `active_job` is set if a redo is under way) |
| newest job is `queued` / `needs_ok` / `running` / `retry_wait` / `failed` | the same word |
| otherwise | `not_transcribed` |

### 6.4 Job queue (`contracts/jobs.py`)

`JobQueueControl`: `start`, `shutdown`, `subscribe`, `enqueue`, `approve_upload`, `retry_now`, `use_local`, `cancel`, `list_jobs`, `set_recording_active`, `test_engine`. Details in section 8.

### 6.5 App glue (owner D, `app/services.py`)

Not a cross-owner contract, but the tester and the UI depend on it, so it is fixed here:

```python
class AppServices:
    def __init__(self, paths: AppPaths, settings_store: SettingsStore, secrets: SecretStore, repo: Repository,
                 recorder: RecorderControl, queue: JobQueueControl, connector: ConnectorService) -> None: ...
    def startup(self) -> list[int]: ...          # recover_interrupted + finish pending finalizes + queue.start + retention; returns recovered meeting ids
    def check_disk_before_start(self) -> tuple[int, bool]: ...   # (free_bytes, below_warn_limit)
    def start_meeting(self, title: str = "", *, is_private: bool = False, consent_given: bool = False) -> int: ...   # creates the row, then recorder.start
    def pause(self) -> None: ...
    def resume(self) -> None: ...
    def stop_meeting(self) -> int: ...           # recorder.stop -> finish_recording -> finalize in background -> set_audio_final -> enqueue
    def current_meeting_id(self) -> int | None: ...
    def change_data_folder(self, new: Path, move: bool, on_progress) -> None: ...   # refused while recording or a job runs (D-10); then the app restarts
    def shutdown(self) -> None: ...
```

`start_meeting` order: create the meeting row (status `recording`), then `recorder.start`. If start fails, the row is deleted again. Default title: `Meeting <local date and time>`.

**Backup (ST-8).** `backup_if_due()` runs after start-up and every hour; `backup_now()` is the button. One background thread, never during a recording; a recording that starts, or closing the app, stops it at the next megabyte, and the next run continues. The database is copied first, through SQLite's backup API, checked, and only then put in place of the old copy, so a damaged database never replaces a good one. Audio files are compared by size and time and copied only when they differ. `app_state.backup_id` names the set of meetings: a backup folder with another id is never written to (new installation, empty data folder). The result of the last run is in `app_state.backup_state`.

**Recycle bin (ST-9).** `bin_meeting()` writes `app_state['deleted:<uid>']` = the time, and cancels the meeting's jobs. Rows and audio stay where they are; every read of the repository except `list_bin`, `get_meeting_by_uid`, `unfinished_recordings` (crash recovery) and `meetings_for_retention` leaves these meetings out. `purge_bin()` removes them for good after 30 days, at start-up and every hour. It is not a column, so the database version stays 1 and the previous app version can still open it.

**When saving fails.** A result the database does not take, or a conversion to FLAC that fails, is told once (`MeetingFinalized(ok=False)`), kept, and tried again by `retry_saving()` (a timer, 4 minutes, then twice as long up to 6 hours) and at the next start. The app can record meanwhile. The recorder ends a recording with reason `error` when nothing could be written for 5 seconds. A job whose end cannot be stored stays with the queue and is tried again at the next tick. A result whose speaker separation failed never replaces a transcript that has speakers.

**One meeting in another language.** `app_state['language:<uid>']` holds the language chosen in `Transcribe again`; the queue prefers it to `transcription.language`.

**Remembered voices (SP-7).** Only when `transcription.remember_voices` is on. When the user names a speaker in the app (not through an assistant), one background thread measures that speaker's clear speech and saves the profile in `app_state['voices']` (at most 5 recordings per person; the new name replaces an older one for the same speaker). After a transcript is saved, or when a meeting is opened, unnamed speakers are compared with the saved voices. A name is suggested only above `MATCH`, and only when it is `AHEAD` of the second best; the suggestion goes in `app_state['voice_hints:<uid>']`, tied to the transcript id. The voice of an unnamed speaker is never stored. Nothing is renamed before the user says yes, and the connector does not read either key. No schema change, so an older version still opens the database.

### 6.6 Connector (`contracts/connector.py`)

`ConnectorService`: `export_meeting`, `render_export`, `build_copy_for_ai`, `setup_guides`, `http_server`, `ensure_http_token`, `new_http_token`, `test_stdio`, `test_http`, `install_builtin_templates`. MCP details in section 10.

### 6.7 Settings schema

File: `<data folder>/settings.toml`. Every key, type and default (generated from `contracts/settings.py`; `Settings()` gives exactly these defaults):

| Key (`table.key`) | Type | Default | Meaning |
|---|---|---|---|
| `version` | int | `2` | Settings file format version |
| `general.user_name` | str | `"Me"` | SP-1 |
| `general.start_with_windows` | bool | `false` | UI-7. Off by default: the app must not change Windows by itself |
| `general.theme` | str | `"dark"` | 'dark' / 'light' / 'system' (D-12) |
| `general.hotkey` | str | `""` | REC-11 (later-S). Qt key sequence text, '' = none |
| `general.consent_reminder` | bool | `false` | REC-12 (later-S) |
| `general.check_updates` | bool | `true` | Look for a new version at start and every 6 hours |
| `recording.system_device_id` | str | `""` | Windows endpoint id of the output device |
| `recording.system_device_name` | str | `""` | only to show '{name} (not connected)' |
| `recording.mic_device_id` | str | `""` |  |
| `recording.mic_device_name` | str | `""` |  |
| `recording.sample_rate` | int | `16000` | stored rate of both streams. 16000 / 24000 / 48000. Mono, 16-bit |
| `recording.keepalive_silence` | bool | `true` | play silence to the output device so loopback never stops (see ARCHITECTURE 5.2) |
| `recording.align_tolerance_ms` | int | `100` | a stream may differ from the clock by this much before it is corrected |
| `recording.flush_seconds` | float | `1.0` | journal flush interval; data loss on a crash is at most this (REC-4) |
| `recording.warn_system_silence` | bool | `true` | D-9 |
| `recording.warn_mic_silence` | bool | `false` | D-9 |
| `recording.silence_warn_seconds` | int | `60` | REC-9, 10..600 |
| `recording.silence_threshold_db` | float | `-60.0` | peak below this counts as silence |
| `recording.isolate_process` | bool | `true` | run the recorder in its own process (Q-1) |
| `recording.max_hours` | float | `12.0` | safety stop for a forgotten recording |
| `storage.retention_days` | int | `0` | 0 = keep audio forever (REC-13) |
| `storage.disk_warn_gb` | float | `2.0` | warn before recording below this (REC-10) |
| `storage.backup_daily` | bool | `true` | back up every day (ST-8) |
| `storage.backup_folder` | str | `""` | folder of the full backup; empty = only the daily copy of the database |
| `storage.disk_stop_mb` | int | `500` | stop safely while recording below this. Shown in the UI as text, not editable |
| `transcription.default_engine` | str | `"local"` | TR-5, CFG-3 |
| `transcription.fallback_order` | list[str] | `["local"]` | ticked engines, in order, default first |
| `transcription.max_attempts` | int | `3` | TR-9, 1..10 |
| `transcription.retry_minutes` | int | `30` | TR-9, 1..240 |
| `transcription.after_retries` | str | `"fallback"` | 'fallback' / 'wait' |
| `transcription.language` | str | `"auto"` | 'auto' or a Whisper language code such as 'en', 'ur', 'de' (TR-11) |
| `transcription.diarization` | bool | `true` | SP-4 |
| `transcription.max_speakers` | int | `0` | 0 = find the number automatically |
| `transcription.remember_voices` | bool | `false` | SP-7: save the voices of named speakers and suggest names. Off by default, a voice is personal data |
| `transcription.vocabulary` | list[str] | `[]` | TR-13; passed as Whisper hotwords |
| `transcription.auto_transcribe` | bool | `true` | queue a job when a recording stops |
| `transcription.defer_local_while_recording` | bool | `true` | do not START a local job while recording (Q-1) |
| `transcription.upload_notice_accepted` | bool | `false` | D-1: set when the user accepts the 'audio leaves this PC' notice |
| `transcription.ask_before_upload` | bool | `false` | D-1: every remote job waits in NEEDS_OK |
| `engine.local.model` | str | `"small"` | tiny / base / small / medium / large-v3 / large-v3-turbo / any faster-whisper name or folder |
| `engine.local.device` | str | `"auto"` | 'auto' / 'cpu' / 'cuda'. auto = cuda only if it loads and the model fits, else cpu |
| `engine.local.compute_type` | str | `"auto"` | 'auto' / 'int8' / 'int8_float16' / 'float16' / 'float32'. auto = int8 |
| `engine.local.cpu_threads` | int | `0` | 0 = physical cores minus 2, at least 2 |
| `engine.local.beam_size` | int | `5` |  |
| `engine.local.vad_filter` | bool | `true` | skip silence; also prevents invented text on a silent stream |
| `engine.local.word_timestamps` | bool | `true` | TR-10 |
| `engine.remote.preset` | str | `"gpu-job-colab"` | GPU_JOB_PRESET_ID / 'custom' |
| `engine.remote.command` | str | `"…--gpu {gpu} {inputs} {pips} --out {out} {job}"` | The command template, section 9.2. Default: the gpu-job preset, shown there in full |
| `engine.remote.input_flag` | str | `"--in"` | {inputs} becomes: --in mic.flac --in system.flac --in params.json |
| `engine.remote.pip_flag` | str | `"--pip"` | {pips} becomes:   --pip faster-whisper --pip sherpa-onnx ... |
| `engine.remote.pip_packages` | list[str] | `["faster-whisper==1.2.1", "sherpa-onnx==2.0.4", "soundfile", "nvidia-cublas-cu12==12.9.3.13"]` |  |
| `engine.remote.gpu` | str | `"L4"` |  |
| `engine.remote.max_minutes` | int | `60` | 5..600. Above 60 with the Colab preset the UI warns (owner's rule) |
| `engine.remote.model` | str | `"large-v3"` | Q-5 |
| `engine.remote.compute_type` | str | `"float16"` |  |
| `engine.remote.no_gpu_exit_codes` | list[int] | `[75]` |  |
| `engine.remote.timeout_exit_codes` | list[int] | `[124, 137]` |  |
| `engine.remote.part_minutes` | int | `0` | 0..600. A longer meeting is sent as several jobs of this length (section 9.5). 0 = three quarters of `max_minutes` |
| `engine.remote.extra_wait_minutes` | int | `250` | the command may wait for its turn (gpu-job waits up to 4 h) before we kill it |
| `engine.remote.cancel_command` | str | the gpu-job started in this job folder (`GPU_JOB_PRESET_CANCEL`) | run in the job folder when a remote job is cancelled, so the tool can switch its GPU off. '' = just end the process |
| `engine.speech_api.base_url` | str | `""` |  |
| `engine.speech_api.model` | str | `""` |  |
| `diarization.segmentation_url` | str | `"…sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"` | pyannote-segmentation-3.0 as ONNX, GitHub release file, no token |
| `diarization.embedding_url` | str | `"…eaker_speech_campplus_sv_en_voxceleb_16k.onnx"` | Speaker embedding model, GitHub release file, no token |
| `diarization.cluster_threshold` | float | `0.8` | smaller = more speakers. Used when max_speakers is 0. Was `0.5` up to 0.3.0; a file that still has the old default is upgraded when it is read |
| `diarization.min_duration_on` | float | `0.3` |  |
| `diarization.min_duration_off` | float | `0.5` |  |
| `diarization.threads` | int | `0` | 0 = same rule as engine.local.cpu_threads |
| `mcp.allow_private` | bool | `false` | AI-8 |
| `mcp.allow_writes` | bool | `true` | save_summary, rename_speaker, update_meeting |
| `mcp.transcript_page_chars` | int | `60000` | get_transcript returns at most this much text per call; letters of other alphabets count three times |
| `mcp.http.enabled` | bool | `false` |  |
| `mcp.http.port` | int | `8765` | 1024..65535 |
| `mcp.http.allow_remote` | bool | `false` | False: bind 127.0.0.1 and check the Host header. True: bind 0.0.0.0, no Host check |
| `mcp.http.allow_token_in_url` | bool | `false` | also accept  /t/<token>/mcp  for clients that cannot send a header (ChatGPT web) |
| `summary.auto_enabled` | bool | `false` |  |
| `summary.provider` | str | `"anthropic"` | 'anthropic' / 'openai' / 'openai_compatible' |
| `summary.base_url` | str | `""` |  |
| `summary.model` | str | `""` |  |
| `summary.template_slug` | str | `"default"` |  |
| `summary.include_private` | bool | `false` |  |
| `copy_ai.default_template_slug` | str | `"default"` |  |
| `copy_ai.large_chars` | int | `120000` | above this the UI warns that the paste is large |

Secrets are not in this file. They are in Windows Credential Manager through `SecretStore`, under the names `mcp_http_token`, `summary_api_key`, `speech_api_key`. The credential name also contains a short hash of the data folder path, so a test folder can never read or replace the real token. Tests use the file backend (`MEETMERGE_SECRET_BACKEND=file`).

Where the data folder itself is remembered: environment variable `MEETMERGE_HOME` first, then the pointer file `%LOCALAPPDATA%\MeetMerge\home.txt`, then the default `%USERPROFILE%\MeetMerge`. See section 14, point 1.

Validation on save (owner B): ranges as in the UI spec; `default_engine` must be a known engine and is forced to be first in `fallback_order`; the remote command must contain `{inputs}`, `{out}` and `{job}`; `sample_rate` must be 16000, 24000 or 48000.

---

## 7. Database schema

Executable copy: `src/meetmerge/contracts/schema.sql` (a test runs it). The text below is the same file.

```sql
-- MeetMerge database schema, version 1 (PRAGMA user_version = 1).
-- Owner B executes this file on an empty database. It is part of the contract: do not change it
-- without the architect/supervisor, because the MCP server and the UI rely on it through the Repository.
--
-- Per-connection settings (set by the repository on EVERY connection, not stored in the file):
--   PRAGMA journal_mode = WAL;        -- ST-4 (persists in the file once set)
--   PRAGMA synchronous = NORMAL;      -- safe with WAL: a crash never corrupts, at worst the last commit is lost
--   PRAGMA foreign_keys = ON;
--   PRAGMA busy_timeout = 5000;       -- several processes share the file
--
-- Times: *_at are UTC ISO-8601 text ('2026-12-25T07:30:12Z'); *_ms are integer milliseconds.

CREATE TABLE meetings (
    id               INTEGER PRIMARY KEY,
    uid              TEXT    NOT NULL UNIQUE,              -- audio folder name, '20261225-073012-a1b2c3'
    title            TEXT    NOT NULL,
    started_at       TEXT    NOT NULL,
    duration_ms      INTEGER NOT NULL DEFAULT 0,
    tags             TEXT    NOT NULL DEFAULT '',          -- words separated by one space, each tag has no spaces
    notes            TEXT    NOT NULL DEFAULT '',
    is_private       INTEGER NOT NULL DEFAULT 0 CHECK (is_private IN (0,1)),
    consent_given    INTEGER NOT NULL DEFAULT 0 CHECK (consent_given IN (0,1)),
    was_recovered    INTEGER NOT NULL DEFAULT 0 CHECK (was_recovered IN (0,1)),
    rec_state        TEXT    NOT NULL DEFAULT 'recording'  -- 'recording' | 'saving' | 'done'
                     CHECK (rec_state IN ('recording','saving','done')),
    audio_state      TEXT    NOT NULL DEFAULT 'journal'
                     CHECK (audio_state IN ('journal','final','deleted','missing')),
    audio_bytes      INTEGER NOT NULL DEFAULT 0,
    audio_deleted_at TEXT,
    sample_rate      INTEGER NOT NULL DEFAULT 16000,
    system_peak_db   REAL,                                 -- NULL until known; <= -90 means 'silent stream, skip it'
    mic_peak_db      REAL,
    stop_reason      TEXT    NOT NULL DEFAULT '',
    created_at       TEXT    NOT NULL,
    updated_at       TEXT    NOT NULL
);
CREATE INDEX idx_meetings_started ON meetings (started_at DESC);

CREATE TABLE meeting_events (
    id         INTEGER PRIMARY KEY,
    meeting_id INTEGER NOT NULL REFERENCES meetings (id) ON DELETE CASCADE,
    t_ms       INTEGER NOT NULL,
    kind       TEXT    NOT NULL,
    stream     TEXT,                                       -- 'system' | 'mic' | NULL
    detail     TEXT    NOT NULL DEFAULT '{}'               -- JSON object
);
CREATE INDEX idx_events_meeting ON meeting_events (meeting_id, t_ms);

-- One row per stored transcript. A meeting has at most one with is_current = 1.
CREATE TABLE transcripts (
    id            INTEGER PRIMARY KEY,
    meeting_id    INTEGER NOT NULL REFERENCES meetings (id) ON DELETE CASCADE,
    job_id        INTEGER,
    engine        TEXT    NOT NULL,
    model         TEXT    NOT NULL,
    language      TEXT,
    diarized      INTEGER NOT NULL DEFAULT 0,
    is_current    INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0,1)),
    stats         TEXT    NOT NULL DEFAULT '{}',           -- JSON object
    created_at    TEXT    NOT NULL
);
CREATE UNIQUE INDEX idx_transcripts_current ON transcripts (meeting_id) WHERE is_current = 1;

CREATE TABLE speakers (
    id            INTEGER PRIMARY KEY,
    transcript_id INTEGER NOT NULL REFERENCES transcripts (id) ON DELETE CASCADE,
    key           TEXT    NOT NULL,                        -- 'me' | 'others' | 'S1' ...
    name          TEXT    NOT NULL,                        -- display name (SP-3)
    UNIQUE (transcript_id, key)
);

CREATE TABLE segments (
    id            INTEGER PRIMARY KEY,
    transcript_id INTEGER NOT NULL REFERENCES transcripts (id) ON DELETE CASCADE,
    idx           INTEGER NOT NULL,
    start_ms      INTEGER NOT NULL,
    end_ms        INTEGER NOT NULL,
    speaker_id    INTEGER NOT NULL REFERENCES speakers (id),
    stream        TEXT    NOT NULL CHECK (stream IN ('system','mic')),
    text          TEXT    NOT NULL,
    original_text TEXT,                                    -- engine text, set the first time a line is corrected
    words         TEXT                                     -- JSON array [[start_ms,end_ms,"text",prob], ...] or NULL
);
CREATE INDEX idx_segments_transcript ON segments (transcript_id, start_ms);
CREATE INDEX idx_segments_speaker ON segments (speaker_id);

CREATE TABLE templates (
    id          INTEGER PRIMARY KEY,
    slug        TEXT    NOT NULL UNIQUE,
    name        TEXT    NOT NULL,
    description TEXT    NOT NULL DEFAULT '',
    body        TEXT    NOT NULL,
    is_default  INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0,1)),
    is_builtin  INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0,1)),
    updated_at  TEXT    NOT NULL
);

CREATE TABLE summaries (
    id            INTEGER PRIMARY KEY,
    meeting_id    INTEGER NOT NULL REFERENCES meetings (id) ON DELETE CASCADE,
    template_slug TEXT,
    template_name TEXT,
    author        TEXT    NOT NULL DEFAULT '',
    source        TEXT    NOT NULL DEFAULT 'mcp' CHECK (source IN ('mcp','api','app')),
    content_md    TEXT    NOT NULL,
    created_at    TEXT    NOT NULL
);
CREATE INDEX idx_summaries_meeting ON summaries (meeting_id, created_at);

CREATE TABLE jobs (
    id              INTEGER PRIMARY KEY,
    meeting_id      INTEGER NOT NULL REFERENCES meetings (id) ON DELETE CASCADE,
    state           TEXT    NOT NULL
                    CHECK (state IN ('queued','needs_ok','running','retry_wait','failed','done','cancelled')),
    stage           TEXT,
    progress        REAL,
    engine          TEXT    NOT NULL,
    model           TEXT    NOT NULL DEFAULT '',
    engine_plan     TEXT    NOT NULL,                      -- JSON array of engine ids, in order
    attempt         INTEGER NOT NULL DEFAULT 0,
    max_attempts    INTEGER NOT NULL DEFAULT 3,
    next_attempt_at TEXT,
    reason          TEXT,
    reason_detail   TEXT    NOT NULL DEFAULT '',
    fallback_from   TEXT,
    upload_ok       INTEGER NOT NULL DEFAULT 0,            -- user answered Yes to 'Needs your OK' for this job
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL
);
CREATE INDEX idx_jobs_state ON jobs (state);
CREATE INDEX idx_jobs_meeting ON jobs (meeting_id, id DESC);

CREATE TABLE app_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;

-- ------------------------------------------------------------------ full-text search (ST-3)
-- Three external-content FTS5 tables, kept in step by triggers. rowid = id of the source row.

CREATE VIRTUAL TABLE segments_fts USING fts5 (
    text, content = 'segments', content_rowid = 'id', tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER segments_ai AFTER INSERT ON segments BEGIN
    INSERT INTO segments_fts (rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER segments_ad AFTER DELETE ON segments BEGIN
    INSERT INTO segments_fts (segments_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER segments_au AFTER UPDATE OF text ON segments BEGIN
    INSERT INTO segments_fts (segments_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO segments_fts (rowid, text) VALUES (new.id, new.text);
END;

CREATE VIRTUAL TABLE summaries_fts USING fts5 (
    content_md, content = 'summaries', content_rowid = 'id', tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER summaries_ai AFTER INSERT ON summaries BEGIN
    INSERT INTO summaries_fts (rowid, content_md) VALUES (new.id, new.content_md);
END;
CREATE TRIGGER summaries_ad AFTER DELETE ON summaries BEGIN
    INSERT INTO summaries_fts (summaries_fts, rowid, content_md) VALUES ('delete', old.id, old.content_md);
END;
CREATE TRIGGER summaries_au AFTER UPDATE OF content_md ON summaries BEGIN
    INSERT INTO summaries_fts (summaries_fts, rowid, content_md) VALUES ('delete', old.id, old.content_md);
    INSERT INTO summaries_fts (rowid, content_md) VALUES (new.id, new.content_md);
END;

CREATE VIRTUAL TABLE meetings_fts USING fts5 (
    title, notes, tags, content = 'meetings', content_rowid = 'id', tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER meetings_ai AFTER INSERT ON meetings BEGIN
    INSERT INTO meetings_fts (rowid, title, notes, tags) VALUES (new.id, new.title, new.notes, new.tags);
END;
CREATE TRIGGER meetings_ad AFTER DELETE ON meetings BEGIN
    INSERT INTO meetings_fts (meetings_fts, rowid, title, notes, tags) VALUES ('delete', old.id, old.title, old.notes, old.tags);
END;
CREATE TRIGGER meetings_au AFTER UPDATE OF title, notes, tags ON meetings BEGIN
    INSERT INTO meetings_fts (meetings_fts, rowid, title, notes, tags) VALUES ('delete', old.id, old.title, old.notes, old.tags);
    INSERT INTO meetings_fts (rowid, title, notes, tags) VALUES (new.id, new.title, new.notes, new.tags);
END;

PRAGMA user_version = 1;
```

Notes:

- `save_transcript` runs in one transaction: insert the new transcript, speakers and segments; delete the old transcript (cascade removes its speakers and segments, triggers clean the search index); the unique partial index guarantees one current transcript per meeting. Until that commit the old transcript stays readable (TR-12).
- Search (`Repository.search`) runs three `MATCH` queries (segments, summaries, meetings), joins each to its meeting, applies the private filter, and merges by rank. The user's text is turned into a safe FTS5 query: each word quoted, the last word as a prefix.
- The meeting list never reads `segments`. With the index on `started_at` and the small `jobs` and `transcripts` lookups it stays far below 1 second for 1,000 meetings (Q-4); owner B adds a test with 1,000 rows.
- Schema changes later: `storage/migrations.py` reads `PRAGMA user_version` and applies numbered steps. Version 1 has no steps.

---

## 8. Job queue (owner B)

### 8.1 States

| State | Meaning | UI label (UI spec 4.2) |
|---|---|---|
| `queued` | Waiting for a free slot. | Waiting |
| `needs_ok` | First engine is remote and "ask before every upload" is on. | Needs your OK |
| `running` | A worker process is working. `stage` and `progress` give the detail. | by stage, see 8.2 |
| `retry_wait` | Failed; will be tried again at `next_attempt_at`. | Will try again at {time} |
| `failed` | Nothing more will happen without the user. | Needs attention |
| `done` | Transcript saved. | Ready |
| `cancelled` | Cancelled by the user or replaced by a newer job. | Not transcribed |

### 8.2 Stages of a running job

| `stage` | Local engine | Remote engine | UI label |
|---|---|---|---|
| `preparing` | Loading or downloading the model | Copying audio into the job folder | Transcribing 0% / Sending audio |
| `uploading` | - | Only for engines that can report it. **The gpu-job preset cannot.** | Sending audio {p}% |
| `waiting_gpu` | - | Command started; the job script has not spoken yet (waiting for its turn, getting a GPU, uploading, installing) | Waiting for a GPU |
| `transcribing` | With `progress` | With `progress` when the job reports it | Transcribing {p}% / Transcribing (remote) |
| `diarizing` | Yes | Yes | Finding speakers |
| `downloading` | - | Job script finished; command is bringing results back | Getting the result |
| `saving` | Queue writes the transcript | same | (keep the previous label) |

### 8.3 Transitions

| From | Event | To | Also |
|---|---|---|---|
| - | `enqueue` | `queued`, or `needs_ok` | Plan = `[default engine] + other ticked engines in order`. Private meeting: plan = `["local"]`, reason `private_local` if the default was remote. Older active job of the meeting: `cancelled`. |
| `needs_ok` | `approve_upload(True)` | `queued` | `upload_ok = 1` |
| `needs_ok` | `approve_upload(False)` | `queued` with next engine, or `failed` (`upload_declined`) | Remote engine removed from the plan. |
| `queued` | Slot free, audio is `final`, (local engine: no recording in progress, if deferring) | `running` | Worker started. `attempt += 1`. |
| `running` | Worker ok and result valid | `done` | `save_transcript`; job folder deleted; `JobChanged(transcript_saved=True)`. |
| `running` | Failure, reason retryable, `attempt < max_attempts` | `retry_wait` | `next_attempt_at = now + retry_minutes`. For `no_gpu` never sooner than 15 minutes (the tool refuses earlier tries). |
| `running` | Failure, no tries left or reason not retryable, plan has a next engine, `after_retries = "fallback"` | `queued` | `engine = next`, `attempt = 0`, `fallback_from = old engine`; `JobChanged(fell_back=True)`. |
| `running` | Failure, nothing left (or `after_retries = "wait"`) | `failed` | Reason and detail kept. |
| `retry_wait` | Time reached | `queued` | |
| `failed`, `retry_wait` | `retry_now` | `queued` | `attempt = 0`, reason cleared. |
| `failed`, `retry_wait`, `queued`, `needs_ok` | `use_local` | `queued` | `engine = "local"`, plan = `["local"]`. |
| any active | `cancel` | `cancelled` | Worker ended (8.5). |
| `running` | App closed or crashed | `queued` at next start | Reason `app_closed`; the attempt is not counted. |

**Stuck worker.** `StallWatch` (`transcription/queue.py`) watches each local worker. It is ended with reason `local_stuck` after 15 minutes without new progress, processor use or disk traffic, or, when it does work but reports nothing new, after 2 hours plus twice the length of the meeting. Time that the PC slept does not count. After that it is a normal failure: tried again, then the next engine, then `failed`. The same watch guards the test in Settings. Remote engines have their own time limits.

Not retryable (go straight to fallback or failed): `cmd_missing`, `audio_missing`, `local_memory`, `upload_declined`.

Slots: one remote job at a time (TR-8) and one local job at a time. A job in `retry_wait` or `needs_ok` does not hold a slot, so other meetings continue. Order: oldest `queued` first.

Guards checked again **just before a worker starts** (not only at enqueue): the meeting is still not private if the engine is remote (TR-6); the upload notice was accepted (`transcription.upload_notice_accepted`) or else the job goes to `needs_ok`; the audio files exist (else `audio_missing`). The audio is opened read-only and is never moved or deleted by a job (TR-9); the remote engine works on **copies** in the job folder.

### 8.4 Worker protocol

The queue writes `<job_dir>/request.json` (the `TranscriptionRequest`, the engine id, and that engine's settings) and starts:

```
<venv>\Scripts\python.exe -m meetmerge.transcription.worker <job_dir>
```

with `MEETMERGE_HOME` set, `BELOW_NORMAL_PRIORITY_CLASS`, `CREATE_NO_WINDOW`, `CREATE_NEW_PROCESS_GROUP`.

- The worker prints one JSON object per line on stdout: `{"type":"progress","stage":"transcribing","fraction":0.42}`. Nothing else goes to stdout. Logs go to `worker.log`.
- At the end the worker writes `<job_dir>/out/result.json` and `<job_dir>/worker_status.json`: `{"ok": true}` or `{"ok": false, "reason": "no_gpu", "detail": "gpu-job: could not get a L4 ..."}`.
- Exit code 0 = ok, 3 = an `EngineError` (see `worker_status.json`), anything else = crash: reason `local_error` or `remote_error` with the last lines of stderr as detail. A Windows out-of-memory end or a `MemoryError` gives `local_memory`.
- The queue reads `result.json` with `result_from_json`. A bad file is `bad_result`.

### 8.5 Cancel and shutdown

Local worker: terminate the process. Remote worker: first run `engine.remote.cancel_command` if set (preset: an interrupt to the gpu-job whose working folder is this job folder, never to another project's; it lets gpu-job run its own "switch the GPU off" step), wait up to 30 s for the command to end, then terminate. **Not verified:** see risk R-4.

---

## 9. Remote job contract (owner B)

### 9.1 What is sent

The job folder `<data folder>/jobs/job_<id>/` is the working directory of the command. It contains only:

| File | Content |
|---|---|
| `job.py` | A copy of `transcription/job_script.py`. |
| `params.json` | `JobParams` (see `contracts/engines.py`): model, precision, language, vocabulary, speaker options, model URLs, file names. **No secrets, no local paths, no title, no user name** (TR-7). |
| `system.flac` | Copy of the meeting's system stream (left out when silent). |
| `mic.flac` | Copy of the microphone stream (left out when silent). |

Files above 3 MB are sent as parts (`system.flac.part001of009`, ...), because the Colab tool allows only about 30 seconds per file (seen on 25 December 2026: a 23 MB file failed). `job.py` joins them and refuses to continue when a part is missing.

Audio format uploaded: FLAC, mono, 16-bit, the stored sample rate (16 kHz by default). Lossless, so the remote engine hears exactly what the local engine hears.

### 9.2 The command

The template is split into arguments with `shlex.split` and run without a shell, with the job folder as working directory, so every path in it is a plain file name without spaces. Placeholders:

| Placeholder | Becomes |
|---|---|
| `{job}` | `job.py` |
| `{inputs}` | `<input_flag> params.json <input_flag> system.flac <input_flag> mic.flac` (only existing files) |
| `{pips}` | `<pip_flag> <package>` for each entry of `engine.remote.pip_packages` |
| `{out}` | `out` |
| `{minutes}` | `engine.remote.max_minutes` |
| `{gpu}` | `engine.remote.gpu` |
| `{model}` | `engine.remote.model` (not used by the preset; the model travels in `params.json`) |

Preset "Google Colab L4 via gpu-job":

```
wsl ~/.local/bin/gpu-job --max {minutes} --gpu {gpu} {inputs} {pips} --out {out} {job}
```

which becomes, for example:

```
wsl ~/.local/bin/gpu-job --max 60 --gpu L4 --in params.json --in system.flac --in mic.flac --pip faster-whisper==1.2.1 --pip sherpa-onnx==2.0.4 --pip soundfile --pip nvidia-cublas-cu12==12.9.3.13 --out out job.py
```

From reading the gpu-job script: inputs are uploaded to `/content/<name>`, the script runs there, `/content/out` is zipped, downloaded and unpacked into `out`. Only one job runs at a time (it waits up to 4 hours for its turn). The data folder path may contain spaces (the owner's user name does): the job folder is only the working directory, and WSL maps a working directory with spaces correctly (verified with `wsl pwd`); the arguments themselves have no spaces.

### 9.3 What the job script does and writes

`job.py` on the remote machine (and `job_script.run` locally) does the same steps:

1. Read `params.json`. Print `MRJOB {"stage":"preparing"}`.
2. Load the Whisper model (faster-whisper downloads it from Hugging Face without a token). Read each audio file with `soundfile` into a numpy array, resample to 16 kHz if needed.
3. Transcribe the system stream, then the microphone stream: `vad_filter`, `word_timestamps`, `beam_size`, `language` (auto-detect per stream when `auto`), `hotwords` from the vocabulary. Print progress lines `MRJOB {"stage":"transcribing","fraction":0.37}`.
4. If `diarize`: download the two sherpa-onnx models from the URLs in the params, run `OfflineSpeakerDiarization` on the system stream, take a second look at the speakers (`refine_turns`, below), give every word the speaker whose turn covers its middle, split a Whisper segment where the speaker changes, give a lone first word that Whisper placed in the silence before its sentence to the speaker of the rest (only when nobody speaks at that moment and the text has punctuation), number speakers `S1`, `S2`, ... by first appearance. If diarization fails, all system segments become `others`, `diarized` is false, and the reason is put in `stats.diarization_error`: a transcript without speaker labels is better than no transcript.
5. All microphone segments get speaker `me`. Merge both lists by start time.
6. Write `out/result.json` (section 6.2) and `out/status.json`.

`out/status.json`: `{"ok": true, "seconds": 212.4, "gpu": "Tesla L4", "error_code": "", "error": ""}`. On a failure inside the script: `{"ok": false, "error_code": "model_download" | "out_of_memory" | "audio_read" | "internal", "error": "<short text>"}` and the script exits with code 1. Progress lines start with `MRJOB ` followed by one JSON object; all other output is ignored (kept in the job log for the Details box).

Language `auto`: up to 8 half minutes of speech, spread over the stream, vote (`spoken_language`). Whisper by itself looks at the first half minute only, and that put 3 of 9 English test meetings into Dutch. The language of the system stream gets one vote for the microphone stream, so a few words there do not end up in another language.

Mixed languages (TR-11): Whisper gets that language, or `language=None` if the check fails, and runs with `condition_on_previous_text=False`, which is the most robust setting when the language changes; a segment in an unexpected language is transcribed as Whisper hears it and never raises.

### 9.4 How the result is judged

`RemoteJobEngine` decides from the exit code and the files, in this order:

| What happened | Reason | Retry? |
|---|---|---|
| The program in the template could not be started (`FileNotFoundError`, or `wsl` prints that the file does not exist, exit 127 or 126) | `cmd_missing` | No |
| Exit code in `no_gpu_exit_codes` (preset: **75**: no GPU free, or a try less than 15 minutes after a refusal) | `no_gpu` | Yes |
| Exit code in `timeout_exit_codes` (preset: **124**, **137**), or our own limit of `max_minutes + extra_wait_minutes` passed | `remote_timeout` | Yes |
| Exit 0, `out/result.json` valid | success | - |
| Exit 0, `out/result.json` missing or not valid | `bad_result` | Yes |
| Other exit code and `out/status.json` says `ok: false` | `remote_error`, detail = its `error` | Yes |
| Other exit code, stderr contains "could not bring the results back" or an upload error before any `MRJOB` line | `upload_fail` | Yes |
| Other exit code, no network (a quick DNS check fails) | `no_network` | Yes |
| Anything else | `remote_error`, detail = last 20 lines of output | Yes |

Progress mapping: command started = `waiting_gpu`; the line "another GPU job is running" keeps `waiting_gpu` with detail `remote_busy`; the first `MRJOB` line switches to its stage; `MRJOB {"stage":"done"}` switches to `downloading`.

**Verified on a real GPU** (Colab T4, 25 December 2026): exit codes 0, 1 and 75, progress line by line, the result files coming back. Exit codes 124 and 137 were only read from the gpu-job script.

### 9.4b The second look at the speakers

The first pass (sherpa-onnx) compares very short pieces of speech. On real people it gives one person several labels and misses short remarks inside somebody else's turn; computer-made voices hide both. `refine_turns` in `job_script.py`, used by both engines, corrects this with the same voice model:

0. **Split.** A label whose pieces form two groups less than 0.5 alike (`SPLIT_VOICES`), each with 4 s and 3 % of the speech, holds two people. This happens in short recordings, where the first pass has few pieces to compare. It gives one person two names a little more often; the user can correct that by naming both the same, but cannot part two people under one name.
1. **Join.** One voice vector per label, from its clear speech. Two labels are one person when they are at least `JOIN_VOICES` (0.7) alike, or `JOIN_SHORT` (0.6) when one of them has under 15 s of speech, because a voice learned from little speech is less exact. In the test meetings two different people who both spoke a lot reached 0.68. Skipped when the user fixed the number of speakers.
2. **Move.** A label whose pieces are not like each other (`ONE_VOICE`, 0.45) is a mix of unclear moments, not a person; its speech goes to the real people. Only a label with under 3 % of the speech (`MIXED_SHARE`) can be one: in a short recording the few pieces of a real person are not much alike either. A short label whose pieces are clearly more like each other than like the other person (`OWN_VOICE`) is not joined. A piece that clearly belongs to another person goes there too. Then step 1 again.
3. **Look.** Every half second of speech, 1.5 s of sound is compared with every person. The best path through these scores is taken; a change of speaker costs a little, so one unclear moment does not cut a sentence. Then the voices are learned again from the result, and the look is repeated once. Words that Whisper found where the first pass heard nobody are included; there the person who speaks nearest to that moment has a small advantage.

`diarization.cluster_threshold` is not higher on purpose: labels that were split can still be joined, but two people whom the first pass put together cannot be parted by the join. A looser first pass (1.0) lost one of four men completely; 0.5 and 0.65 were tried on 13 full meetings and gave a wrong number of people in two and four of them, 0.8 in none.

**Known limit: short recordings.** Voices are learned from the recording itself. In 30 pieces of 2 to 4 minutes 91.9 % of the words went to the right person (full meetings 95.8 %), and in 5 of them a person was missed.

### 9.5 Long meetings

A job has a time limit (`max_minutes`), and a long meeting would pass it. When the audio is longer than one part (`part_minutes`, or three quarters of `max_minutes` when that is 0), `RemoteJobEngine` sends several jobs, one after the other. The steps are in `transcription/long_meetings.py`:

1. **Cut.** The meeting is divided evenly. Each cut moves to the quietest 0.8 s in both streams together, at most 60 s (or 10 % of a part) away. Every sample is sent exactly once.
2. **Run.** Each part has its own folder `job_<id>/part_NN/` with exactly the files of 9.1, and its own command with the full time limit. `params.speaker_profiles` is true, so the job also returns one voice profile per speaker in `stats.speaker_profiles`. `max_speakers` is sent as 0, because it counts for the whole meeting.
3. **Keep.** A finished part is stored as `job_<id>/part_NN.done.json`. A new try reuses it when the audio, the model and the settings are the same, so only the missing parts are repeated. A try that finished a part gives the job all its tries back. The queue removes the folder with the job. If the job falls back to the local engine, the local engine does the whole meeting again.
4. **Match speakers.** Speakers of different parts are the same person when their voice profiles are similar enough (cosine similarity of at least 0.6, `SAME_VOICE`; between the halves of 14 real meetings one person with 10 s of speech in both was 0.63 or more, different people mostly under 0.55), the most similar pair first. Two speakers of one part are never joined, unless `max_speakers` forces it. A speaker without a profile stays separate.
5. **Join.** Times move to the meeting's clock and speakers are numbered `S1`, `S2`, ... over the whole meeting. The voice profiles are left out of the stored transcript.

---

## 10. MCP server (owner C)

### 10.1 Build

One function `build_server(paths) -> MCPServer` (in `connector/server.py`) registers the tools and prompts. `--stdio` calls `server.run("stdio")`. `--http` builds `server.streamable_http_app(json_response=True, stateless_http=True, ...)`, wraps it in the token check, and runs it with uvicorn.

SDK facts (verified on `mcp` 2.4.1): `from mcp.server.mcpserver import MCPServer`; decorators `@server.tool(name=..., annotations=...)` and `@server.prompt(name=...)`; the HTTP path is `/mcp`; the SDK rejects foreign `Host` headers with 421 when bound to localhost.

**stdio rules:** never write to stdout (it is the protocol channel): `log_level="WARNING"` and logs to `mcp.log`. Open the database lazily; if the data folder does not exist, tools answer with a clear error and the server still starts.

### 10.2 Tools

Names, arguments and results are fixed in `contracts/connector.py` (`MCP_TOOLS` and the `*Json` types):

| Tool | Arguments | Returns | Writes |
|---|---|---|---|
| `list_meetings` | `limit=20, offset=0, date_from="", date_to="", tag="", status=""` | `{meetings: [MeetingJson], total}` | no |
| `search_meetings` | `query, limit=20` | `{results: [SearchHitJson]}` | no |
| `get_meeting` | `meeting_id` | `MeetingDetailJson` | no |
| `get_transcript` | `meeting_id, start="", end="", speaker="", format="text"` | `TranscriptJson` | no |
| `get_summaries` | `meeting_id` | `{summaries: [SummaryJson]}` | no |
| `save_summary` | `meeting_id, content, template="", author=""` | `{summary_id, created_at}` | yes |
| `rename_speaker` | `meeting_id, speaker, new_name` | `{speaker: SpeakerJson, lines_changed}` | yes |
| `update_meeting` | `meeting_id, title=None, tags=None, notes=None`. Tags and notes are added to the old ones; a replaced title is kept in the event `title_changed`, and the meeting page offers to put it back | `MeetingJson` | yes |
| `list_templates` | - | `{templates: [TemplateJson]}` | no |
| `get_template` | `slug=""` | `TemplateJson` with `body` | no |
| `search` | `query` | `{results: [{id, title, url}]}` | no |
| `fetch` | `id` | `{id, title, text, url, metadata}` | no |

- `get_transcript` text format: one line per segment, `[H:MM:SS] Name: text`. At most `mcp.transcript_page_chars` characters per call; `truncated: true` and `next_start` tell the assistant to call again. `start` and `end` accept `H:MM:SS`, `MM:SS` or seconds.
- Read tools carry the annotation `readOnlyHint: true`. ChatGPT treats tools without it as writes and asks the user first.
- Write tools are refused with a clear message when `mcp.allow_writes` is off.
- `search` and `fetch` exist only because ChatGPT's deep research and company knowledge need exactly these two shapes. `id` is `meeting:<id>`; `url` is `meetmerge://meeting/<id>`.
- Private meetings: when `mcp.allow_private` is off, every tool passes `include_private=False` to the repository and treats a private meeting id as not found (AI-8).
- `author` for `save_summary`: if the assistant gives none, the MCP client name from the session (`clientInfo.name`) is used.

### 10.3 Prompts

One prompt per template: name `summary_<slug>` (with `-` as `_`), argument `meeting_id`. Text: the template body, then fixed lines: "Read the meeting with `get_transcript` (call again while `truncated` is true). Cite times as `[H:MM:SS]`. Save the result with `save_summary`, template `<slug>`." Prompts are read from the database at each `prompts/list`, so edits in the app show up without a restart. `get_template` gives the same text to clients that do not show prompts.

### 10.4 HTTP transport (AI-2, D-2, D-3)

- Off by default. Port 8765 by default. The app starts and stops the server process through `HttpServerHandle`.
- Token: `secrets.token_urlsafe(32)`, created when the connector is first switched on, stored in Windows Credential Manager. Checked with `hmac.compare_digest` by an ASGI wrapper before the request reaches the SDK (spike 06). No token: 401 with `WWW-Authenticate: Bearer`.
- `mcp.http.allow_remote = false` (default): bind `127.0.0.1`, SDK Host/Origin check on. Only programs on this PC can connect.
- `allow_remote = true` ("Let other devices connect"): bind `0.0.0.0`, Host check off (a tunnel sends its own host name). The token is then the only protection, and on a local network it travels unencrypted. The settings page must say so.
- `mcp.http.allow_token_in_url` (default off): also accept `/t/<token>/mcp`. Needed for ChatGPT on the web, which cannot send a bearer token (section 15). See risk R-2 before turning it on.
- The server holds no state between requests (`stateless_http=True`), so restarts are harmless.

### 10.5 Setup steps the app generates (AI-5)

`ConnectorService.setup_guides()` fills in this install's paths. The command is always `<project>\.venv\Scripts\meetmerge-mcp.exe` (an exe made by `uv sync`); no data-folder argument is needed because the server finds the folder the same way the app does.

| Client | What the guide shows |
|---|---|
| Claude Desktop | The config file path, found by checking which of these exists: `%LOCALAPPDATA%\Claude-Data\<package>\claude_desktop_config.json` (found on this PC), `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude\claude_desktop_config.json`, `%APPDATA%\Claude\claude_desktop_config.json`. The JSON to add: `{"mcpServers": {"meetmerge": {"command": "<exe path>", "args": []}}}`. Then: quit Claude fully and start it again. |
| Claude Code | `claude mcp add --scope user meetmerge -- "<exe path>"`. For HTTP: `claude mcp add --transport http meetmerge http://127.0.0.1:8765/mcp --header "Authorization: Bearer <token>"`. |
| ChatGPT desktop / Codex | Settings > MCP servers > Add server > STDIO, or this block for `~/.codex/config.toml`: `[mcp_servers.meetmerge]` / `command = "<exe path>"`. |
| ChatGPT on the web | The honest note first (needs a public https address and cannot send a token; see section 15), then the steps: switch on the web connector, tick "Let other devices connect", publish the port with a tunnel of the user's choice, add `https://<public name>/t/<token>/mcp` under Plugins > + > Add custom MCP server, authentication "No authentication". |
| Other | Address, token, and the header `Authorization: Bearer <token>`. |

The app never edits another program's config file. It shows the text and a Copy button.

### 10.6 Copy for AI and export

`build_copy_for_ai(meeting_id, template_slug)`: template body, a line with title, date, duration and speakers, then the transcript in the same `[H:MM:SS] Name: text` layout. Returns `CopyPayload(text, chars, approx_tokens, is_large)`; the UI shows the size before copying (D-7). Works on private meetings (the user copies by hand, D-8).

Export (ST-6): Markdown (title, facts, summaries, transcript), plain text (transcript only), JSON (meeting, speakers, segments with words, summaries, events; `schema_version: 1`).

### 10.7 Built-in template

One built-in template, slug `default` (SUM-1, SUM-3). Sections: Overview; Questions asked; Requirements; Important discussion; Decisions; Action items; Open points; Passages to check in the audio. Style rules in the template: plain natural language, no filler, every fact with a time citation `[H:MM:SS]`, use speaker names as given, write "not stated" when something is missing, do not invent. The user's own notes are used too: Copy for AI puts them in front of the transcript, an assistant reads them with `get_meeting`. When a new version changes the built-in text, a stored template that still has the old text is updated; one the user edited is left alone.

---

## 11. Requirement to module traceability (all M requirements)

| Req | Where it is met | Owner |
|---|---|---|
| REC-1 | `audio/wasapi.py` (loopback), `audio/devices.py` | A |
| REC-2 | `audio/wasapi.py` (mic), separate file `mic.*` | A |
| REC-3 | `audio/timeline.py`, `audio/keepalive.py` | A |
| REC-4 | `audio/journal.py` (flush 1 s, fsync 5 s) | A |
| REC-5 | `audio/recovery.py`; `app/services.py: startup` | A, D |
| REC-6 | `audio/recorder.py` device watcher; events to `meeting_events` via `Repository.finish_recording` | A, B |
| REC-7 | `ui/tray.py`, `ui/recording_panel.py`; `RecorderControl.start/pause/resume/stop` | D, A |
| REC-8 | `recording.*_device_id`; `ui/settings/audio.py`; `audio/devices.py` | D, A |
| REC-9 | `Levels`, `SilenceWarning` events; `ui/level_meter.py`; settings `warn_*_silence` | A, D |
| REC-10 | `AppServices.check_disk_before_start`; recorder disk guard, `DiskLow` | D, A |
| REC-13 | Audio kept after transcription (jobs work on copies or read-only); `storage/retention.py`; `Repository.delete_audio` (D-5) | B |
| REC-14 | `audio/power.py` | A |
| TR-1 | `transcription/queue.py`, worker process | B |
| TR-2 | `TranscriptionEngine` protocol, `transcription/registry.py` | B |
| TR-3 | `transcription/local_engine.py`, `[engine.local]` settings | B |
| TR-4 | `transcription/remote_engine.py`, `[engine.remote]` settings, preset | B |
| TR-5 | `transcription.default_engine`, `fallback_order`; queue plan | B |
| TR-6 | Queue: private plan and guard before start; `Repository.update_meeting(is_private=True)` moves a waiting job; notice flag `upload_notice_accepted`; `ask_before_upload` and `needs_ok` (D-1); UI notice 3.11 | B, D |
| TR-7 | `JobParams` has no secrets; job folder holds 4 known files; token-free models; test checks the folder content | B |
| TR-8 | Queue: one remote slot | B |
| TR-9 | Queue state machine (8.3); audio never modified | B |
| TR-10 | `TranscriptResult`, `segments.words` | B |
| TR-11 | `transcription.language`; job script step 3 | B |
| TR-12 | `JobQueueControl.enqueue(engine, model)`; `Repository.save_transcript` replaces in one transaction; UI warning (D-4) | B, D |
| TR-15 | `JobInfo` in `MeetingRow.active_job`; `engine_used`, `model_used` | B, D |
| SP-1 | Job script: mic segments are `me`; display name `general.user_name` | B |
| SP-2 | Job script diarization, sherpa-onnx | B |
| SP-3 | `Repository.rename_speaker`; MCP `rename_speaker`; UI dialog | B, C, D |
| SP-4 | `transcription.diarization = false` gives `others` | B |
| SP-7 | `app/voices.py`, `transcription/voices.py`; question on the meeting page; `ui/saved_voices.py` | B, D |
| ST-1 | `contracts/paths.py`; everything under the data folder (exceptions: section 14, point 1) | B |
| ST-2 | `meetings` table and related tables | B |
| ST-3 | FTS5 tables; `Repository.search` | B |
| ST-4 | WAL, transactions | B |
| ST-5 | `Repository.delete_meeting`, `delete_audio`; UI confirmations | B, D |
| ST-6 | `export/` | C |
| UI-1 | `ui/main_window.py`, `ui/meeting_list.py`; `Repository.list_meetings` | D, B |
| UI-2 | `ui/meeting_page.py` | D |
| UI-3 | `ui/playback.py`; `audio.MeetingAudio` | D, A |
| UI-4 | `Repository.update_meeting`, `update_segment_text` | D, B |
| UI-5 | `ui/settings/` | D |
| UI-6 | `ReasonCode`, `RecorderErrorCode`, `TestResult.code` map to texts in `ui/texts.py` | D |
| UI-7 | `ui/tray.py`, `app/autostart.py`; recorder is a separate process | D |
| AI-1 | `connector/server.py --stdio` | C |
| AI-2 | `connector/http_app.py`, `connector/http_process.py`, `[mcp.http]` settings | C |
| AI-3 | `connector/tools.py` | C |
| AI-4 | `connector/prompts.py` | C |
| AI-5 | `connector/setup_steps.py`; `ui/settings/assistants.py` | C, D |
| AI-6 | `connector/copy_for_ai.py`; button in `ui/meeting_page.py` | C, D |
| AI-8 | `mcp.allow_private`; tools filter | C |
| AI-9 | stdio server is its own process on the shared database | C, B |
| AI-10 | `storage/secrets.py` | B |
| SUM-1, SUM-3 | `connector/templates.py` | C |
| SUM-2 | `templates` table; `ui/settings/templates.py` | B, D |
| SUM-4 | `summaries` table (`template_*`, `author`, `created_at`) | B |
| SUM-5 | Citation format `[H:MM:SS]`; `ui/summaries_view.py` makes them links | C, D |
| CFG-1 | `storage/settings_store.py` | B |
| CFG-2 | `contracts/settings.py` | architect |
| CFG-3 | `Settings()` defaults; local engine default | all |
| CFG-4 | `JobQueueControl.test_engine`; `ConnectorService.test_stdio`, `test_http` | B, C |
| Q-1 | Section 3 | A, B |
| Q-2 | Nothing leaves the PC except: remote engine (job folder), HTTP connector, model downloads. No telemetry. | all |
| Q-6 | Protocols in `contracts/`; `pyaudiowpatch` and `pycaw` imported only in `audio/` | all |
| Q-7 | Section 12 | all |
| Q-8 | `storage/logging_setup.py` | B |

---

## 12. Test strategy

All tests run with `uv run pytest`, with no GPU, no network and no audio device (acceptance check 11). `tests/conftest.py` gives every test its own data folder under `.tmp/tests/` through `MEETMERGE_HOME`, switches secrets to the file backend, and sets `HF_HUB_OFFLINE=1`. Tests that need hardware, network or a real model are marked `hardware`, `network` or `slow` and are skipped unless asked for (`pytest -m hardware`).

| Owner | How to test without the real thing | Must-have tests |
|---|---|---|
| A | `FakeSource`: delivers scripted chunks at scripted times (a fake monotonic clock is injected into `TimelineClock`), including silence gaps, late bursts, a device that dies, a rate change. The recorder runs in-process (`create_recorder(isolate=False)`) on fake sources. | Equal file lengths with long gaps; burst does not shift audio by more than the tolerance; pause/resume; device change event and continued recording; silence warning on and off; disk-full stop keeps files; kill a child process mid-recording, then `recover_folder` gives a result with under 5 s missing; header repair; finalize is repeatable and verifies; `MeetingAudio.read` on WAV and FLAC. One `hardware` test repeats spike 02. |
| B | `FakeEngine` with scripted outcomes (`ok`, `EngineError(no_gpu)`, crash, slow, bad result). The queue takes an injectable clock and an injectable "start worker" function so tests need no subprocess for the state machine; a few tests use the real worker process with `FakeEngine`. The remote engine is tested with a **fake command**: a small Python script used as the template (`python fake_gpu_job.py ...`) that copies inputs, runs `job.py` with a stub model or just writes a result, and exits with a chosen code (0, 75, 124, 1). | Every transition of 8.3; one remote slot; private meeting never reaches a remote engine (also when made private while queued); `needs_ok` flow; retry timing; fallback; app-closed recovery; job folder contains exactly the allowed files and `params.json` has no secret; exit-code table of 9.4; `result_from_json` rejects bad files; repository: all methods, cascade deletes, search, 1,000-meeting list under 1 s, two processes writing at once; settings round trip keeps unknown keys; broken settings file. `job_script` logic (speaker assignment, merging) with stub transcribe/diarize functions. One `slow` test runs `tiny` on the bundled sample. |
| C | In-memory MCP client from the SDK against `build_server`, on a repository filled by helper functions. HTTP: the real ASGI app with `httpx.ASGITransport` (no socket), plus one test with the real child process on a free port. | Every tool: shapes equal the `*Json` types; registered tool names equal `MCP_TOOLS`; private filter on and off; writes refused when off; paging of long transcripts; prompts follow template edits; 401 without token, 200 with; Host check; stdio child process answers `list_meetings` and prints nothing else on stdout; export formats; Copy for AI size. |
| D | `pytest-qt` with `QT_QPA_PLATFORM=offscreen`; `FakeRecorder`, a fake `JobQueueControl`, a real repository in the temp folder, `FakeEngine`. `AppServices` is tested without Qt. | `AppServices`: start/stop creates a meeting and queues a job; start failure removes the row; start-up recovery; data-folder change refused while recording. UI: state table 4.1 against fake recorder events; status badges of 4.2 against fake jobs; playback disabled while recording; settings save and reload. |
| Tester | Acceptance checks 1 to 10 on the target PC, by hand or with `hardware`/`network` tests. | Especially: unplug the headset during a recording; a 3-hour recording; one real remote job. |

---

## 13. Differences from `docs/UI-SPEC.md` (this document wins)

| # | UI spec says | Architecture says | What the UI developer does |
|---|---|---|---|
| 1 | Remote command placeholders `{audio} {out} {job} {minutes} {gpu} {model}` | `{inputs} {pips} {out} {job} {minutes} {gpu} {model}`; required: `{inputs}`, `{out}`, `{job}` | Show the list from `contracts.settings.REMOTE_PLACEHOLDERS`; validate with `REMOTE_REQUIRED_PLACEHOLDERS`. |
| 2 | Status "Sending audio {p}%" for remote uploads | The gpu-job preset cannot report upload progress. Stage `uploading` exists but is not used by the preset. | Keep the badge; expect `waiting_gpu` ("Waiting for a GPU") to cover waiting, upload and install. `progress` may be `None`: show a busy bar. |
| 3 | Start with Windows: on (guess) | Default **off**; the app should not change Windows start-up without being asked | Offer the tick on the first-run screen. |
| 4 | One silence-warning tick for both streams | Two settings (D-9): `warn_system_silence` (on), `warn_mic_silence` (off), one shared seconds value | Two ticks, one spin box. |
| 5 | Local model list: tiny, base, small, medium, large-v3 | Add `large-v3-turbo`; the box is editable (any faster-whisper model name works) | Add the entry. Sizes (tiny and base from memory, the rest read from Hugging Face): tiny about 75 MB, base about 145 MB, small 480 MB, medium 1.5 GB, large-v3-turbo 1.6 GB, large-v3 3.1 GB. |
| 6 | Precision options include "Balanced (float16)" | float16 only works on a GPU. On this PC only int8 and float32 are usable. | Keep the options; `auto` picks int8 on CPU. |
| 7 | Web connector section | Two extra settings: `mcp.http.allow_token_in_url` (for ChatGPT web) and `mcp.allow_writes` | Add two ticks with a risk line; texts to be agreed with the designer. |
| 8 | Test connector / Test web connector result ids | `TestResult.code` is the id in lower case without `TEST_` (for example `http_port_used`) | Map code to text. |
| 9 | Meeting status list | `MeetingStatus` has one extra value `saving` (between stop and FLAC ready, normally a few seconds) | Show it like "Saving…". |
| 10 | Job reasons | Two extra codes: `upload_declined`, `cancelled` | Add two texts. |
| 11 | Remote tab | Extra advanced fields: pip packages, cancel command | Show under "Command (advanced)". |
| 12 | Data folder default *(arch)* | `%USERPROFILE%\MeetMerge` | - |
| 13 | Local "Test this PC" downloads the model with progress | Progress comes as `Progress(stage=preparing, fraction=...)` | - |

---

## 14. Requirements that cannot be met exactly as written

1. **ST-1 "Nothing is stored anywhere else."** Three small things must live outside the data folder: the pointer file that says where the data folder is (`%LOCALAPPDATA%\MeetMerge\home.txt`), the secrets in Windows Credential Manager (required by AI-10), and the "start with Windows" registry entry. No meeting data is outside the folder. Downloaded models are inside it (`models/`).
2. **AI-2 with ChatGPT on the web.** The requirement says the HTTP server "requires a secret token". ChatGPT on the web accepts only OAuth or no authentication, and only a public https address (section 15). A bearer token cannot be entered there. The design offers the token as part of the address (`/t/<token>/mcp`, off by default). This works but is weaker than a header: the address can end up in the logs of the tunnel service. A real OAuth server inside the app would be the proper answer and is a larger piece of work; I recommend it only if ChatGPT web turns out to be important. **The supervisor should decide: accept the address token, or drop ChatGPT web from version 1 and rely on ChatGPT desktop (stdio) and Copy for AI.**
3. **REC-4 on a power cut.** "At most 5 seconds" holds for an app crash (measured 0.5 s). For a sudden power loss it depends on the disk honouring `fsync`; on a normal SSD it holds, but it cannot be proven from here.
4. **TR-3 device "GPU" on the target PC.** Today the GPU cannot be used at all: the installed NVIDIA driver (496.76) is too old for the CUDA 12 runtime that ctranslate2 4.9.5 needs, and the CUDA and cuDNN libraries are not installed. Even with them, 2 GB fits only `small` (and maybe `medium` int8). The setting exists and `auto` falls back to the CPU; "Test this PC" reports the reason.
5. **CFG-3 "works after install with no configuration".** True, but the first transcription needs the internet once to download the `small` model (480 MB) and the speaker models (36 MB). Without internet the job waits with reason `local_download`.
6. **Q-5 and the owner's wish for accuracy.** `small` on the CPU is the only local model with bearable speed here (about 20 minutes for one hour of speech in one stream). `large-v3` on this CPU would take roughly 2 to 3 hours per hour of speech (estimated, not measured). Good accuracy therefore means the remote engine. The default engine stays local because of CFG-3.
7. **SP-2 quality.** Speaker separation was only tested on two clean synthetic voices. On real meetings with overlapping speech it will make mistakes; SP-3 and SP-5 are the remedy.

---

## 15. Outside facts checked on the web (25 December 2026)

"Read" means stated on the page. Pages were read through a research assistant; quotes are as it reported them.

**ChatGPT and custom MCP servers**

- Where: `chatgpt.com/plugins`, plus button, "Add custom MCP server"; developer mode no longer has to be switched on first. Read: https://developers.openai.com/apps-sdk/deploy/connect-chatgpt , https://help.openai.com/en/articles/12584461
- Reach: the server must be "reachable through a public HTTPS endpoint" or through OpenAI's own Secure MCP Tunnel (needs an OpenAI Platform API key). ChatGPT cannot reach localhost or a home network. No tunnel product is recommended by name. Read: https://developers.openai.com/apps-sdk/deploy/connect-chatgpt , https://developers.openai.com/api/docs/guides/secure-mcp-tunnels
- Transports: SSE and streamable HTTP. Read: https://developers.openai.com/api/docs/guides/developer-mode
- Authentication in the ChatGPT screen: "OAuth, No authentication, and OAuth or no authentication". No field for a static token or custom header. Read: https://developers.openai.com/api/docs/guides/developer-mode , https://developers.openai.com/apps-sdk/build/auth
- Plans: the help page names Business, Enterprise and Edu on the web; individual plans are unclear and reports disagree. **Not confirmed for Free, Go, Plus, Pro.** https://help.openai.com/en/articles/12584461 , https://community.openai.com/t/feature-request-enable-custom-mcp-server-connections-for-individual-chatgpt-plans/1418205
- Tools: read and write tools both work; tools without `readOnlyHint` need the user's confirmation. `search` and `fetch` with fixed shapes are needed only for deep research and company knowledge. Read: https://developers.openai.com/api/docs/mcp
- ChatGPT desktop app: shares the Codex configuration and supports local stdio servers and HTTP servers with a bearer token (`~/.codex/config.toml`, keys `command`, `args`, `url`, `bearer_token_env_var`). The page does not name Windows. Read: https://learn.chatgpt.com/docs/extend/mcp.md . On this PC `~/.codex/config.toml` exists, so Codex is installed; the connection itself was not tried.
- OpenAI Responses API: the token goes in the `authorization` field of the `mcp` tool. Read: https://developers.openai.com/api/docs/guides/tools-connectors-mcp

**Claude**

- Claude Desktop, local stdio server: `claude_desktop_config.json`, key `mcpServers` with `command`, `args`, `env`; full quit and restart needed. Documented Windows path `%APPDATA%\Claude\`. Read: https://modelcontextprotocol.io/docs/develop/connect-local-servers . **Verified on this PC:** the file is at `%LOCALAPPDATA%\Claude-Data\claude_pzs8sxrjxfjjc\claude_desktop_config.json` and does not exist under `%APPDATA%\Claude\` (Store install). The official docs do not describe this path; community reports do: https://github.com/anthropics/claude-code/issues/26073
- Claude custom connectors (remote HTTP): added at `claude.ai/customize/connectors`; Claude connects from Anthropic's cloud, so the server needs a public address; a pasted key sent as `Authorization: Bearer` is supported. Read: https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp
- Claude Code: `claude mcp add [--scope user|project|local] <name> -- <command>`; HTTP: `claude mcp add --transport http <name> <url> --header "Authorization: Bearer <token>"`; `.mcp.json` entries `{"command": ...}` or `{"type": "http", "url": ..., "headers": {...}}`. Read: https://code.claude.com/docs/en/mcp . Claude Code connects from this PC, so `http://127.0.0.1:8765/mcp` should work (inferred; the page's examples are https).
- MCP: current specification revision 2026-07-28; Python SDK `mcp` 2.4.1; `FastMCP` renamed `MCPServer`; DNS-rebinding protection on by default for localhost. Read: https://modelcontextprotocol.io/specification/latest , https://py.sdk.modelcontextprotocol.io/migration/ , https://py.sdk.modelcontextprotocol.io/run/deploy/index.md . Verified by installing and running.

**faster-whisper**

- Version 1.2.1, needs ctranslate2 4.x; GPU needs CUDA 12 and cuDNN 9; no ffmpeg needed (PyAV bundles its own libraries). Read: https://github.com/SYSTRAN/faster-whisper . Verified: installs and runs on Python 3.12 here.
- Model names: `tiny`, `base`, `small`, `medium`, `large-v1`, `large-v2`, `large-v3`, `large` (= large-v3), `large-v3-turbo`, `turbo`, `distil-large-v3`, `distil-large-v3.5`, plus `.en` variants. Read: https://github.com/SYSTRAN/faster-whisper/blob/master/faster_whisper/utils.py
- Download sizes: small 0.48 GB, medium 1.53 GB, large-v3 3.09 GB, large-v3-turbo 1.62 GB. Read: Hugging Face file lists, e.g. https://huggingface.co/Systran/faster-whisper-large-v3
- CPU speed, int8:

| Model | Source | Speed |
|---|---|---|
| small | README benchmark, i7-12700K, 8 threads | 13 min of audio in 1 min 42 s (0.13 x real time), 1.5 GB RAM |
| small | **Measured here**, i7-8700K, 4 threads, beam 5, word times | **0.34 x real time** |
| tiny | **Measured here** | 0.09 x real time |
| medium | Published tests: about 3 x slower than small | Estimate for this PC: about 1 x real time |
| large-v3 | Published tests: about 5 to 6 x slower than small | Estimate for this PC: 2 to 3 x real time |
| large-v3-turbo | No published x86 CPU numbers found | Estimate: between small and medium, about 0.7 to 1 x real time |

  Estimates are mine and must be measured before they are shown to the user. "Test this PC" measures the real speed and says how long one hour would take.

**sherpa-onnx**

- Version 2.0.4 has Windows wheels for Python 3.12 (verified by installing). Models are plain GitHub release files, no token: segmentation https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2 (6 MB, MIT licence file inside, verified by downloading) and embeddings under https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models (the spelling is theirs). Default embedding: `3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx` (30 MB). **Licence of the embedding models not confirmed** (the release page says each model has its own licence).
- GPU wheels for Linux exist outside PyPI (`sherpa-onnx==2.0.4+cuda12.cudnn9` from https://k2-fsa.github.io/sherpa/onnx/cuda.html ). The design uses the normal CPU wheel in the remote job too: diarization of one hour takes about 6 minutes on a CPU, and it avoids one more thing that can break.

---

## 16. Risks

| # | Risk | What to do |
|---|---|---|
| R-1 | Device change and Bluetooth behaviour (REC-6) could not be tested. Bluetooth headsets often switch to a low-quality mode when their microphone opens, which changes the sample rate mid-stream. | Tester: unplug, switch default device, and use a Bluetooth headset during a recording, early in stage 1. The design reopens the device on any stream death. |
| R-2 | ChatGPT web cannot send a token (section 14, point 2). | Supervisor decision. |
| R-3 | Remote job: proven once, on 25 December 2026, with a Colab T4 and 29.8 minutes of synthetic speech (one stream): 1413 s in total, of which 1075 s job time (about 646 s Whisper large-v3, 393 s speaker separation on the CPU). Word errors 0.4 %, 1.7 % of the words with the wrong speaker, nearly all of them the first word after a speaker change. Open: an L4 has never been free; real speech; a meeting longer than about 95 minutes would pass the 60-minute limit on a T4. | Upload in parts and the pip package `nvidia-cublas-cu12` are needed on Colab; both are in place. Meetings longer than 45 minutes are now split (section 9.5); proven on 25 December 2026 with the same clip as two T4 jobs: 1450 s in total (1413 s as one job), 1 word of 3528 missing, both speakers with the same name in both parts, 1.3 % of the words with the wrong speaker (always a lone "Yes," right after a speaker change). |
| R-4 | Cancelling a remote job: ending `wsl.exe` from Windows may not reach gpu-job, and a GPU could stay on. The preset's `cancel_command` is untested. | Test with a real job. Until then the UI should say that a cancelled remote job may run to its end. gpu-job also switches off forgotten machines at its next start. |
| R-5 | The default microphone on this PC currently gives pure silence (muted headset). The owner may record meetings with an empty "Me" stream and not notice, because the microphone silence warning is off by default (D-9). | Done in 0.3.0: one warning when the microphone has given no sound since the start, and a note on the meeting page afterwards. |
| R-6 | The app's own keep-alive silence, or its test tone, is not in the recording as sound, but **anything else the PC plays is**: notification sounds, music. | Tell the user in the first-run text. |
| R-7 | On loudspeakers the microphone also hears the other people, so their words appear twice (SP-6 is "should"). | Done in 0.3.0 (`remove_echo` in `transcription/job_script.py`): words of the microphone that repeat the meeting sound within 1 s, three or more in a row, are left out; when in doubt a word is kept. Tested with computer-made echo only, not with real loudspeakers. |
| R-8 | Whisper invents text on silent or noisy audio. | `vad_filter` on; fully silent streams are skipped; "doubtful passages" section in the template. |
| R-9 | Two apps writing one SQLite file on a network or cloud-synced folder can corrupt it. | Settings text: the data folder must be on a local disk, not in OneDrive or on a network share. |
| R-10 | PySide6 with all add-ons is a large install (about 600 MB). | Accepted for version 1. Later: `PySide6-Essentials` plus only the multimedia add-on. |
| R-11 | Version pins are exact; `mcp` 2.x is young and changes fast. | Keep the pins and `uv.lock`; upgrade on purpose, with the connector tests. |
| R-12 | Hugging Face downloads without a token are rate-limited. | The model is downloaded once and cached; the remote job downloads once per job (3 GB for large-v3, about 1 to 2 minutes on Colab, estimated). |

---

## 17. Skeleton that exists now

- `pyproject.toml` (Python 3.12, exact versions, all verified to install and import here), `uv.lock`, `.gitignore`, `README.md`.
- `src/meetmerge/contracts/` complete and importable. `src/meetmerge/{audio,storage,transcription,connector,export,ui,app}/__init__.py` with the owner written in each. Placeholder entry points `app/main.py`, `connector/server.py`, `transcription/worker.py`, `transcription/job_script.py`.
- `tests/conftest.py` (temp data folder for every test) and `tests/contracts/test_contracts.py` (5 tests: data folder from the environment variable, schema and search work, default settings, result round trip, tool list).
- Verified: `uv sync` succeeds, `uv run python -c "import meetmerge"` works, `uv run pytest` passes.
- `spikes/` kept as described in section 2. The project is not a git repository yet.

## 18. Installing and updating

Code: `updates/` (standard library only), `app/update_model.py` (state for the UI), `install.ps1`, `.github/workflows/release.yml`.

A release on GitHub has three files: the app's wheel, `requirements.txt` (every package with its checksum; the first line names the Python version) and `install.ps1`. The installed copy looks like this:

```
%LOCALAPPDATA%\Programs\MeetMerge
  uv.exe, python\, cache\     uv, its Python and its package cache
  versions\0.2.0\            one complete environment per version; the file .ready is written last
  current                     a junction to the version in use
```

1. `install.ps1` gets uv (fixed version and checksum) and the wheel, and runs `python -m meetmerge.updates install` from the wheel. Installing and updating are the same code.
2. `Install.install` downloads the wheel and `requirements.txt`, checks size and SHA-256 against GitHub's answer, builds `versions\<new>`, and installs with `--require-hashes`.
3. The new version runs `python -m meetmerge.updates self-test`, which loads every part of the app and prints its version.
4. Only then `current` moves to the new version. A failure before that deletes the new folder and changes nothing in use.
5. "Restart to update" starts `current\Scripts\meetmerge-gui.exe`. It does nothing while a meeting is being recorded.
6. At the next start, old versions are removed, except the newest older one and any that a program (such as a connected assistant) still uses.
7. **Going back.** `Go back to version X` in Settings, About, and in the message shown when the app cannot start, moves `current` to that kept older version (`switch_back`). It is refused when that version cannot open the database version in use. If that version does not know the recycle bin, the meetings in it are restored first, because it would show them as normal meetings.

Shortcuts, "Start with Windows" and the assistants' settings use paths through `current` (`updates.stable_path`), so an update never changes them. A copy that runs from the source code shows new versions but does not install them.

The checksums protect against damaged files. They come from GitHub together with the files, so the update is as safe as the GitHub account that publishes it. Releases are not signed with a certificate.

Setting: `general.check_updates` (default true): ask GitHub at start and every 6 hours. Environment variables for tests: `MEETMERGE_UPDATE_API`, `MEETMERGE_INSTALL_DIR`.
