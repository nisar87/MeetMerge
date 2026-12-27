"""The settings schema: every key, its type and its default (CFG-1, CFG-2, CFG-3).

The file is `<data folder>/settings.toml`. Each dataclass below is one TOML table, each field one key.
Owner B implements loading/saving (`storage/settings_store.py`) against the `SettingsStore` protocol.
A missing key means "use the default". Unknown keys are kept on save (tomlkit) but ignored.

Secrets are NOT in this file (AI-10). They are in the SecretStore under these names:
    SECRET_MCP_HTTP_TOKEN, SECRET_SUMMARY_API_KEY, SECRET_SPEECH_API_KEY
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Protocol

SETTINGS_VERSION = 2  # 2: a new default for diarization.cluster_threshold (the old one stood in every saved file)

SECRET_MCP_HTTP_TOKEN = "mcp_http_token"
SECRET_SUMMARY_API_KEY = "summary_api_key"
SECRET_SPEECH_API_KEY = "speech_api_key"

ENGINE_LOCAL = "local"
ENGINE_REMOTE = "remote"
ENGINE_SPEECH_API = "speech_api"  # later-S, TR-14

DEVICE_FOLLOW_DEFAULT = ""  # empty device id = follow the Windows default (REC-8)

# Preset "Google Colab L4 via gpu-job". Split into arguments with shlex (posix rules), run WITHOUT a shell,
# with the job folder as working directory. All paths in it are relative file names without spaces.
GPU_JOB_PRESET_ID = "gpu-job-colab"
# Stops only the gpu-job that was started in the same folder (the command runs in the job folder): other projects may have
# their own. "[.]" keeps the search from finding itself.
GPU_JOB_PRESET_CANCEL = "wsl -e sh -c 'for p in $(pgrep -f [.]local/bin/gpu-job); do [ /proc/$p/cwd -ef . ] && kill -INT $p; done'"
GPU_JOB_PRESET_CANCEL_V1 = "wsl pkill -INT -f .local/bin/gpu-job"  # up to 0.3.0: stopped every gpu-job on the PC
GPU_JOB_PRESET_COMMAND = "wsl ~/.local/bin/gpu-job --max {minutes} --gpu {gpu} {inputs} {pips} --out {out} {job}"
REMOTE_PLACEHOLDERS = ("{minutes}", "{gpu}", "{inputs}", "{pips}", "{out}", "{job}", "{model}")
REMOTE_REQUIRED_PLACEHOLDERS = ("{inputs}", "{out}", "{job}")


@dataclass(slots=True)
class GeneralSettings:  # [general]
    user_name: str = "Me"  # SP-1
    start_with_windows: bool = False  # UI-7. Off by default: the app must not change Windows by itself
    theme: str = "dark"  # 'dark' | 'light' | 'system' (D-12: dark is the default)
    hotkey: str = ""  # REC-11 (later-S). Qt key sequence text, '' = none
    consent_reminder: bool = False  # REC-12 (later-S)
    check_updates: bool = True  # ask GitHub for a newer version at start and every 6 hours; installs nothing by itself


@dataclass(slots=True)
class RecordingSettings:  # [recording]
    system_device_id: str = DEVICE_FOLLOW_DEFAULT  # Windows endpoint id of the output device
    system_device_name: str = ""  # only to show '{name} (not connected)'
    mic_device_id: str = DEVICE_FOLLOW_DEFAULT
    mic_device_name: str = ""
    sample_rate: int = 16000  # stored rate of both streams. 16000 | 24000 | 48000. Mono, 16-bit
    keepalive_silence: bool = True  # play silence to the output device so loopback never stops (see ARCHITECTURE 5.2)
    align_tolerance_ms: int = 100  # a stream may differ from the clock by this much before it is corrected
    flush_seconds: float = 1.0  # journal flush interval; data loss on a crash is at most this (REC-4)
    warn_system_silence: bool = True  # D-9
    warn_mic_silence: bool = False  # D-9
    silence_warn_seconds: int = 60  # REC-9, 10..600
    silence_threshold_db: float = -60.0  # peak below this counts as silence
    isolate_process: bool = True  # run the recorder in its own process (Q-1)
    max_hours: float = 12.0  # safety stop for a forgotten recording


@dataclass(slots=True)
class StorageSettings:  # [storage]
    retention_days: int = 0  # 0 = keep audio forever (REC-13)
    disk_warn_gb: float = 2.0  # warn before recording below this (REC-10)
    backup_daily: bool = True  # every day: the text inside the data folder, and everything in backup_folder (ST-8)
    backup_folder: str = ""  # full path, usually on another disk; "" = none chosen
    disk_stop_mb: int = 500  # stop safely while recording below this. Shown in the UI as text, not editable


@dataclass(slots=True)
class TranscriptionSettings:  # [transcription]
    default_engine: str = ENGINE_LOCAL  # TR-5, CFG-3
    fallback_order: list[str] = field(default_factory=lambda: [ENGINE_LOCAL])  # ticked engines, in order, default first
    max_attempts: int = 3  # TR-9, 1..10
    retry_minutes: int = 30  # TR-9, 1..240
    after_retries: str = "fallback"  # 'fallback' | 'wait'
    language: str = "auto"  # 'auto' or a Whisper language code such as 'en', 'ur', 'de' (TR-11)
    diarization: bool = True  # SP-4
    max_speakers: int = 0  # 0 = find the number automatically
    remember_voices: bool = False  # SP-7. Off by default: a voice is personal data
    vocabulary: list[str] = field(default_factory=list)  # TR-13; passed as Whisper hotwords
    auto_transcribe: bool = True  # queue a job when a recording stops
    defer_local_while_recording: bool = True  # do not START a local job while recording (Q-1)
    upload_notice_accepted: bool = False  # D-1: set when the user accepts the 'audio leaves this PC' notice
    ask_before_upload: bool = False  # D-1: every remote job waits in NEEDS_OK


@dataclass(slots=True)
class LocalEngineSettings:  # [engine.local]   (TR-3)
    model: str = "small"  # tiny | base | small | medium | large-v3 | large-v3-turbo | any faster-whisper name or folder
    device: str = "auto"  # 'auto' | 'cpu' | 'cuda'. auto = cuda only if it loads and the model fits, else cpu
    compute_type: str = "auto"  # 'auto' | 'int8' | 'int8_float16' | 'float16' | 'float32'. auto = int8
    cpu_threads: int = 0  # 0 = physical cores minus 2, at least 2
    beam_size: int = 5
    vad_filter: bool = True  # skip silence; also prevents invented text on a silent stream
    word_timestamps: bool = True  # TR-10


@dataclass(slots=True)
class RemoteEngineSettings:  # [engine.remote]   (TR-4)
    preset: str = GPU_JOB_PRESET_ID  # GPU_JOB_PRESET_ID | 'custom'
    command: str = GPU_JOB_PRESET_COMMAND
    input_flag: str = "--in"  # {inputs} becomes: --in mic.flac --in system.flac --in params.json
    pip_flag: str = "--pip"  # {pips} becomes:   --pip faster-whisper --pip sherpa-onnx ...
    pip_packages: list[str] = field(default_factory=lambda: ["faster-whisper==1.2.1", "sherpa-onnx==2.0.4", "soundfile", "nvidia-cublas-cu12==12.9.3.13"])
    gpu: str = "L4"
    max_minutes: int = 60  # 5..600. Above 60 with the Colab preset the UI warns (owner's rule)
    model: str = "large-v3"  # Q-5
    compute_type: str = "float16"
    no_gpu_exit_codes: list[int] = field(default_factory=lambda: [75])
    timeout_exit_codes: list[int] = field(default_factory=lambda: [124, 137])
    part_minutes: int = 0  # longer meetings are sent as several jobs of this length. 0 = three quarters of max_minutes
    extra_wait_minutes: int = 250  # the command may wait for its turn (gpu-job waits up to 4 h) before we kill it
    cancel_command: str = GPU_JOB_PRESET_CANCEL  # run when a remote job is cancelled, so the tool can switch its GPU off. '' = just end the process


@dataclass(slots=True)
class SpeechApiSettings:  # [engine.speech_api]   (later-S, TR-14)
    base_url: str = ""
    model: str = ""


@dataclass(slots=True)
class DiarizationSettings:  # [diarization]   (SP-2). Models download without any token (TR-7)
    segmentation_url: str = (
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/"
        "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
    )
    embedding_url: str = (
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
        "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
    )
    cluster_threshold: float = 0.8  # smaller = more speakers. Used when max_speakers is 0. Only the first pass: job_script.refine_turns then joins the labels of one person
    min_duration_on: float = 0.3
    min_duration_off: float = 0.5
    threads: int = 0  # 0 = same rule as engine.local.cpu_threads


@dataclass(slots=True)
class McpHttpSettings:  # [mcp.http]   (AI-2, D-2, D-3)
    enabled: bool = False
    port: int = 8765  # 1024..65535
    allow_remote: bool = False  # False: bind 127.0.0.1 and check the Host header. True: bind 0.0.0.0, no Host check
    allow_token_in_url: bool = False  # also accept  /t/<token>/mcp  for clients that cannot send a header (ChatGPT web)
    # The token itself is in the SecretStore (SECRET_MCP_HTTP_TOKEN), created the first time HTTP is enabled.


@dataclass(slots=True)
class McpSettings:  # [mcp]
    allow_private: bool = False  # AI-8
    allow_writes: bool = True  # save_summary, rename_speaker, update_meeting
    transcript_page_chars: int = 60000  # get_transcript returns at most this much text per call
    http: McpHttpSettings = field(default_factory=McpHttpSettings)


@dataclass(slots=True)
class SummarySettings:  # [summary]   (later-S, AI-7)
    auto_enabled: bool = False
    provider: str = "anthropic"  # 'anthropic' | 'openai' | 'openai_compatible'
    base_url: str = ""
    model: str = ""
    template_slug: str = "default"
    include_private: bool = False


@dataclass(slots=True)
class CopySettings:  # [copy_ai]   (AI-6, D-7)
    default_template_slug: str = "default"
    large_chars: int = 120000  # above this the UI warns that the paste is large


@dataclass(slots=True)
class EngineSettings:  # [engine]
    local: LocalEngineSettings = field(default_factory=LocalEngineSettings)
    remote: RemoteEngineSettings = field(default_factory=RemoteEngineSettings)
    speech_api: SpeechApiSettings = field(default_factory=SpeechApiSettings)


@dataclass(slots=True)
class Settings:
    """The whole settings file. `Settings()` is the complete set of defaults."""

    version: int = SETTINGS_VERSION
    general: GeneralSettings = field(default_factory=GeneralSettings)
    recording: RecordingSettings = field(default_factory=RecordingSettings)
    storage: StorageSettings = field(default_factory=StorageSettings)
    transcription: TranscriptionSettings = field(default_factory=TranscriptionSettings)
    engine: EngineSettings = field(default_factory=EngineSettings)
    diarization: DiarizationSettings = field(default_factory=DiarizationSettings)
    mcp: McpSettings = field(default_factory=McpSettings)
    summary: SummarySettings = field(default_factory=SummarySettings)
    copy_ai: CopySettings = field(default_factory=CopySettings)


class SettingsStore(Protocol):
    """Implemented by storage/settings_store.py (owner B). One instance per process."""

    def load(self) -> Settings:
        """Read settings.toml. Missing file or keys give defaults. A broken file is renamed to
        settings.broken-<time>.toml, defaults are returned, and `last_load_problem()` says so."""
        ...

    def save(self, settings: Settings) -> None:
        """Validate, then write atomically (temp file + os.replace). Raises SettingsError on invalid values."""
        ...

    def last_load_problem(self) -> str | None: ...

    def subscribe(self, callback: Callable[[Settings], None]) -> Callable[[], None]:
        """Call `callback` after every successful save in this process. Returns an unsubscribe function."""
        ...


class SecretStore(Protocol):
    """Implemented by storage/secrets.py (owner B). Backends: Windows Credential Manager (keyring), and a
    file backend used only by tests (MEETMERGE_SECRET_BACKEND=file -> <home>/.test-secrets.json).
    The credential name includes a hash of the data folder, so two data folders never share secrets."""

    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None: ...
