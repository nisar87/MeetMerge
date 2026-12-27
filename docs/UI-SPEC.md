# MeetMerge: UI Specification

> **Style update, 25 December 2026:** the look and window layout were redesigned (dark theme, one window with a sidebar, new Overview page; Jobs and Settings are pages). Where this document shows the old light, multi-window layout, the app is right. States, wording and behaviour below still apply.

Version 1.0, 25 December 2026. Companion to `docs/REQUIREMENTS.md` (source of truth) and `docs/ARCHITECTURE.md`.

This document tells the desktop UI developer what to build in PySide6 (Qt widgets). Requirement IDs (REC-9, TR-6 and so on) are given so each element can be traced. Where this document names a technical default that the architecture also defines (port number, model name, template placeholders), **the architecture wins**; those places are marked *(arch)*.

Priority tags used here: **[v1]** = build now (an M requirement). **[later-S]** = a "should have": leave room, do not build. **[later-L]** = do not build, do not leave room.

---

## 1. Design principles

1. **Recording state is never in doubt.** At any moment the user can see, without reading, whether the app is recording: a red filled circle in the tray, a running timer, and two moving level meters. Each state differs in shape and in words, not only in colour.
2. **One main action per place.** The tray and the recording panel have one large button (Start, then Stop). Everything else is smaller and quieter.
3. **Short, plain words.** The user is not a native English speaker. Use common words, short sentences, no idioms, no jargon ("Speaker" and "Microphone", not "loopback" and "capture device"). Technical terms appear only in Settings, each with a one-line explanation.
4. **Problems say what to do next.** Every warning and error has two parts: what happened, and what the user can do. The audio is always safe, and messages say so when a job fails.
5. **Works with no setup; settings stay out of the way.** The app records and transcribes on first run with defaults. Settings are a separate window that the user never has to open.

---

## 2. Visual system

Flat style: solid fills, 1px borders, no gradients, no shadows, no animation other than the ones listed in 2.7. All of it is done with one application stylesheet (QSS) generated from the token table below, plus two small custom-painted widgets (level meter, transcript row delegate).

### 2.1 Colour tokens

Implement as a Python dict per theme; build the QSS by string substitution. Never write a hex value inside a widget.

| Token | Light | Dark | Used for |
|---|---|---|---|
| `bg.window` | `#F5F6F8` | `#1B1D21` | Window background, list pane |
| `bg.surface` | `#FFFFFF` | `#24272C` | Cards, inputs, transcript, dialogs |
| `bg.subtle` | `#ECEEF2` | `#2E3238` | Hover row, neutral badge, table header |
| `bg.selected` | `#DCE8FB` | `#1F3A63` | Selected row, playing transcript line |
| `border` | `#C9CED6` | `#3A3F47` | Dividers, card outlines (decorative) |
| `border.strong` | `#7A828F` | `#7C8592` | Input, checkbox and button outlines |
| `text.primary` | `#1B1F26` | `#F1F3F5` | Body text, titles |
| `text.secondary` | `#4A5361` | `#B4BBC6` | Dates, hints, captions, times |
| `text.disabled` | `#8A919C` | `#6E7681` | Disabled controls only |
| `accent` | `#1D5FD0` | `#6FA8FF` | Primary button fill, links, focus ring |
| `accent.hover` | `#174EAD` | `#8DBAFF` | Primary button hover |
| `accent.on` | `#FFFFFF` | `#0B1A33` | Text on accent fill |
| `rec` | `#C42B1C` | `#FF6B5E` | Recording dot, Stop button fill, error icon |
| `rec.on` | `#FFFFFF` | `#2A0603` | Text on `rec` fill |
| `ok.icon` | `#1A7F37` | `#4CC26A` | Success icon, meter normal zone |
| `ok.bg` / `ok.text` | `#E3F4E6` / `#0F5B23` | `#16351F` / `#8FE0A2` | "Ready" badge |
| `warn.icon` | `#9A6700` | `#F2B824` | Warning icon, paused bars, meter high zone |
| `warn.bg` / `warn.text` | `#FFF4CE` / `#6B4A00` | `#3D2F00` / `#FFD76A` | Warning banner and badge |
| `err.bg` / `err.text` | `#FDE7E9` / `#8E1B13` | `#442726` / `#FFB3AD` | Error banner and badge |
| `info.bg` / `info.text` | `#E1ECFB` / `#123F8C` | `#1F3A63` / `#BBD6FF` | "In progress" badge, info banner |
| `neutral.bg` / `neutral.text` | `#ECEEF2` / `#4A5361` | `#2E3238` / `#B4BBC6` | "Waiting" badge, tags |
| `meter.track` | `#DDE1E7` | `#3A3F47` | Empty part of level meter |

Speaker name colours (text on `bg.surface`). Assigned in order; "Me" always gets the first; after the eighth, start again.

| # | Speaker | Light | Dark |
|---|---|---|---|
| 0 | Me | `#1D5FD0` | `#6FA8FF` |
| 1 | Speaker 1 | `#8A3FA0` | `#D49BE8` |
| 2 | Speaker 2 | `#0B6E6E` | `#5CCFCF` |
| 3 | Speaker 3 | `#A0481A` | `#F0A070` |
| 4 | Speaker 4 | `#5B5BB5` | `#A9A9F5` |
| 5 | Speaker 5 | `#7A6200` | `#D9BE4A` |
| 6 | Speaker 6 | `#A12C5D` | `#F291B8` |
| 7 | Speaker 7 | `#3D6B1F` | `#9CD67A` |

Speaker colour is decoration. The name is always written out, so nothing depends on telling the colours apart.

### 2.2 Contrast check (WCAG 2.1 AA)

Computed with the WCAG relative-luminance formula. Text needs 4.5:1; icons, control outlines and meter fills need 3:1.

| Pair | Light | Dark | Needs |
|---|---|---|---|
| `text.primary` on `bg.window` / `bg.surface` / `bg.selected` | 15.3 / 16.5 / 13.4 | 15.2 / 13.5 / 10.2 | 4.5 |
| `text.secondary` on `bg.window` / `bg.surface` / `bg.subtle` / `bg.selected` | 7.2 / 7.8 / 6.7 / 6.3 | 8.7 / 7.8 / 6.7 / 5.9 | 4.5 |
| `accent` (link text) on `bg.surface` / `bg.window` | 5.8 / 5.4 | 6.2 / 7.0 | 4.5 |
| `accent.on` on `accent` / `accent.hover` | 5.8 / 7.7 | 7.2 / 8.8 | 4.5 |
| `rec.on` on `rec` | 5.7 | 6.7 | 4.5 |
| `rec` on `bg.surface` | 5.7 | 5.4 | 3 (icon) |
| `warn.text` on `warn.bg` | 7.3 | 9.5 | 4.5 |
| `warn.icon` on `warn.bg` / `bg.surface` | 4.4 / 4.9 | 7.3 / 8.3 | 3 (icon) |
| `err.text` on `err.bg` | 7.7 | 7.9 | 4.5 |
| `rec` (error icon) on `err.bg` | 4.8 | 4.8 | 3 (icon) |
| `ok.text` on `ok.bg` | 7.2 | 8.5 | 4.5 |
| `ok.icon` on `bg.surface` | 5.1 | 6.6 | 3 (icon) |
| `info.text` on `info.bg` | 8.3 | 7.7 | 4.5 |
| `neutral.text` on `neutral.bg` | 6.7 | 6.7 | 4.5 |
| `border.strong` on `bg.surface` / `bg.window` | 3.9 / 3.6 | 4.0 / 4.5 | 3 |
| Meter green / amber / red on `meter.track` | 3.9 / 3.7 / 4.3 | 4.7 / 5.9 / 3.8 | 3 |
| Speaker colours on `bg.surface` (lowest of the eight) | 5.8 | 6.2 | 4.5 |

Rules that follow from the numbers:
- `warn.icon` is for icons only. Never use it for text on a light background. Warning text uses `warn.text` on `warn.bg`, or `text.primary`.
- `border` (1.6:1) is decorative only. Anything the user must find (input edge, checkbox, button edge) uses `border.strong`.
- `text.disabled` is used only on disabled controls, which WCAG exempts.

### 2.3 Type

Font: **Segoe UI** (ships with Windows; do not bundle a font). Fallback list in QSS: `"Segoe UI", "Segoe UI Variable", Arial, sans-serif`. Sizes in px in QSS (Qt 6 scales them for high-DPI screens).

| Token | Size / weight | Used for |
|---|---|---|
| `type.timer` | 28px / 600 | Recording timer |
| `type.title` | 20px / 600 | Meeting title on meeting page, dialog titles |
| `type.subtitle` | 16px / 600 | Section headings in Settings, panel headings |
| `type.body` | 14px / 400 | Everything else, including transcript text |
| `type.body-strong` | 14px / 600 | Speaker names, list titles, button text |
| `type.caption` | 12px / 400 | Dates, times, hints under fields, badges |
| `type.mono` | 13px Consolas | Commands, config snippets, paths, token |

Nothing is smaller than 12px. Transcript rows use 1.4 line spacing (set in the delegate with `QTextOption`/`QTextBlockFormat`; QSS cannot set line height). Digits in the timer and time columns must not jiggle: Segoe UI digits are fixed-width, so no extra work.

### 2.4 Spacing, size, radius

| Token | Value | Used for |
|---|---|---|
| `space.1` | 4px | Icon to its label, badge padding (vertical) |
| `space.2` | 8px | Between related controls, row padding |
| `space.3` | 12px | Inside cards and banners |
| `space.4` | 16px | Page margins, between groups |
| `space.6` | 24px | Between sections in Settings |
| `radius.control` | 4px | Buttons, inputs, badges, banners |
| `radius.card` | 8px | Cards, the recording panel |
| `size.control` | 32px high | Buttons, inputs, combos |
| `size.main-button` | 40px high, min 120px wide | Start / Stop |
| `size.icon` | 16px in buttons and lists, 20px in banners | |
| `size.icon-button` | 32 x 32px | Icon-only buttons |
| `size.row` | 56px meeting list row; transcript rows grow with text, min 36px | |
| `focus.ring` | 2px solid `accent`, 1px offset | Every focusable control |

Window sizes: main window default 1100 x 720, minimum 900 x 560. Recording panel pop-up fixed 360 x (content). Settings 820 x 600, minimum 760 x 540. Dialogs 440px wide unless noted.

### 2.5 Buttons

| Kind | Look | Used for |
|---|---|---|
| Primary | `accent` fill, `accent.on` text, no border | The one main action in a window or dialog |
| Record | `rec` fill, `rec.on` text, 40px high | Start recording, Stop |
| Secondary | `bg.surface` fill, 1px `border.strong`, `text.primary` | Other actions |
| Quiet | No fill or border until hover (`bg.subtle`); `text.primary` | Icon buttons, toolbar items |
| Danger | Secondary look with `err.text` text and trash icon; in a confirm dialog it becomes `rec` fill | Delete |
| Link | `accent` text, underlined on hover and on focus | "Open Settings", "Show log" |

Hover = one step darker fill. Pressed = two steps. Disabled = `bg.subtle` fill, `text.disabled`. Use `QPushButton` with a dynamic property, for example `btn.setProperty("kind", "primary")`, and select on it in QSS: `QPushButton[kind="primary"] {...}`.

### 2.6 Icons

Use **Lucide** (https://lucide.dev, ISC licence, free to bundle; keep its LICENSE file in `assets/icons/`). Copy only the SVG files listed below into `assets/icons/`. They are line icons with `stroke="currentColor"`. Load each with a helper that replaces `currentColor` with the token colour and renders through `QSvgRenderer` to a `QIcon` at 16, 20, 24 and 32px, cached per theme. Stroke width 2 (Lucide default).

Lucide names below are from the current set; older releases use `alert-triangle`, `alert-circle`, `check-circle` for the first three in the status row.

| Purpose | Lucide file |
|---|---|
| Microphone stream | `mic` |
| Speaker (system sound) stream | `headphones` |
| Pause / Resume | `pause` / `play` |
| Stop | `square` (rendered filled) |
| Warning / Error / Success / Info | `triangle-alert` / `circle-alert` / `circle-check` / `info` |
| Private / not private | `lock` / `lock-open` |
| Search / clear | `search` / `x` |
| Settings | `settings` |
| Edit | `pencil` |
| Delete | `trash-2` |
| Copy | `copy` |
| Export | `download` |
| Re-transcribe / retry | `refresh-cw` |
| Waiting | `clock` |
| Transcribing on this PC | `monitor` |
| Sending to remote | `cloud-upload` |
| Tag | `tag` |
| Person (speaker rename) | `user` |
| Open folder | `folder-open` |
| Open link | `external-link` |
| More actions | `ellipsis` |
| Menu arrow / expand | `chevron-down` / `chevron-right` |
| Move up / down (fallback order) | `arrow-up` / `arrow-down` |
| Add | `plus` |
| Show / hide secret | `eye` / `eye-off` |
| Skip back / forward 10 s | `rotate-ccw` / `rotate-cw` |
| Volume | `volume-2` |
| Connector | `plug` |
| Summary | `file-text` |
| Notes | `notebook-pen` |
| Recovered recording | `life-buoy` |
| Jobs | `list-checks` |

Three shapes are drawn by the app, not taken from Lucide: the record dot (filled circle), the tray icons (2.8) and the application icon.

No emoji anywhere. Every icon-only button has a tooltip and an accessible name (section 6).

### 2.7 Motion

Only these, all trivial in Qt:
- Level meters repaint 20 times a second.
- The record dot beside the timer blinks: visible 1.0 s, hidden 0.5 s (`QTimer`). The tray icon does **not** blink.
- Busy jobs use `QProgressBar` (range 0-0 when the percentage is unknown).
- No fades, no slides. Banners and dialogs appear at once.

### 2.8 Tray icon

Drawn by the app with `QPainter` into 16, 20, 24 and 32px pixmaps (or shipped as an `.ico` per state). Each state has its own **shape**. All have a 1px outline in the opposite tone so they read on both light and dark taskbars.

| State | Shape | Colour | When | Tooltip ID |
|---|---|---|---|---|
| Idle | Hollow ring (circle outline, 2px) | Taskbar foreground (white on dark, `#1B1F26` on light) | Not recording, no jobs | `TRAY_TIP_IDLE` |
| Recording | Solid filled circle | `#E5372B` | Recording, all well | `TRAY_TIP_REC` |
| Recording, needs a look | Solid filled circle with a small triangle at bottom right | Circle `#E5372B`, triangle `#F2B824` with dark outline | Recording with a silence or disk warning | `TRAY_TIP_REC_WARN` |
| Paused | Two solid vertical bars | `#F2B824` | Recording paused | `TRAY_TIP_PAUSED` |
| Working | Hollow ring with three dots inside in a row | Taskbar foreground | Not recording; a transcription job is running or waiting | `TRAY_TIP_WORKING` |
| Error | Solid triangle with "!" cut out | `#F2B824` triangle, dark "!" | Not recording; something needs the user (job failed, recording stopped by disk) | `TRAY_TIP_ERROR` |

Priority when several apply: Recording states > Paused > Error > Working > Idle. Recording always wins, because that is what the user checks during a meeting.

---

## 3. Screens and dialogs

Structure of the app:

```
Tray icon ──left click──► Recording panel (small pop-up near the tray)
    │
    └──right click──► Tray menu ──► Main window / Jobs / Settings / Quit

Main window
 ├─ Recording panel (same widget, docked across the top)
 ├─ Left:  Meeting list (search, filters)
 ├─ Right: Meeting page (header, Transcript | Summaries | Notes, player bar)
 └─ Bottom status strip (jobs summary, messages)

Separate windows: Settings, Transcription jobs.   Dialogs: see 3.9 to 3.17.
```

The recording panel is **one widget class** (`RecordingPanel`) used in two hosts: a `Qt.Tool | Qt.FramelessWindowHint` pop-up shown from the tray, and a strip at the top of the main window. Both are views of the same recorder state, so they can never disagree.

### 3.1 Tray icon and tray menu  [v1: REC-7, UI-7]

Behaviour:
- **Left click**: show or hide the recording pop-up (3.2), placed above the tray, right-aligned to the screen edge with a 12px gap. It hides when it loses focus, **except while recording with a warning showing**, when it stays until the user closes it.
- **Double click**: open the main window.
- **Right click**: the menu below (`QMenu` on `QSystemTrayIcon`).
- The app starts with no window, only the tray icon (UI-7). On the first run only, the first-run window opens (3.9).
- Closing the main window hides it; the app keeps running. The first time, show tray message `TRAY_MSG_STILL_RUNNING`.

Menu when idle:

```
┌────────────────────────────────┐
│ ●  Start recording             │   bold (default action)
├────────────────────────────────┤
│    Open MeetMerge       │
│    Transcription jobs (2)      │   count only when > 0
│    Settings                    │
├────────────────────────────────┤
│    Quit                        │
└────────────────────────────────┘
```

Menu when recording (first line is a disabled status line):

```
┌────────────────────────────────┐
│ Recording  00:42:17            │   disabled, updates every second
├────────────────────────────────┤
│ ■  Stop recording              │   bold
│ ❙❙ Pause                       │   becomes "▶ Resume" when paused
├────────────────────────────────┤
│    Open MeetMerge       │
│    Transcription jobs (2)      │
│    Settings                    │
├────────────────────────────────┤
│    Quit                        │
└────────────────────────────────┘
```

Tray messages (`QSystemTrayIcon.showMessage`) are used for things that happen while no window is open: recording started, recording stopped and saved, silence warning, device changed, disk stop, transcript ready, job needs attention. Text in 5.9. Clicking a tray message opens the relevant place (the recording pop-up, or the meeting).

**Quit** while recording asks first (3.16). Quit while jobs are waiting shows no dialog; jobs continue next time (status message `QUIT_JOBS_NOTE` is shown as a tray message before exit).

### 3.2 Recording panel  [v1: REC-7, REC-9; later-S: REC-12 consent]

Idle:

```
┌──────────────────────────────────────────────────┐
│  Ready to record                                 │
│                                                  │
│  🎧 Speaker     Headphones (Jabra Evolve)         │
│     ▕████████░░░░░░░░░░░░░░░░▏  Sound detected    │
│  🎤 Microphone  Microphone (Jabra Evolve)         │
│     ▕███░░░░░░░░░░░░░░░░░░░░░▏  Sound detected    │
│                                                  │
│  ☐ Private (keep on this PC)                     │
│                                                  │
│  [ ●  Start recording ]                          │
└──────────────────────────────────────────────────┘
```

Recording:

```
┌──────────────────────────────────────────────────┐
│  ● Recording                          00:42:17   │
│                                                  │
│  🎧 Speaker     Headphones (Jabra Evolve)         │
│     ▕██████████████░░░░░░░░░░▏  Sound detected    │
│  🎤 Microphone  Microphone (Jabra Evolve)         │
│     ▕░░░░░░░░░░░░░░░░░░░░░░░░▏  No sound          │
│                                                  │
│ ┌──────────────────────────────────────────────┐ │
│ │ ⚠ No sound from your microphone for 1 min.   │ │
│ │   If you are speaking, check the microphone. │ │
│ │   Recording continues.     [Audio settings]  │ │
│ └──────────────────────────────────────────────┘ │
│                                                  │
│  ☑ Private (keep on this PC)                     │
│                                                  │
│  [ ■  Stop ]        [ ❙❙ Pause ]                 │
└──────────────────────────────────────────────────┘
```

(The 🎧 and 🎤 marks stand for the `headphones` and `mic` icons.)

In the main window the same widget is laid out in one row, about 96px high:

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ ● Recording  00:42:17   🎧 Headphones (Jabra…) ▕██████░░░░▏ Sound detected   ☑ Private │
│ [■ Stop] [❙❙ Pause]     🎤 Microphone (Jabra…) ▕░░░░░░░░░░▏ No sound                   │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ ⚠ No sound from your microphone for 1 min. If you are speaking, check the microphone.  │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

Widgets:

| Widget | Type | Notes |
|---|---|---|
| State line | `QLabel` with dot icon | Text and dot from the state table (4.1). Blinking dot only in Recording. |
| Timer | `QLabel`, `type.timer` | `HH:MM:SS`. Hidden when idle. Counts recorded time; stops while paused. |
| Device name x2 | `QLabel`, `type.body`, elided in the middle | Real device name from Windows. Tooltip shows the full name. If "follow Windows default" is on, the name is still the real device. |
| Level meter x2 | Custom `LevelMeter(QWidget)` | See below. **Live even when idle**, so the user can check before the meeting. |
| Level word x2 | `QLabel`, `type.caption` | `Sound detected` / `No sound` / `Too loud` / `Paused`. This is the non-colour signal. |
| Warning area | `Banner` (QFrame: icon + text + optional button) | Zero, one or two banners. Order: disk, device changed, speaker silence, microphone silence. |
| Private tick | `QCheckBox` | Can be changed before and during recording, and later on the meeting page. Tooltip `REC_PRIVATE_TIP`. |
| Consent tick | `QCheckBox` | **[later-S]** Only if the consent reminder setting is on. See 3.2.1. |
| Start / Stop | `QPushButton[kind="record"]` | Same button, changes text and icon. Default button of the panel. |
| Pause / Resume | `QPushButton[kind="secondary"]` | Hidden when idle. |

**Level meter.** 12px high, full width of its column (min 160px), 2px radius. Maps -60 dBFS (empty) to 0 dBFS (full). Fill colour by zone: up to -12 dB `ok.icon`; -12 to -3 dB `warn.icon`; above -3 dB `rec`. A 2px peak-hold tick stays at the highest level for 1.5 s. Level word: `No sound` when the peak has been under -50 dBFS for 2 s; `Too loud` when above -3 dBFS in the last 2 s; otherwise `Sound detected`. Accessible name "Speaker level" / "Microphone level"; accessible value is the level word.

**Silence warning (REC-9).** Each stream has its own timer. When a stream has been "No sound" for the configured time (default 60 s) during Recording:
1. A warning banner appears in the panel (`REC_WARN_SILENT_SPK` or `REC_WARN_SILENT_MIC`).
2. The tray icon changes to "Recording, needs a look".
3. A tray message is shown once for that silent period.

The banner and tray state clear by themselves as soon as sound returns. Recording never stops because of silence. The wording is calm on purpose: silence is normal when nobody is talking, or when the user is only listening.

**Device change (REC-6).** An info banner (`REC_INFO_DEVICE_CHANGED`) shows for 15 s, the device name label updates, and a tray message is shown. Not an error.

**Start.** Click → check disk (3.13) → (later-S: consent reminder) → state Starting (button disabled, up to 2 s) → Recording. If it cannot start, an error banner in the panel (`REC_ERR_*`) and the state returns to Ready.

**Stop.** No confirmation. Click → state Saving (both buttons disabled, text `REC_STATE_SAVING`) → the new meeting appears at the top of the list with status Waiting or Transcribing → panel returns to Ready. Status-bar message `REC_SAVED`. The meeting is auto-titled `Meeting, 25 Dec 2026, 14:30` and is selected in the list if the main window is open.

**Pause.** Timer stops, dot becomes two amber bars, meters go grey with word `Paused`, state text `Paused`. Nothing is recorded while paused. If paused for more than 5 minutes, show banner `REC_WARN_PAUSED_LONG` and a tray message once.

#### 3.2.1 Consent reminder  [later-S: REC-12]

When the setting is on, pressing Start opens a small dialog first:

```
┌─ Before you record ───────────────────────────────┐
│ Tell the other people that you are recording.     │
│ In many places this is required by law.           │
│                                                   │
│ ☐ Everyone knows about the recording              │
│                                                   │
│                    [ Cancel ]  [ Start recording ]│
└───────────────────────────────────────────────────┘
```

Start is enabled with or without the tick. The tick is stored with the meeting as "consent given" and shown in the meeting header as a small label. Leave a place for the tick in the data model; do not build the dialog in v1.

### 3.3 Main window: meeting list  [v1: UI-1, ST-3, TR-15]

```
┌─ MeetMerge ────────────────────────────────────────────────────────── _ □ x ┐
│ Ready to record   🎧 Headphones ▕███░░░▏ Sound detected   ☐ Private        ⚙      │
│ [● Start recording]  🎤 Microphone ▕██░░░░▏ Sound detected                        │
├───────────────────────────┬────────────────────────────────────────────────────────┤
│ 🔍 Search meetings      x │                                                        │
│ Show: [All         ▾]     │                                                        │
│ Tag:  [Any tag     ▾]     │              (Meeting page, see 3.4)                   │
├───────────────────────────┤                                                        │
│ Today                     │                                                        │
│ ┌───────────────────────┐ │                                                        │
│ │ Client call: pricing 🔒│ │                                                        │
│ │ 14:30 · 52 min        │ │                                                        │
│ │ [▓▓▓▓░░ Transcribing 60%]│                                                       │
│ └───────────────────────┘ │                                                        │
│  Weekly team meeting      │                                                        │
│  09:00 · 31 min  [✓ Ready]│                                                        │
│ Yesterday                 │                                                        │
│  Meeting, 24 Dec, 16:05   │                                                        │
│  16:05 · 1 h 12 min       │                                                        │
│  [⚠ Needs attention]      │                                                        │
│ ...                       │                                                        │
├───────────────────────────┴────────────────────────────────────────────────────────┤
│ 1 job running, 2 waiting   View jobs                              Saved "Client…"  │
└────────────────────────────────────────────────────────────────────────────────────┘
```

Layout: `QMainWindow`; central widget is a vertical layout of `RecordingPanel` and a `QSplitter` (list 320px default, min 260px, max 420px; meeting page takes the rest). The gear button (`settings` icon, top right of the recording strip) opens Settings. No menu bar.

List pane widgets:

| Widget | Type | Behaviour |
|---|---|---|
| Search box | `QLineEdit` with `search` icon and clear button, placeholder `LIB_SEARCH_PH` | Searches titles, tags, notes, transcripts and summaries (ST-3). Runs 300 ms after typing stops. Esc clears. |
| Show filter | `QComboBox` | `All`, `Ready`, `In progress`, `Needs attention`, `Private`. |
| Tag filter | `QComboBox` | `Any tag` + every tag in use. Hidden until at least one tag exists. |
| Meeting list | `QListView` + model + delegate (must stay fast with 1,000 rows, Q-4) | Newest first. Group headings: `Today`, `Yesterday`, `This week`, then month and year (`November 2026`). Headings are non-selectable rows. |
| Status strip | `QStatusBar` | Left: permanent label with jobs summary and a `View jobs` link (hidden when there are no jobs). Right: temporary messages, 5 s. |

One list row (56px, or 76px when it shows a progress bar or a search snippet):

```
 Title (body-strong, elided)                 🔒   <- lock only if private
 14:30 · 52 min                  [status badge]
 ▓▓▓▓▓▓░░░░  Transcribing on this PC  60%        <- only while a job is active
```

- Time is shown for Today and Yesterday; older rows show the date (`12 Nov`).
- Duration: `52 min`, `1 h 12 min`, under a minute `45 s`.
- Status badge: icon + word, colours from table 4.2. Tooltip gives the engine and, for problems, the reason.
- The meeting being recorded right now is pinned at the top with the red dot and `Recording` badge. Clicking it shows a simple page: "Recording in progress. The transcript will appear here after you stop."
- In search mode, the second line becomes a snippet with the match in bold: `…we need the **invoice** by Friday…`, and the count line above the list reads `LIB_SEARCH_COUNT`. Opening a result scrolls the transcript to the first match and highlights the matching rows with `warn.bg`.

Right-click on a row (and the Menu key): `Open`, `Rename`, `Mark private` / `Mark not private`, `Copy for AI`, `Export ▸`, `Transcribe again…`, `Delete…`.

Empty states (centred in the pane, icon 32px + text + optional button):

| Case | ID |
|---|---|
| No meetings yet | `LIB_EMPTY_NONE` with the Start button repeated below |
| Search has no results | `LIB_EMPTY_SEARCH` with `Clear search` link |
| Filter has no results | `LIB_EMPTY_FILTER` with `Show all` link |
| No meeting selected (right pane) | `MTG_EMPTY_NONE_SELECTED` |

### 3.4 Meeting page  [v1: UI-2, UI-3, UI-4, SP-3, SUM-4, SUM-5, AI-6, ST-5, ST-6, TR-12]

```
┌────────────────────────────────────────────────────────────────────────────────┐
│ Client call: pricing  ✎                                                        │
│ Fri 25 Dec 2026, 14:30 · 52 min · Transcribed on this PC (small)               │
│ 🏷 [client] [pricing] [+ Add tag]                    ☑ Private (keep on this PC)│
│                                                                                │
│ [ ⧉ Copy for AI ▾ ]   [ ⬇ Export ▾ ]   [ ⋯ More ▾ ]                            │
├────────────────────────────────────────────────────────────────────────────────┤
│ ⚠ This recording was interrupted and recovered. About 3 seconds may be missing.│  <- banners, if any
├────────────────────────────────────────────────────────────────────────────────┤
│  Transcript    Summaries (2)    Notes                                          │
│ ───────────                                                                    │
│  00:00:04   Me          Good afternoon. Can you hear me?                       │
│  00:00:09   Speaker 1   Yes, we can hear you. Let us start with the price.     │
│ ▌00:00:15   Speaker 2   Before that, one question. Is the support fee          │  <- playing line
│ ▌                       included in the yearly price?                      ✎   │
│  00:00:31   Me          Yes, support is included for the first year.           │
│  ── 00:12:40  Speaker device changed to "Speakers (Realtek)" ──                │  <- event row
│  00:12:44   Speaker 1   ...                                                    │
│                                                                                │
├────────────────────────────────────────────────────────────────────────────────┤
│ [▶]  [↺10] [↻10]   00:00:17 ━━━━━●━━━━━━━━━━━━━━━━━━ 00:52:08   1x ▾   🔊━━●━  │
│                                                         ☑ Follow playback      │
└────────────────────────────────────────────────────────────────────────────────┘
```

#### Header

| Element | Type | Behaviour |
|---|---|---|
| Title | `QLabel` (`type.title`) + pencil button | Click the pencil or press F2 with the title focused → becomes a `QLineEdit`. Enter saves, Esc cancels. Empty title is not allowed; restore the old one. |
| Info line | `QLabel`, `text.secondary` | Date, time, duration, then engine line from `MTG_ENGINE_*` (ST-2, TR-15). While a job runs, the engine part shows the live status instead. |
| Tags | Row of tag chips (`neutral.bg`, each with a small x) + `+ Add tag` quiet button | Add: inline `QLineEdit` with completion from existing tags; Enter adds; comma also adds. Click x to remove. |
| Private | `QCheckBox` | Same meaning as in the recording panel. Turning it **on** while the meeting is waiting for a remote job moves the job to this PC. Turning it **off** asks nothing. Tooltip `REC_PRIVATE_TIP`. |
| Consent label | `QLabel` caption "Consent given" | [later-S] |
| Copy for AI | Primary split button (`QToolButton`, `MenuButtonPopup`) | Click: copy transcript + default template (AI-6). Arrow: pick another template; `Copy transcript only`. Result: status message `COPY_AI_DONE`. Disabled with tooltip `COPY_AI_NO_TRANSCRIPT` until a transcript exists. |
| Export | Secondary button with menu | `Markdown (.md)`, `Plain text (.txt)`, `JSON (.json)`; [later-S] `Subtitles (.srt)`, `Word (.docx)`. Opens a save dialog with the title as file name. Result: `EXPORT_DONE` or `EXPORT_ERR`. |
| More | Quiet button with menu | `Transcribe again…` (3.14), `Open audio folder`, `Delete audio only…`, `Delete meeting…` (3.12). |

Banners under the header (only when they apply; newest on top; each can hold one action button):

| Case | Kind | ID |
|---|---|---|
| Recovered after a crash | warn | `MTG_BANNER_RECOVERED` |
| Recording stopped because disk was full | warn | `MTG_BANNER_DISK_STOP` |
| Transcription failed, needs the user | error | `MTG_BANNER_FAILED` + `[Try again]` `[Use this PC]` |
| Waiting to retry | info | `MTG_BANNER_RETRY` + `[Try now]` |
| Waiting for OK to upload | warn | `MTG_BANNER_NEEDS_OK` + `[Review]` |
| A new transcript is being made (old one still shown) | info | `MTG_BANNER_REDOING` |
| Audio was deleted (by the user or by the retention rule) | info | `MTG_BANNER_NO_AUDIO` |

#### Transcript tab

`QListView` with a model and a custom delegate (a 3-hour meeting has thousands of rows; do not create a widget per row).

Row: time (`text.secondary`, 72px column), speaker name (`type.body-strong` in the speaker's colour, 120px column, elided), text (wraps, takes the rest).

| Action | How | Result |
|---|---|---|
| Play from a line (UI-3) | Single click anywhere on the row, or Enter | Playback starts at that line's start time, both streams together. Row becomes the current row. |
| Current line | - | `bg.selected` background **and** a 3px `accent` bar at the left edge. Updates as audio plays. |
| Edit text (UI-4) | Double click the text, or F2, or the pencil shown on the selected row | Playback pauses. Row turns into a `QPlainTextEdit`. Enter saves, Shift+Enter new line, Esc cancels. An edited row shows a small "edited" caption after the time. |
| Rename speaker (SP-3) | Click the speaker name → menu `Rename speaker…` | Dialog 3.15. Applies to all of that speaker's lines in this meeting. |
| Merge speakers / move one line | Same menu | [later-S: SP-5] `Merge with…`, `This line was said by ▸` |
| Copy | Ctrl+C on selected rows; right-click `Copy line` | Copies `[00:00:15] Speaker 2: text`. |
| Event rows (REC-6) | - | Centred caption with rules either side; not clickable, not editable. Text from `EVT_*`. |

With **Follow playback** ticked, the view scrolls to keep the current line visible. Scrolling by hand un-ticks it; the user ticks it again to follow.

States of the tab:

| Meeting status | What the tab shows |
|---|---|
| Waiting / Transcribing / Sending | Centred: icon, `TRX_EMPTY_WORKING`, progress bar, engine line. The player bar already works. |
| Needs attention | Centred: `TRX_EMPTY_FAILED`, reason, `[Try again]` `[Use this PC]`. Player works. |
| Ready, but no speech found | `TRX_EMPTY_NO_SPEECH` |
| Ready | Rows |

#### Summaries tab

```
│  Transcript    Summaries (2)    Notes                                          │
│                ─────────────                                                   │
│ [Default summary · Claude · 25 Dec, 15:40      ▾]        [⧉ Copy] [🗑 Delete]  │
│ ────────────────────────────────────────────────────────────────────────────── │
│ Overview                                                                       │
│ The client asked about pricing and support. They need a quote by 8 January.    │
│                                                                                │
│ Questions                                                                      │
│ • Speaker 2 asked if the support fee is included. Answer: yes, first year.     │
│   [00:00:15]                                                                   │
│ Requirements                                                                   │
│ • Speaker 1: quote for 40 users, by 8 January. [00:14:02]                      │
│ ...                                                                            │
```

- Summary picker: `QComboBox`, newest first. Each item: `{template} · {author} · {date, time}` (SUM-4). Tab title shows the count.
- Body: read-only `QTextBrowser` rendering the summary's Markdown (`setMarkdown`).
- **Citations (SUM-5):** every `[HH:MM:SS]` or `[MM:SS]` in the summary is turned into a link (`accent`, underlined) when the text is loaded. Clicking it switches to the Transcript tab, scrolls to that time, makes that row current and starts playback. Handle with `anchorClicked`; set `setOpenLinks(False)`.
- `Copy` copies the summary as Markdown. `Delete` asks `SUM_DELETE_CONFIRM`.
- Summaries are written by an assistant; the app does not offer editing in v1.
- Empty state `SUM_EMPTY` explains the two ways to get one, with a `[Copy for AI]` button and a `[Connect an assistant]` link that opens Settings → AI assistants.
- [later-S: AI-7] a `[Write summary now]` button appears here only when the built-in summary API is set up.

#### Notes tab

One `QPlainTextEdit`, placeholder `NOTES_PH`. Saves by itself 1 s after typing stops and when focus leaves; caption `NOTES_SAVED` under the box. Plain text only.

#### Audio player bar

Always visible at the bottom of the meeting page, on all three tabs.

| Widget | Type | Notes |
|---|---|---|
| Play / Pause | Icon button 32px, `play` / `pause` | Space toggles when focus is not in a text field. |
| Back / forward 10 s | Icon buttons | Ctrl+Left / Ctrl+Right. |
| Position | `QLabel` `HH:MM:SS` | |
| Seek bar | `QSlider` horizontal | Click jumps to the place (subclass or style hint so a click does not only page-step). |
| Length | `QLabel` | |
| Speed | `QComboBox`: `0.75x`, `1x`, `1.25x`, `1.5x`, `2x` | Default 1x. |
| Volume | `QSlider`, 80px | |
| Follow playback | `QCheckBox` | Default on. |

If the audio is gone (`MTG_BANNER_NO_AUDIO`) the bar is disabled with tooltip `PLAYER_NO_AUDIO`. Starting a recording does not stop playback, but see section 9, point 6.

### 3.5 Transcription jobs window  [v1: TR-1, TR-8, TR-9, TR-15]

Opened from the status strip link and the tray menu. A normal non-modal window, 760 x 420.

```
┌─ Transcription jobs ──────────────────────────────────────────────────── _ □ x ┐
│ One remote job runs at a time. Others wait. Recording is never affected.       │
│                                                                                │
│ Meeting                 Engine       Status                      Try   Action  │
│ ────────────────────────────────────────────────────────────────────────────── │
│ Client call: pricing    This PC      ▓▓▓▓▓▓░░░░ Transcribing 60%  1/3  [Cancel]│
│ Weekly team meeting     Remote GPU   Waiting in line (1)          -    [Cancel]│
│ Meeting, 24 Dec, 16:05  Remote GPU   ⚠ Waiting to try again       2/3  [Try now]│
│                                        at 15:40. No GPU was free.      [Use this PC]│
│ Interview: Ali          Remote GPU   ⚠ Needs attention            3/3  [Try again]│
│                                        The remote job stopped          [Use this PC]│
│                                        with an error. [Details]                │
│ ────────────────────────────────────────────────────────────────────────────── │
│ ☐ Show finished jobs (last 7 days)                                   [ Close ] │
└────────────────────────────────────────────────────────────────────────────────┘
```

- `QTableView`, rows 44px (taller when there is a reason line). Double click a row opens the meeting.
- Status column: icon + label from table 4.2, with a `QProgressBar` when a percentage is known, a busy bar when it is not. The reason is a second line in `text.secondary`.
- `Details` opens a small read-only dialog with the technical message (last lines of the job's output; never transcript text) and a `Copy` button, for sending to someone who can help.
- Actions: `Cancel` (running or waiting; asks `JOB_CANCEL_CONFIRM`; the meeting becomes "Not transcribed"), `Try now` (skips the wait), `Try again` (resets the try count), `Use this PC` (moves the job to the Local PC engine).
- Empty state: `JOBS_EMPTY`.
- Private meetings show a lock beside the title and can never show "Remote GPU".

### 3.6 Settings window  [v1: UI-5, CFG-1 to CFG-4]

A `QDialog` (non-modal, one instance). Left: `QListWidget` with the page names. Right: `QStackedWidget`, each page in a `QScrollArea`. Bottom: button row.

```
┌─ Settings ──────────────────────────────────────────────────────────────── x ┐
│ ┌────────────────┐                                                           │
│ │ General        │   (page content)                                          │
│ │ Audio          │                                                           │
│ │ Transcription  │                                                           │
│ │ AI assistants  │                                                           │
│ │ Summary        │                                                           │
│ │   templates    │                                                           │
│ │ Storage        │                                                           │
│ │ About          │                                                           │
│ └────────────────┘                                                           │
├──────────────────────────────────────────────────────────────────────────────┤
│ You have changes that are not saved.                    [ Cancel ]  [ Save ] │
└──────────────────────────────────────────────────────────────────────────────┘
```

Rules for every page:
- **Save** writes all pages and keeps the window open; status text `SET_SAVED` for 3 s. **Cancel** (and the window x, and Esc) discards; if there are changes it asks `SET_DISCARD_CONFIRM`. Save is disabled until something changes.
- Each field has a visible label on the left or above, and when needed a one-line hint below in `type.caption`. Never placeholder-only labels.
- A field with a wrong value gets a 1px `rec` border, an error icon, and the message directly under it (`type.caption`, `err.text`). Save is refused, the page list shows a small error icon on that page, and focus moves to the first wrong field.
- A setting that cannot change during a recording (data folder, audio devices) is disabled while recording, with hint `SET_LOCKED_RECORDING`.
- **Test buttons** (CFG-4) test the values in the form now, saved or not. Pattern for all of them: button → button disabled and busy line `TEST_RUNNING` with a busy bar → result line under the button with icon + text: success (`circle-check`, `ok.text`) or failure (`circle-alert`, `err.text`, one sentence what is wrong + one sentence what to do, and a `Details` link for the technical text). A running test has a `Stop test` button.
- Headings: page title in `type.title`; groups use `type.subtitle` with `space.6` above. Use plain frames, not `QGroupBox` borders.

#### 3.6.1 General

```
General

Your name in transcripts   [ Me                    ]
                           Your own words are marked with this name.

☑ Start MeetMerge when Windows starts
  The app waits in the tray, next to the clock.

Theme                      [ Same as Windows ▾ ]            (later-S)
Hotkey to start and stop   [ Ctrl+Alt+R      ] [Clear]      (later-S)
☐ Remind me to tell people before I record                  (later-S)
```

| Setting | Control | Default | Req |
|---|---|---|---|
| Your name in transcripts | `QLineEdit`, 1 to 40 characters | `Me` | SP-1 |
| Start with Windows | `QCheckBox` | on *(guess, see section 9)* | UI-7 |
| Theme | `QComboBox`: Same as Windows / Light / Dark | Same as Windows | UI-8 [later-S] |
| Hotkey | `QKeySequenceEdit` + Clear | none | REC-11 [later-S] |
| Consent reminder | `QCheckBox` | off | REC-12 [later-S] |

v1 note on theme: build the stylesheet from tokens from day one and ship the light theme. Adding dark is then only the second token set and the Windows theme check.

#### 3.6.2 Audio

```
Audio

Speaker (what you hear)   [ Follow Windows default           ▾ ]
                          Now: Headphones (Jabra Evolve)
                          ▕████████░░░░░░░░░░▏ Sound detected      [ Play test sound ]

Microphone (what you say) [ Follow Windows default           ▾ ]
                          Now: Microphone (Jabra Evolve)
                          ▕███░░░░░░░░░░░░░░░▏ Sound detected

☑ Warn me when there is no sound for   [ 60 ] seconds

If headphones are unplugged during a meeting, recording continues on the
new Windows default device.
```

| Setting | Control | Default | Req |
|---|---|---|---|
| Speaker device | `QComboBox`: `Follow Windows default` + every output device | Follow Windows default | REC-1, REC-8 |
| Microphone | `QComboBox`: `Follow Windows default` + every input device | Follow Windows default | REC-2, REC-8 |
| Live meters | Two `LevelMeter` + level word | - | REC-9 |
| Play test sound | Secondary button; plays a 2-second tone on the chosen speaker so the speaker meter moves | - | CFG-4 spirit |
| Silence warning on/off and seconds | `QCheckBox` + `QSpinBox` 10 to 600 | on, 60 | REC-9 |

A chosen device that is not connected is shown as `{name} (not connected)` and hint `AUD_DEVICE_MISSING`. No microphone at all: hint `AUD_NO_MIC`; recording of the speaker stream still works.

#### 3.6.3 Transcription

The page has a `QTabWidget` with three tabs, because each engine has its own options: **General**, **This PC**, **Remote GPU**. ([later-S: TR-14] a fourth tab, **Speech API**.)

**Tab: General**

```
Use this engine first      [ This PC ▾ ]

If it does not work, try the next one in this list:
 ┌──────────────────────────────────────┐
 │ ☑ 1. This PC                         │  [↑] [↓]
 │ ☐ 2. Remote GPU                      │
 └──────────────────────────────────────┘
 Private meetings always use This PC.

When a job fails
 Try again   [ 3 ] times, waiting [ 30 ] minutes between tries.
 After that  (•) use the next engine in the list
             ( ) wait for me to decide

Language                   [ Detect automatically ▾ ]
                           Choose a language if most meetings are in one language.

☑ Separate the voices of other people (Speaker 1, Speaker 2 …)
  When off, all other people are shown as "Others".
☐ Remember voices and suggest names
  When you name a speaker, the voice is saved on this PC. …
[ Saved voices (3) ]

Special words              [ multi-line box, one word or name per line ]
```

| Setting | Control | Default | Req |
|---|---|---|---|
| Default engine | `QComboBox`: This PC / Remote GPU | This PC | TR-5, CFG-3 |
| Fallback order | `QListWidget` with checkboxes + up/down buttons (also Alt+Up / Alt+Down) | This PC ticked, Remote GPU unticked | TR-5 |
| Tries, minutes | Two `QSpinBox` (1 to 10; 1 to 240) | 3, 30 | TR-9 |
| After that | Two `QRadioButton` | use the next engine | TR-9 |
| Language | Editable-search `QComboBox`: `Detect automatically` + languages the engine supports | Detect automatically | TR-11 |
| Speaker separation | `QCheckBox` | on | SP-2, SP-4 |
| Special words | `QPlainTextEdit` | empty | TR-13 [later-S] |

The default engine is always first in the order and always ticked; the combo and the list stay in step. Ticking or choosing Remote GPU for the first time opens the "audio leaves this PC" notice (3.11).

**Tab: This PC**  (TR-3)

```
Transcribes on this computer. Free and private. Slower than a remote GPU.

Model size     [ small ▾ ]        Bigger is more accurate and slower.
                                  The model is downloaded the first time (about 480 MB).
Run on         [ Automatic ▾ ]    Automatic / Processor (CPU) / Graphics card (GPU)
Precision      [ Automatic ▾ ]    Automatic / Fast, less memory (int8) / Balanced (float16) / Exact (float32)

[ Test this PC ]
✓ Works. A 10-second sample took 14 seconds on the processor.
```

| Setting | Control | Default *(arch)* |
|---|---|---|
| Model size | `QComboBox`: tiny, base, small, medium, large-v3, each with download size and a plain note (`fastest`, `good`, `best, very slow on this PC`) | from architecture |
| Run on | `QComboBox` | Automatic |
| Precision | `QComboBox` | Automatic |

If the user picks a model that will not fit the graphics card, show warn hint `TRX_LOCAL_GPU_SMALL` and keep the choice allowed.

**Test this PC** loads the model (downloading it if needed, with progress) and transcribes a bundled 10-second sample. Results: `TEST_LOCAL_OK`, `TEST_LOCAL_DOWNLOAD_FAIL`, `TEST_LOCAL_NO_MEMORY`, `TEST_LOCAL_GPU_FAIL`, `TEST_LOCAL_OTHER`.

**Tab: Remote GPU**  (TR-4, TR-6, TR-7, TR-8)

```
Sends the audio to a remote GPU computer, runs the job there, and brings
the text back. Faster and more accurate for long meetings.

┌──────────────────────────────────────────────────────────────────────────┐
│ ⚠ With this engine, meeting audio leaves this PC.                        │
│   Private meetings are never sent. No passwords or keys are sent.        │
└──────────────────────────────────────────────────────────────────────────┘

Preset         [ Google Colab L4 (gpu-job) ▾ ]      Google Colab L4 (gpu-job) / Custom
GPU type       [ L4        ]
Time limit     [ 60 ] minutes
Model          [ large-v3 ▾ ]

Command  (advanced)                                        [ Reset to preset ]
┌──────────────────────────────────────────────────────────────────────────┐
│ wsl ~/.local/bin/gpu-job --max {minutes} --in {audio} --out {out} {job}  │
└──────────────────────────────────────────────────────────────────────────┘
You can use: {audio} {out} {job} {minutes} {gpu} {model}

☐ Ask me every time before audio is sent

[ Test remote GPU ]
✗ No GPU is free right now. This is not a setup problem. Try again later.
```

| Setting | Control | Default *(arch)* |
|---|---|---|
| Preset | `QComboBox` | Google Colab L4 (gpu-job) |
| GPU type | `QLineEdit` | L4 |
| Time limit | `QSpinBox` 5 to 600 | 60 |
| Model | Editable `QComboBox` | large-v3 (Q-5) |
| Command template | `QPlainTextEdit`, `type.mono`, 3 lines; read-only look until the user edits, which switches Preset to `Custom` | from preset |
| Placeholder list | `QLabel`; exact names come from the architecture | - |
| Ask every time | `QCheckBox` | off |

Validation: the template must contain the audio and output placeholders (`TRX_REMOTE_TPL_MISSING`). A time limit above 60 with the Colab preset shows warn hint `TRX_REMOTE_LIMIT_HINT`.

**Test remote GPU** runs the real command with the bundled 10-second sample (never a user's meeting). Before it starts, if the upload notice has not been accepted, show 3.11. The test can take a few minutes; show the steps as they happen: `TEST_REMOTE_STEP_SEND`, `TEST_REMOTE_STEP_RUN`, `TEST_REMOTE_STEP_GET`. Results: `TEST_REMOTE_OK`, `TEST_REMOTE_NO_WSL`, `TEST_REMOTE_NO_CMD`, `TEST_REMOTE_NO_GPU`, `TEST_REMOTE_BUSY`, `TEST_REMOTE_TIMEOUT`, `TEST_REMOTE_BAD_RESULT`, `TEST_REMOTE_OTHER`.

#### 3.6.4 AI assistants

One scrolling page with four numbered groups, simplest first.

```
AI assistants

An assistant such as Claude or ChatGPT can read your meetings and write
summaries. There are three ways. Use the one that suits you.

1  Copy and paste   (always works, no setup)
   Open a meeting and press "Copy for AI". Paste into any assistant.

2  Connect an assistant on this PC
   For Claude Desktop, Claude Code and other apps that support MCP.
   Nothing is opened to the network.

   Show steps for:  [ Claude Desktop | Claude Code | Other ]
   ┌────────────────────────────────────────────────────────────────────┐
   │ 1. Open Claude Desktop. Go to Settings, Developer, Edit Config.    │
   │ 2. Add this to the file, inside "mcpServers":                      │
   │    ┌──────────────────────────────────────────────────┐            │
   │    │ "meetmerge": {                            │  [ Copy ]  │
   │    │   "command": "C:\\...\\meetmerge-mcp.exe" │            │
   │    │ }                                                │            │
   │    └──────────────────────────────────────────────────┘            │
   │ 3. Close Claude Desktop completely and open it again.              │
   │ 4. Ask: "List my meetings."                                        │
   └────────────────────────────────────────────────────────────────────┘
   [ Test connector ]   ✓ Works. The connector can read 42 meetings.

3  Connect over a web address
   For ChatGPT and other assistants that connect to a URL.

   ☐ Turn on the web connector
   Address   http://127.0.0.1:8765/mcp                         [ Copy ]
   Port      [ 8765 ]
   Token     [ ••••••••••••••••••••• ] [👁] [ Copy ] [ New token ]
             Anyone with this token can read your meetings. Keep it secret.

   ☐ Let other devices connect (not only this PC)
   ┌────────────────────────────────────────────────────────────────────┐
   │ ⚠ ChatGPT can only connect to a public https address. To use it,   │
   │   you must put this address on the internet yourself, for example  │
   │   with a tunnel tool. Then anyone who learns the address and the   │
   │   token can read your meetings. Turn this off when you do not      │
   │   need it.                                                         │
   └────────────────────────────────────────────────────────────────────┘
   Show steps for:  [ ChatGPT | Other ]
   ( numbered steps with Copy buttons, as above )
   [ Test web connector ]

   ☐ Let assistants read private meetings
     Off: assistants cannot see meetings marked Private.

4  Let the app write summaries by itself   (optional, can cost money)   later-S
```

| Setting | Control | Default | Req |
|---|---|---|---|
| Steps tabs | `QTabBar` + `QTextBrowser` per client; each code block has its own `Copy` button; paths and port are filled in for this install | - | AI-1, AI-5 |
| Test connector | Starts the stdio server as a child process, asks it for the meeting list | - | CFG-4 |
| Web connector on/off | `QCheckBox` | off *(guess, see section 9)* | AI-2 |
| Address | Read-only `QLineEdit` (`type.mono`) + Copy | built from port *(arch)* | AI-2 |
| Port | `QSpinBox` 1024 to 65535 | *(arch)* | AI-2 |
| Token | `QLineEdit` in password mode + show/hide + Copy + New token | made at install | AI-2, AI-10 |
| Let other devices connect | `QCheckBox` | off; turning it on asks `AI_EXPOSE_CONFIRM` | AI-2 |
| Private meetings access | `QCheckBox` | off; turning it on asks `AI_PRIVATE_CONFIRM` | AI-8 |

- `New token` asks `AI_TOKEN_NEW_CONFIRM` (old connections stop working).
- When the web connector is off, everything under it in group 3 is disabled.
- While the web connector is on and "other devices" is on, the group title shows a warn badge `AI_BADGE_OPEN`.
- **Test connector** results: `TEST_MCP_OK`, `TEST_MCP_NO_START`, `TEST_MCP_NO_DATA`.
- **Test web connector** makes three calls and shows three lines: the server answers (`TEST_HTTP_UP`), a call without the token is refused (`TEST_HTTP_REFUSES`), a call with the token works (`TEST_HTTP_OK`). Failures: `TEST_HTTP_PORT_USED`, `TEST_HTTP_NOT_RUNNING`, `TEST_HTTP_OPEN_NO_TOKEN`.
- The ChatGPT steps start with one honest line: `AI_CHATGPT_NOTE`. The exact ChatGPT steps must be checked against ChatGPT's current rules when this is built (requirements, section 9).

Group 4, **[later-S: AI-7]**. Do not build in v1. Layout reserved:

```
   ☐ Write a summary after each transcript
   Provider   [ Anthropic ▾ ]     Anthropic / OpenAI / Other (OpenAI-compatible)
   Address    [ https://…  ]      only for "Other"
   API key    [ ••••••••• ] [👁]  Stored safely by Windows, not in a file.
   Model      [            ]
   Template   [ Default summary ▾ ]
   ⚠ This uses the provider's paid service. You pay the provider for each summary.
   Private meetings are not sent unless you allow it:  ☐ Also summarise private meetings
   [ Test summary service ]
```

#### 3.6.5 Summary templates  [v1: SUM-1, SUM-2, SUM-3, AI-4]

```
Summary templates

A template tells the assistant what to write. Every assistant gets the same
template, so every summary has the same shape.

┌───────────────────────┐  Name   [ Default summary                    ]
│ ★ Default summary     │
│   Client requirements │  ┌───────────────────────────────────────────┐
│   Interview notes     │  │ Write a summary of this meeting.          │
│   Stand-up            │  │ ## Overview                               │
│                       │  │ 2 to 4 sentences …                        │
│                       │  │ ## Questions asked                        │
│                       │  │ Who asked, what, and the answer if given… │
│                       │  │ …                                         │
│ [+ New] [Copy] [Delete]│ └───────────────────────────────────────────┘
└───────────────────────┘  [ Use as default ]   [ Restore original text ]
```

| Element | Type | Behaviour |
|---|---|---|
| Template list | `QListWidget` | The default has a star icon and the word "(default)" in its accessible name. |
| New / Copy / Delete | Secondary buttons | New makes "New template" with the built-in structure as a start. Delete asks `TPL_DELETE_CONFIRM`. Built-in templates cannot be deleted (button disabled, tooltip `TPL_BUILTIN_TIP`); the default cannot be deleted until another is made default. |
| Name | `QLineEdit` | Must be unique and not empty (`TPL_NAME_EMPTY`, `TPL_NAME_USED`). |
| Text | `QPlainTextEdit`, `type.mono`, word wrap on | Free text. Hint under it: `TPL_TEXT_HINT` (citations format). |
| Use as default | Secondary button | The default is what `Copy for AI` uses on a plain click. |
| Restore original text | Link button, built-in templates only | Asks `TPL_RESTORE_CONFIRM`. |

Built-in in v1: **Default summary** only (SUM-1, with the style rules of SUM-3). The other three names in the wireframe are examples of what a user might add.

#### 3.6.6 Storage  [v1: ST-1, REC-10, REC-13, ST-8]

```
Storage

Data folder    D:\MeetMerge                  [ Change… ] [ Open folder ]
               All recordings, transcripts and settings are here. Nothing is stored anywhere else,
               except a backup if you choose a folder for it below.
               Used: 12.4 GB in 86 meetings.   Free on this disk: 148 GB.

Keep audio     (•) Forever
               ( ) Delete audio after [ 90 ] days
               Transcripts and summaries are always kept.

Low disk space
 Warn me before recording when free space is below   [ 2 ] GB
 Recording stops safely by itself when free space is below 500 MB.

Backup
 [x] Back up every day
 Backup folder  E:\                           [ Choose… ]
                [ Back up everything now ]
                Last backup: Fri 25 Dec 2026, 14:30
```

| Setting | Control | Default | Req |
|---|---|---|---|
| Data folder | Read-only path label + `Change…` (folder dialog) + `Open folder` | *(arch)* | ST-1, CFG-2 |
| Retention | Two `QRadioButton` + `QSpinBox` 1 to 3650 | Forever | REC-13 |
| Warn below | `QDoubleSpinBox` 0.5 to 100 GB | 2 GB *(guess)* | REC-10 |
| Stop limit | Text only, not a setting | 500 MB *(arch)* | REC-10 |
| Back up every day | Checkbox | On | ST-8 |
| Backup folder | Read-only path + `Choose…` (folder dialog) | None | ST-8 |
| Back up everything now | Button. Asks for the folder the first time and saves it. No dialog while it runs: the percentage is on the page and the app can be used. A failure is shown in red under the button; the tray tells it at most once a day, after 3 days without a good backup | - | ST-8 |

`Change…` opens the dialog in 3.17. Choosing "Delete audio after N days" shows `STO_RETENTION_CONFIRM` on Save, with the number of meetings whose audio would be deleted now.

#### 3.6.7 About

```
About

MeetMerge   version 1.0.0

Your meetings stay on this PC. The app sends nothing anywhere unless you
turn on the Remote GPU engine, the web connector, or the summary service.
The app collects no usage data.

Data folder   D:\MeetMerge                      [ Open folder ]
Log files     D:\MeetMerge\logs                 [ Open folder ]
              Logs never contain what was said in meetings.

Licences of the open-source parts                     [ Show ]
```

### 3.7 Banner component

Used in the recording panel, meeting page and settings. A `QFrame` with: 20px icon, text (wraps), optional one button on the right, optional close x.

| Kind | Background / text | Icon |
|---|---|---|
| info | `info.bg` / `info.text` | `info` |
| warn | `warn.bg` / `warn.text` | `triangle-alert` in `warn.icon` |
| error | `err.bg` / `err.text` | `circle-alert` in `rec` |
| ok | `ok.bg` / `ok.text` | `circle-check` in `ok.icon` |

Padding `space.3`, radius `radius.control`, 1px border in the icon colour.

### 3.8 Messages: which channel to use

| Situation | Channel |
|---|---|
| Result of a click in a visible window (saved, copied, exported) | `QStatusBar` message, 5 s |
| A state that lasts and belongs to one place | Banner in that place |
| Something that happened while no window is open | Tray message; also a banner where it belongs |
| A choice that cannot be undone or sends data away | Modal dialog with two clear buttons |

Never use a modal dialog only to say that something worked.

### 3.9 First run  [v1: CFG-3]

Shown once, when no settings file exists. One window, 520 x 480, not a wizard. Closing it with x is the same as pressing the main button. Everything on it is optional.

```
┌─ Welcome to MeetMerge ─────────────────────────────── x ┐
│                                                                │
│  MeetMerge is ready. You do not need to set up anything.│
│                                                                │
│  Sound check                                                   │
│  🎧 Speaker     Headphones (Jabra Evolve)                      │
│     ▕████████░░░░░░░░░░▏ Sound detected    [ Play test sound ] │
│  🎤 Microphone  Microphone (Jabra Evolve)                      │
│     ▕███░░░░░░░░░░░░░░░▏ Sound detected    Say something.      │
│                                                                │
│  Your name in transcripts   [ Me              ]                │
│  ☑ Start when Windows starts                                   │
│                                                                │
│  How to record                                                 │
│  The app lives next to the clock.  ( ○ picture of tray icon )  │
│  Click the icon, then press Start recording.                   │
│                                                                │
│  Your meetings are saved on this PC in:                        │
│  C:\Users\…\MeetMerge                  Change in Settings│
│                                                                │
│                                        [ Start using the app ] │
└────────────────────────────────────────────────────────────────┘
```

After it closes: tray message `FIRST_TRAY_HINT`, and the main window opens once so the user sees the library.

### 3.10 Crash-recovery notice  [v1: REC-5]

Recovery is automatic at start-up. No question is asked. The user is told afterwards in three places:

1. Tray message `RECOVER_TRAY` (click opens the meeting).
2. If the main window is open or is opened, a warn banner at the top of the list pane until closed: `RECOVER_LIB_BANNER` with an `Open` button.
3. On the meeting page, banner `MTG_BANNER_RECOVERED`, which stays. The list row shows a small `life-buoy` icon with tooltip `RECOVER_ROW_TIP`.

The recovered meeting gets the normal title (`Meeting, 25 Dec 2026, 14:30`) and goes into the transcription queue like any other.

If recovery itself fails (file cannot be read): dialog

```
┌─ A recording could not be recovered ──────────────────────────┐
│ ⚠ The app closed during a recording on 25 Dec at 14:30, and   │
│   the audio file is damaged.                                  │
│                                                               │
│   The file has been kept. Someone technical may be able to    │
│   repair it.                                                  │
│                                                               │
│                              [ Open folder ]      [ Close ]   │
└───────────────────────────────────────────────────────────────┘
```

### 3.11 First-upload notice  [v1: TR-6]

Shown as a modal dialog at the earliest of these moments: the user chooses or ticks Remote GPU in Settings; the user presses Test remote GPU; a job is about to upload and the notice has never been accepted (the job then waits with status "Needs your OK" and the dialog is shown when the user next opens a window, never over a running meeting).

```
┌─ Audio will leave this PC ─────────────────────────────────────┐
│ ⚠ The Remote GPU engine sends the meeting audio to another     │
│   computer on the internet. The audio is transcribed there     │
│   and the text comes back.                                     │
│                                                                │
│   • Meetings marked Private are never sent.                    │
│   • No passwords or keys are sent.                             │
│   • Do not use it for meetings that must stay confidential.    │
│                                                                │
│   ☐ Ask me again every time before audio is sent               │
│                                                                │
│               [ Keep audio on this PC ]   [ Allow sending ]    │
└────────────────────────────────────────────────────────────────┘
```

- `Allow sending`: remember acceptance; continue.
- `Keep audio on this PC` (the default button, and what Esc does): in Settings, the engine choice goes back to This PC; for a waiting job, the job moves to This PC.
- With "ask every time" on, each job waits with "Needs your OK" and a shorter dialog `UPLOAD_ASK_EACH` naming the meeting, with buttons `Send this meeting` / `Use this PC`.

### 3.12 Delete confirmations  [v1: ST-5]

```
┌─ Delete this meeting? ─────────────────────────────────────────┐
│ "Client call: pricing", 25 Dec 2026, 52 min                    │
│                                                                │
│ This deletes the audio, the transcript, the summaries and the  │
│ notes. You cannot undo this.                                   │
│                                                                │
│                            [ Cancel ]   [ 🗑 Delete meeting ]  │
└────────────────────────────────────────────────────────────────┘
```

- Default button and Esc: Cancel. The delete button is `rec` fill.
- Deleting several selected meetings: title `Delete 3 meetings?`, body lists up to five titles then "and N more".
- A meeting that is being recorded cannot be deleted (menu item disabled, tooltip `DEL_RECORDING_TIP`). Deleting a meeting with a running job cancels the job first; the text adds one line `DEL_JOB_LINE`.
- **Recycle bin (ST-9).** Under the meeting list a link `Recycle bin (N)` shows only when something is in it. It opens a dialog with the deleted meetings, the days each one has left, and `Empty the bin`, `Delete for good` (both ask, and say it cannot be undone), `Restore`, `Close`.
- `Delete audio only…` uses the same layout with `DEL_AUDIO_*` text.

### 3.13 Disk-space warnings  [v1: REC-10]

Before recording, when free space is under the warn limit:

```
┌─ Low disk space ───────────────────────────────────────────────┐
│ ⚠ Only 1.4 GB is free on disk D:. This is enough for about     │
│   3 hours of recording.                                        │
│                                                                │
│   Free some space, or record anyway.                           │
│                                                                │
│         [ Open data folder ]   [ Cancel ]   [ Record anyway ]  │
└────────────────────────────────────────────────────────────────┘
```

Under the stop limit (500 MB): same dialog with `DISK_BLOCK_*` text and no `Record anyway` button.

During recording:
- Below the warn limit: warn banner in the panel `DISK_REC_LOW` and tray state "Recording, needs a look". Once.
- Below the stop limit: recording stops and saves. Tray icon Error, tray message `DISK_REC_STOPPED_TRAY`, error banner in the panel `DISK_REC_STOPPED` until closed, and banner `MTG_BANNER_DISK_STOP` on the meeting.

### 3.14 Transcribe again  [v1: TR-12]

```
┌─ Transcribe again ─────────────────────────────────────────────┐
│ "Client call: pricing"                                         │
│                                                                │
│ Engine     [ Remote GPU ▾ ]                                    │
│ Model      [ large-v3   ▾ ]                                    │
│ Language   [ Detect automatically ▾ ]                          │
│                                                                │
│ ⓘ The transcript you have now stays until the new one is       │
│   ready. Then it is replaced. Text you corrected by hand and   │
│   speaker names you changed will be lost.                      │
│                                                                │
│                                   [ Cancel ]   [ Transcribe ]  │
└────────────────────────────────────────────────────────────────┘
```

For a Private meeting the Engine combo shows only This PC, with hint `REDO_PRIVATE_HINT`. If the audio is gone, the menu item is disabled with tooltip `REDO_NO_AUDIO`.

### 3.15 Rename speaker  [v1: SP-3]

```
┌─ Rename speaker ───────────────────────────────────────────────┐
│ New name for "Speaker 1"   [ Ali                     ]         │
│ This changes all 48 lines of this speaker in this meeting.     │
│                                        [ Cancel ]   [ Rename ] │
└────────────────────────────────────────────────────────────────┘
```

The field offers names already used in other meetings (`QCompleter`). Empty name: `SPK_NAME_EMPTY`. A name already used by another speaker in this meeting: the app asks whether both are the same person (`SPK_MERGE`) and then joins them (SP-5). The line menu and the menu on a speaker name also have `TRX_MENU_SAID_BY` with every speaker and `TRX_MENU_SAID_BY_NEW`; it applies to all selected lines.

**Suggested name (SP-7, off by default).** An info banner on the meeting page for each speaker who sounds like a saved voice, at most two at a time: `VOICE_HINT` with `VOICE_YES` (renames the speaker) and `VOICE_NO` (never asked again for this speaker). `Saved voices (N)` in Settings opens a list with `Delete`, `Delete all` and `Close`; deleting asks first (`VOICE_DELETE_CONFIRM`).

### 3.16 Quit while recording

```
┌─ Stop recording and quit? ─────────────────────────────────────┐
│ A recording is in progress (00:42:17).                         │
│ If you quit, the recording stops and is saved.                 │
│                                                                │
│                         [ Keep recording ]   [ Stop and quit ] │
└────────────────────────────────────────────────────────────────┘
```

Default and Esc: Keep recording. The same dialog is shown if Windows asks the app to close for sign-out; on shutdown where no answer is possible, the app saves and exits.

### 3.17 Change data folder  [v1: ST-1, acceptance check 10]

After the user picks a new folder:

```
┌─ Change the data folder ───────────────────────────────────────┐
│ New folder:  E:\Meetings                                       │
│                                                                │
│ (•) Move my 86 meetings (12.4 GB) to the new folder            │
│ ( ) Start empty in the new folder. My old meetings stay where  │
│     they are and will not be shown.                            │
│                                                                │
│ The app will restart.                                          │
│                                     [ Cancel ]   [ Continue ]  │
└────────────────────────────────────────────────────────────────┘
```

If the picked folder already holds MeetMerge data, the choices are replaced by one line `FOLDER_HAS_DATA` and the button reads `Use this folder`. Moving shows a progress dialog with `Cancel` (cancel leaves everything in the old folder). Errors: `FOLDER_NO_SPACE`, `FOLDER_NO_WRITE`, `FOLDER_MOVE_FAIL`. Not allowed while recording or while a job is running (`FOLDER_BUSY`).

---

## 4. State tables

### 4.1 Recording flow

| State | Panel label | Dot / mark | Timer | Main button | Second button | Tray icon | Label colour |
|---|---|---|---|---|---|---|---|
| Idle | `Ready to record` | none | hidden | `Start recording` (record) | hidden | Idle (or Working / Error) | `text.primary` |
| Starting | `Starting…` | hollow ring | `00:00:00` | `Start recording`, disabled | hidden | Idle | `text.secondary` |
| Recording | `Recording` | solid circle, blinking, `rec` | running | `Stop` (record) | `Pause` | Recording | `rec` |
| Recording, stream silent | `Recording` + warn banner | as above | running | `Stop` | `Pause` | Recording, needs a look | `rec`; banner `warn.*` |
| Recording, disk low | `Recording` + warn banner | as above | running | `Stop` | `Pause` | Recording, needs a look | `rec`; banner `warn.*` |
| Recording, device changed | `Recording` + info banner (15 s) | as above | running | `Stop` | `Pause` | Recording | `rec`; banner `info.*` |
| Paused | `Paused` | two bars, steady, `warn.icon` | stopped | `Stop` | `Resume` | Paused | `text.primary` (bars carry the colour) |
| Saving | `Saving…` | hollow ring | stopped | `Stop`, disabled | disabled | Working | `text.secondary` |
| Stopped: disk full | `Ready to record` + error banner | none | hidden | `Start recording` | hidden | Error | banner `err.*` |
| Could not start | `Ready to record` + error banner | none | hidden | `Start recording` | hidden | Error until banner closed | banner `err.*` |

### 4.2 Meeting transcription status

Badge = icon + label, 20px high, `type.caption`, radius `radius.control`. "Where" shows which views use it: L = list row, J = jobs window, P = meeting page.

| Status | Label | Icon | Badge colours | Extra | Where |
|---|---|---|---|---|---|
| Being recorded | `Recording` | solid circle | `err.bg` / `err.text` | - | L |
| Queued | `Waiting` | `clock` | `neutral.*` | Jobs window: `Waiting in line ({n})` | L J P |
| Needs OK to upload | `Needs your OK` | `triangle-alert` | `warn.*` | button `Review` | L J P |
| Local job running | `Transcribing {p}%` | `monitor` | `info.*` | progress bar; engine line `On this PC ({model})` | L J P |
| Remote: uploading | `Sending audio {p}%` | `cloud-upload` | `info.*` | progress bar | L J P |
| Remote: waiting for GPU | `Waiting for a GPU` | `clock` | `info.*` | busy bar | L J P |
| Remote: running | `Transcribing (remote)` | `cloud-upload` | `info.*` | busy bar, or % if known | L J P |
| Remote: downloading | `Getting the result` | `download` | `info.*` | busy bar | L J P |
| Finding speakers | `Finding speakers` | `user` | `info.*` | busy bar | L J P |
| Waiting to retry | `Will try again at {time}` | `clock` | `warn.*` | reason line; try `2/3` | L J P |
| Falling back | `Now using this PC` | `monitor` | `info.*` | shown for the first seconds of the fallback job, then the local status | J P |
| Failed, needs user | `Needs attention` | `triangle-alert` | `err.*` | reason line; `Try again`, `Use this PC` | L J P |
| Cancelled / never run | `Not transcribed` | `circle-alert` | `neutral.*` | button `Transcribe` | L P |
| Done | `Ready` | `circle-check` | `ok.*` | - | L J P |
| Done, new transcript being made | `Ready` + small `refresh-cw` | `circle-check` | `ok.*` | tooltip `STATUS_REDOING_TIP` | L P |

Extra marks on a list row, independent of status: `lock` (private), `life-buoy` (recovered).

Filter mapping: **In progress** = Queued through Falling back, and Needs your OK. **Needs attention** = Waiting to retry, Failed, Not transcribed, Needs your OK. **Ready** = Done.

---

## 5. Microcopy

Rules for all text:
- Sentence case. No exclamation marks. No "please", no "oops", no "sorry".
- Buttons are verbs: `Start recording`, `Delete meeting`. Never `OK` alone when a verb fits; never `Yes` / `No`.
- Use the same word for the same thing everywhere: **Speaker** (what you hear), **Microphone** (what you say), **This PC**, **Remote GPU**, **Private**, **meeting**, **transcript**, **summary**, **assistant**, **connector**, **template**, **data folder**.
- Text in `{braces}` is filled in by code. Times use the Windows format; durations as in 3.3.
- Errors: sentence 1 says what happened; sentence 2 says what to do. Technical detail goes behind `Details`.
- Keep all strings in one module (for example `ui/strings.py`) keyed by these IDs, so they can be translated later.

### 5.1 Tray

| ID | Text |
|---|---|
| `TRAY_TIP_IDLE` | MeetMerge: ready |
| `TRAY_TIP_REC` | Recording {time} |
| `TRAY_TIP_REC_WARN` | Recording {time}: check the sound |
| `TRAY_TIP_PAUSED` | Paused at {time} |
| `TRAY_TIP_WORKING` | Transcribing {n} meeting(s) |
| `TRAY_TIP_ERROR` | MeetMerge needs your attention |
| `TRAY_MENU_START` | Start recording |
| `TRAY_MENU_STOP` | Stop recording |
| `TRAY_MENU_PAUSE` | Pause |
| `TRAY_MENU_RESUME` | Resume |
| `TRAY_MENU_STATUS_REC` | Recording  {time} |
| `TRAY_MENU_STATUS_PAUSED` | Paused  {time} |
| `TRAY_MENU_OPEN` | Open MeetMerge |
| `TRAY_MENU_JOBS` | Transcription jobs ({n}) |
| `TRAY_MENU_SETTINGS` | Settings |
| `TRAY_MENU_QUIT` | Quit |
| `TRAY_MSG_BACKUP_FAILED` | The daily backup is not working. Open Settings, Storage to see why. |
| `TRAY_MSG_STILL_RUNNING` | MeetMerge is still running. Find it next to the clock. |
| `FIRST_TRAY_HINT` | MeetMerge is here. Click this icon to start recording. |
| `QUIT_JOBS_NOTE` | {n} meeting(s) are not transcribed yet. They continue when you open the app again. |

### 5.2 Recording panel

| ID | Text |
|---|---|
| `REC_STATE_IDLE` | Ready to record |
| `REC_STATE_STARTING` | Starting… |
| `REC_STATE_RECORDING` | Recording |
| `REC_STATE_PAUSED` | Paused |
| `REC_STATE_SAVING` | Saving… |
| `REC_BTN_START` | Start recording |
| `REC_BTN_STOP` | Stop |
| `REC_BTN_PAUSE` | Pause |
| `REC_BTN_RESUME` | Resume |
| `REC_LBL_SPEAKER` | Speaker |
| `REC_LBL_MIC` | Microphone |
| `REC_TIP_SPEAKER` | What you hear: the other people in the meeting. |
| `REC_TIP_MIC` | What you say. |
| `REC_LEVEL_OK` | Sound detected |
| `REC_LEVEL_NONE` | No sound |
| `REC_LEVEL_LOUD` | Too loud |
| `REC_LEVEL_PAUSED` | Paused |
| `REC_NO_MIC` | No microphone found |
| `REC_NO_SPEAKER` | No speaker device found |
| `REC_PRIVATE` | Private (keep on this PC) |
| `REC_PRIVATE_TIP` | A private meeting is transcribed only on this PC. Its audio is never sent anywhere. |
| `REC_WARN_SILENT_SPK` | No sound from the meeting for {duration}. If someone is speaking, check the Speaker device. Recording continues. |
| `REC_WARN_SILENT_MIC` | No sound from your microphone for {duration}. If you are speaking, check the microphone. Recording continues. |
| `REC_WARN_SILENT_BTN` | Audio settings |
| `REC_WARN_PAUSED_LONG` | Recording has been paused for {duration}. Press Resume to continue. |
| `REC_INFO_DEVICE_CHANGED` | The {stream} device changed to "{device}". Recording continues. |
| `REC_SAVED` | Saved "{title}". Transcription starts by itself. |
| `REC_ERR_NO_SPEAKER` | Recording could not start because no speaker device was found. Connect headphones or speakers, then try again. |
| `REC_ERR_DEVICE_BUSY` | Recording could not start because Windows did not give access to "{device}". Close other apps that use it, or choose another device in Settings, Audio. |
| `REC_ERR_MIC_BLOCKED` | Windows is blocking the microphone. Open Windows Settings, Privacy and security, Microphone, and allow desktop apps. Then try again. |
| `REC_ERR_FOLDER` | Recording could not start because the data folder cannot be written to. Check the folder in Settings, Storage. |
| `REC_ERR_OTHER` | Recording could not start. Try again. If it happens again, restart the app. |
| `REC_ERR_STOPPED` | Recording stopped because of a problem. The audio up to that moment is saved. Press Start recording to continue in a new meeting. |
| `REC_WARN_MIC_ONLY_LOST` | No microphone is working, so you are not being recorded. The meeting sound still is. Connect a microphone, or choose one in Settings. |
| `REC_WARN_SPK_ONLY_LOST` | No speaker device is connected. Recording of your microphone continues. |
| `TRAY_MSG_REC_STARTED` | Recording started. |
| `TRAY_MSG_REC_SAVED` | Recording saved: {duration}. Transcription starts by itself. |
| `REC_WARN_TROUBLE` | There was a problem while writing the recording. It goes on, but a part may be missing. Listen to the recording after the meeting. |
| `TRAY_MSG_NOT_SAVED` | A recording could not be completely saved yet. The audio is kept, and the app tries again by itself. Check that the disk has free space. |
| `TRAY_MSG_SILENT_SPK` | No sound from the meeting for {duration}. Check the Speaker device. |
| `TRAY_MSG_SILENT_MIC` | No sound from your microphone for {duration}. Check the microphone. |
| `TRAY_MSG_DEVICE_CHANGED` | The {stream} device changed to "{device}". Recording continues. |
| `CONSENT_TITLE` | Before you record |
| `CONSENT_BODY` | Tell the other people that you are recording. In many places this is required by law. |
| `CONSENT_TICK` | Everyone knows about the recording |
| `CONSENT_LABEL` | Consent given |

`{stream}` is `Speaker` or `Microphone`. `{duration}` here reads `1 minute`, `2 minutes`.

### 5.3 Library

| ID | Text |
|---|---|
| `LIB_SEARCH_PH` | Search meetings |
| `LIB_SEARCH_TIP` | Search in titles, tags, notes, transcripts and summaries |
| `LIB_SEARCH_COUNT` | {n} meeting(s) found |
| `LIB_FILTER_LBL` | Show |
| `LIB_FILTER_ALL` | All |
| `LIB_FILTER_READY` | Ready |
| `LIB_FILTER_PROGRESS` | In progress |
| `LIB_FILTER_ATTENTION` | Needs attention |
| `LIB_FILTER_PRIVATE` | Private |
| `LIB_TAG_LBL` | Tag |
| `LIB_TAG_ANY` | Any tag |
| `LIB_GROUP_TODAY` | Today |
| `LIB_GROUP_YESTERDAY` | Yesterday |
| `LIB_GROUP_WEEK` | This week |
| `LIB_DEFAULT_TITLE` | Meeting, {date}, {time} |
| `LIB_EMPTY_NONE` | No meetings yet. Press Start recording when your meeting begins. |
| `LIB_EMPTY_SEARCH` | No meeting contains "{query}". Try a shorter word. |
| `LIB_EMPTY_SEARCH_BTN` | Clear search |
| `LIB_EMPTY_FILTER` | No meetings match this filter. |
| `LIB_EMPTY_FILTER_BTN` | Show all |
| `LIB_JOBS_SUMMARY` | {running} job running, {waiting} waiting |
| `LIB_JOBS_ATTENTION` | {n} job(s) need attention |
| `LIB_JOBS_LINK` | View jobs |
| `LIB_MENU_OPEN` | Open |
| `LIB_MENU_RENAME` | Rename |
| `LIB_MENU_PRIVATE_ON` | Mark private |
| `LIB_MENU_PRIVATE_OFF` | Mark not private |
| `LIB_MENU_REDO` | Transcribe again… |
| `LIB_MENU_DELETE` | Delete… |
| `LIB_TIP_SETTINGS` | Settings |
| `LIB_TIP_PRIVATE` | Private: stays on this PC |
| `LIB_REC_PAGE` | Recording in progress. The transcript will appear here after you stop. |

### 5.4 Meeting page

| ID | Text |
|---|---|
| `MTG_EMPTY_NONE_SELECTED` | Choose a meeting from the list. |
| `MTG_TIP_EDIT_TITLE` | Rename (F2) |
| `MTG_ADD_TAG` | Add tag |
| `MTG_TAG_PH` | Tag name |
| `MTG_TIP_REMOVE_TAG` | Remove tag "{tag}" |
| `MTG_ENGINE_LOCAL` | Transcribed on this PC ({model}) |
| `MTG_ENGINE_REMOTE` | Transcribed on remote GPU ({model}) |
| `MTG_ENGINE_NONE` | Not transcribed |
| `MTG_BTN_COPY_AI` | Copy for AI |
| `MTG_TIP_COPY_AI` | Copy the transcript and the summary template. Then paste into Claude, ChatGPT or another assistant. |
| `MTG_MENU_COPY_WITH` | With template: {template} |
| `MTG_MENU_COPY_PLAIN` | Copy transcript only |
| `COPY_AI_DONE` | Copied. Now paste it into Claude, ChatGPT or another assistant. |
| `COPY_AI_DONE_LONG` | Copied ({pages} pages of text). Some assistants cannot take this much at once. If it fails, connect the assistant in Settings instead. |
| `COPY_AI_NO_TRANSCRIPT` | Available when the transcript is ready. |
| `MTG_BTN_EXPORT` | Export |
| `EXPORT_MD` | Markdown (.md) |
| `EXPORT_TXT` | Plain text (.txt) |
| `EXPORT_JSON` | JSON (.json) |
| `EXPORT_DONE` | Saved to {path} |
| `EXPORT_ERR` | The file could not be saved to {path}. Choose another folder and try again. |
| `MTG_BTN_MORE` | More |
| `MTG_MENU_REDO` | Transcribe again… |
| `MTG_MENU_OPEN_AUDIO` | Open audio folder |
| `MTG_MENU_DEL_AUDIO` | Delete audio only… |
| `MTG_MENU_DELETE` | Delete meeting… |
| `MTG_TAB_TRANSCRIPT` | Transcript |
| `MTG_TAB_SUMMARIES` | Summaries ({n}) |
| `MTG_TAB_NOTES` | Notes |
| `MTG_BANNER_RECOVERED` | This recording was interrupted and recovered. About {seconds} seconds may be missing at {time}. |
| `MTG_BANNER_DISK_STOP` | Recording stopped at {time} because the disk was almost full. Everything before that is saved. |
| `MTG_BANNER_FAILED` | The transcript could not be made. {reason} Your audio is safe. |
| `MTG_BANNER_RETRY` | {reason} The app will try again at {time} (try {n} of {max}). Your audio is safe. |
| `MTG_BANNER_NEEDS_OK` | This meeting is waiting for your OK before its audio is sent to the remote GPU. |
| `MTG_BANNER_REDOING` | A new transcript is being made. You see the old one until it is ready. |
| `MTG_BANNER_UNSEPARATED` | The voices could not be separated, so all other people are shown as "Others". Choose More, Transcribe again to try once more. |
| `MTG_BANNER_NO_AUDIO` | The audio of this meeting was deleted on {date}. The transcript and summaries are kept. |
| `MTG_BTN_TRY_AGAIN` | Try again |
| `MTG_BTN_TRY_NOW` | Try now |
| `MTG_BTN_USE_LOCAL` | Use this PC |
| `MTG_BTN_REVIEW` | Review |
| `MTG_BTN_TRANSCRIBE` | Transcribe |
| `TRX_EMPTY_WORKING` | The transcript is being made. You can already listen to the audio. |
| `TRX_EMPTY_WAITING` | This meeting is waiting for its turn. You can already listen to the audio. |
| `TRX_EMPTY_FAILED` | The transcript could not be made. Your audio is safe. |
| `TRX_EMPTY_NO_SPEECH` | No speech was found in this recording. Listen to the audio to check. If there is speech, choose More, Transcribe again. |
| `TRX_TIP_PLAY_LINE` | Click to play from here |
| `TRX_TIP_EDIT` | Correct this text (F2) |
| `TRX_EDITED` | edited |
| `TRX_MENU_RENAME_SPK` | Rename speaker… |
| `TRX_MENU_SAID_BY` | This line was said by |
| `TRX_MENU_SAID_BY_MANY` | These {n} lines were said by |
| `TRX_MENU_SAID_BY_NEW` | Somebody else (new speaker) |
| `TRX_MENU_COPY_LINE` | Copy line |
| `TRX_SPK_ME` | Me |
| `TRX_SPK_N` | Speaker {n} |
| `TRX_SPK_OTHERS` | Others |
| `EVT_DEVICE_CHANGED` | {stream} device changed to "{device}" |
| `EVT_DEVICE_LOST` | {stream} device disconnected |
| `EVT_PAUSED` | Recording paused for {duration} |
| `EVT_RECOVERED` | Recording was interrupted here |
| `SUM_PICKER_ITEM` | {template} · {author} · {datetime} |
| `SUM_AUTHOR_UNKNOWN` | Unknown assistant |
| `SUM_BTN_COPY` | Copy |
| `SUM_BTN_DELETE` | Delete |
| `SUM_COPIED` | Summary copied. |
| `SUM_DELETE_CONFIRM` | Delete this summary? You cannot undo this. — buttons: `Cancel` / `Delete summary` |
| `SUM_EMPTY` | No summary yet. Press "Copy for AI" and paste into an assistant, or connect an assistant so it can save summaries here. |
| `SUM_EMPTY_LINK` | Connect an assistant |
| `SUM_TIP_CITATION` | Play from {time} |
| `SUM_CITE_MISSING` | This time is not in the transcript. |
| `SUM_NEW_TRAY` | A new summary was saved for "{title}". |
| `NOTES_PH` | Write your own notes here. |
| `NOTES_SAVED` | Saved |
| `PLAYER_TIP_PLAY` | Play (Space) |
| `PLAYER_TIP_PAUSE` | Pause (Space) |
| `PLAYER_TIP_BACK` | Back 10 seconds (Ctrl+Left) |
| `PLAYER_TIP_FWD` | Forward 10 seconds (Ctrl+Right) |
| `PLAYER_TIP_SPEED` | Playback speed |
| `PLAYER_TIP_VOLUME` | Volume |
| `PLAYER_FOLLOW` | Follow playback |
| `PLAYER_NO_AUDIO` | The audio of this meeting was deleted. |
| `PLAYER_ERR` | The audio could not be played. Check that the audio file is in the data folder. |

### 5.5 Status labels and job reasons

| ID | Text |
|---|---|
| `STATUS_RECORDING` | Recording |
| `STATUS_WAITING` | Waiting |
| `STATUS_WAITING_LINE` | Waiting in line ({n}) |
| `STATUS_NEEDS_OK` | Needs your OK |
| `STATUS_LOCAL` | Transcribing {p}% |
| `STATUS_UPLOAD` | Sending audio {p}% |
| `STATUS_WAIT_GPU` | Waiting for a GPU |
| `STATUS_REMOTE` | Transcribing (remote) |
| `STATUS_DOWNLOAD` | Getting the result |
| `STATUS_SPEAKERS` | Finding speakers |
| `STATUS_RETRY` | Will try again at {time} |
| `STATUS_FALLBACK` | Now using this PC |
| `STATUS_FAILED` | Needs attention |
| `STATUS_NONE` | Not transcribed |
| `STATUS_READY` | Ready |
| `STATUS_REDOING_TIP` | A new transcript is being made. |
| `STATUS_ENGINE_LOCAL` | On this PC ({model}) |
| `STATUS_ENGINE_REMOTE` | On remote GPU ({model}) |
| `RECOVER_ROW_TIP` | Recovered after the app closed during recording |
| `REASON_NO_GPU` | No remote GPU was free. |
| `REASON_REMOTE_BUSY` | Another remote job is still running. |
| `REASON_NO_NETWORK` | There is no internet connection. |
| `REASON_UPLOAD_FAIL` | The audio could not be sent. |
| `REASON_REMOTE_ERROR` | The remote job stopped with an error. |
| `REASON_REMOTE_TIMEOUT` | The remote job took longer than the {minutes}-minute limit. |
| `REASON_BAD_RESULT` | The remote job gave a result the app could not read. |
| `REASON_CMD_MISSING` | The remote command could not be started. Check Settings, Transcription, Remote GPU. |
| `REASON_LOCAL_MEMORY` | This PC did not have enough memory for the model. Choose a smaller model in Settings, Transcription, This PC. |
| `REASON_LOCAL_DOWNLOAD` | The model could not be downloaded. Check the internet connection. |
| `REASON_LOCAL_ERROR` | Transcription on this PC stopped with an error. |
| `REASON_LOCAL_STUCK` | Transcription on this PC got stuck, so the app stopped it. The recording is safe. |
| `REASON_AUDIO_MISSING` | The audio file was not found in the data folder. |
| `REASON_APP_CLOSED` | The app was closed while this job was running. |
| `REASON_PRIVATE_LOCAL` | Private meeting: transcribed on this PC only. |
| `TRAY_MSG_READY` | The transcript of "{title}" is ready. |
| `TRAY_MSG_FAILED` | The transcript of "{title}" could not be made. Your audio is safe. Click to see what to do. |
| `TRAY_MSG_FALLBACK` | The remote GPU did not work. "{title}" is now being transcribed on this PC. |

### 5.6 Jobs window

| ID | Text |
|---|---|
| `JOBS_TITLE` | Transcription jobs |
| `JOBS_INTRO` | One remote job runs at a time. Others wait. Recording is never affected. |
| `JOBS_COL_MEETING` | Meeting |
| `JOBS_COL_ENGINE` | Engine |
| `JOBS_COL_STATUS` | Status |
| `JOBS_COL_TRY` | Try |
| `JOBS_COL_ACTION` | Action |
| `JOBS_ENGINE_LOCAL` | This PC |
| `JOBS_ENGINE_REMOTE` | Remote GPU |
| `JOBS_BTN_CANCEL` | Cancel |
| `JOBS_BTN_TRY_NOW` | Try now |
| `JOBS_BTN_TRY_AGAIN` | Try again |
| `JOBS_BTN_USE_LOCAL` | Use this PC |
| `JOBS_BTN_DETAILS` | Details |
| `JOBS_SHOW_DONE` | Show finished jobs (last 7 days) |
| `JOBS_EMPTY` | No jobs. Every meeting has its transcript. |
| `JOB_CANCEL_CONFIRM` | Stop transcribing "{title}"? The audio is kept. You can transcribe it later. — buttons: `Keep going` / `Stop job` |
| `JOB_DETAILS_TITLE` | Technical details |
| `JOB_DETAILS_INTRO` | If you ask someone for help, send them this text. It does not contain what was said in the meeting. |
| `JOB_DETAILS_COPY` | Copy |
| `BTN_CLOSE` | Close |

### 5.7 Settings: common, General, Audio

| ID | Text |
|---|---|
| `SET_TITLE` | Settings |
| `SET_PAGE_GENERAL` | General |
| `SET_PAGE_AUDIO` | Audio |
| `SET_PAGE_TRX` | Transcription |
| `SET_PAGE_AI` | AI assistants |
| `SET_PAGE_TPL` | Summary templates |
| `SET_PAGE_STORAGE` | Storage |
| `SET_PAGE_ABOUT` | About |
| `SET_BTN_SAVE` | Save |
| `SET_BTN_CANCEL` | Cancel |
| `SET_UNSAVED` | You have changes that are not saved. |
| `SET_SAVED` | Settings saved. |
| `SET_DISCARD_CONFIRM` | Close without saving your changes? — buttons: `Keep editing` / `Close without saving` |
| `SET_LOCKED_RECORDING` | This cannot be changed during a recording. |
| `SET_SAVE_ERR` | The settings could not be saved because the data folder cannot be written to. Check the folder in Storage. |
| `SET_FIX_ERRORS` | Some values are not right. Correct the marked fields, then save. |
| `TEST_RUNNING` | Testing… |
| `TEST_STOP` | Stop test |
| `TEST_DETAILS` | Details |
| `GEN_NAME_LBL` | Your name in transcripts |
| `GEN_NAME_HINT` | Your own words are marked with this name. |
| `GEN_NAME_ERR` | Enter a name. |
| `GEN_AUTOSTART` | Start MeetMerge when Windows starts |
| `GEN_AUTOSTART_HINT` | The app waits in the tray, next to the clock. |
| `GEN_THEME_LBL` | Theme |
| `GEN_THEME_SYSTEM` | Same as Windows |
| `GEN_THEME_LIGHT` | Light |
| `GEN_THEME_DARK` | Dark |
| `GEN_HOTKEY_LBL` | Hotkey to start and stop |
| `GEN_HOTKEY_HINT` | Works in any app. Click the box, then press the keys. |
| `GEN_HOTKEY_USED` | Another app already uses these keys. Choose other keys. |
| `GEN_CONSENT` | Remind me to tell people before I record |
| `AUD_SPK_LBL` | Speaker (what you hear) |
| `AUD_MIC_LBL` | Microphone (what you say) |
| `AUD_FOLLOW` | Follow Windows default |
| `AUD_NOW` | Now: {device} |
| `AUD_TEST_SOUND` | Play test sound |
| `AUD_TEST_SOUND_HINT` | You should hear a short tone, and the Speaker bar should move. |
| `AUD_SILENCE` | Warn me when there is no sound for |
| `AUD_SILENCE_UNIT` | seconds |
| `AUD_FOLLOW_NOTE` | If headphones are unplugged during a meeting, recording continues on the new Windows default device. |
| `AUD_DEVICE_MISSING` | "{device}" is not connected. The Windows default device is used until it comes back. |
| `AUD_NO_MIC` | No microphone found. The app will record the meeting sound only. |

### 5.8 Settings: Transcription

| ID | Text |
|---|---|
| `TRX_TAB_GENERAL` | General |
| `TRX_TAB_LOCAL` | This PC |
| `TRX_TAB_REMOTE` | Remote GPU |
| `TRX_DEFAULT_LBL` | Use this engine first |
| `TRX_ORDER_LBL` | If it does not work, try the next one in this list: |
| `TRX_ORDER_PRIVATE` | Private meetings always use This PC. |
| `TRX_TIP_UP` | Move up (Alt+Up) |
| `TRX_TIP_DOWN` | Move down (Alt+Down) |
| `TRX_RETRY_HEAD` | When a job fails |
| `TRX_RETRY_LINE` | Try again {n} times, waiting {m} minutes between tries. |
| `TRX_AFTER_LBL` | After that |
| `TRX_AFTER_NEXT` | use the next engine in the list |
| `TRX_AFTER_WAIT` | wait for me to decide |
| `TRX_LANG_LBL` | Language |
| `TRX_LANG_AUTO` | Detect automatically |
| `TRX_LANG_HINT` | Choose a language if most meetings are in one language. |
| `TRX_SEPARATE` | Separate the voices of other people (Speaker 1, Speaker 2 …) |
| `TRX_SEPARATE_HINT` | When off, all other people are shown as "Others". |
| `TRX_WORDS_LBL` | Special words |
| `TRX_WORDS_HINT` | Names of people, products and other words that are often written wrong. One per line; up to about 50 work best. |
| `TRX_VOICES` | Remember voices and suggest names |
| `TRX_VOICES_HINT` | When you name a speaker, the voice is saved on this PC. In later meetings the app asks "Is this Sara?" and never fills in a name by itself. A voice is personal data: ask people before you save theirs. |
| `TRX_VOICES_BTN` | Saved voices ({n}) |
| `VOICE_TITLE` | Saved voices |
| `VOICE_EMPTY` | No voices are saved. Turn the setting on, then rename a speaker in a meeting. |
| `VOICE_LIST_HINT` | These voices are saved on this PC. Assistants such as Claude cannot see them. Names in your meetings stay when you delete a voice. |
| `VOICE_BTN_DELETE` | Delete |
| `VOICE_BTN_DELETE_ALL` | Delete all |
| `VOICE_DELETE_TITLE` | Delete saved voices? |
| `VOICE_DELETE_CONFIRM` | Delete the saved voice of {names}? The app can no longer suggest this name. Copies in a backup stay there until that backup is replaced or deleted. |
| `VOICE_DELETE_CONFIRM_NO` | Cancel |
| `VOICE_DELETE_CONFIRM_YES` | Delete voice |
| `VOICE_HINT` | {speaker} sounds like {name}. Listen to a line to be sure. Is it {name}? |
| `VOICE_YES` | Yes, {name} |
| `VOICE_NO` | No |
| `TRX_VOCAB_LBL` | Special words |
| `TRX_VOCAB_HINT` | Names and product words, one per line. This helps the engine spell them right. |
| `TRX_LOCAL_INTRO` | Transcribes on this computer. Free and private. Slower than a remote GPU. |
| `TRX_LOCAL_MODEL` | Model size |
| `TRX_LOCAL_MODEL_HINT` | Bigger is more accurate and slower. The model is downloaded the first time ({size}). |
| `TRX_LOCAL_DEVICE` | Run on |
| `TRX_LOCAL_DEV_AUTO` | Automatic |
| `TRX_LOCAL_DEV_CPU` | Processor (CPU) |
| `TRX_LOCAL_DEV_GPU` | Graphics card (GPU) |
| `TRX_LOCAL_PREC` | Precision |
| `TRX_LOCAL_PREC_AUTO` | Automatic |
| `TRX_LOCAL_PREC_INT8` | Fast, less memory (int8) |
| `TRX_LOCAL_PREC_F16` | Balanced (float16) |
| `TRX_LOCAL_PREC_F32` | Exact (float32) |
| `TRX_LOCAL_GPU_SMALL` | This model may not fit on your graphics card. If the test fails, choose a smaller model or "Processor (CPU)". |
| `TRX_LOCAL_TEST` | Test this PC |
| `TEST_LOCAL_DOWNLOADING` | Downloading the model… {p}% |
| `TEST_LOCAL_OK` | Works. A 10-second sample took {seconds} seconds on the {device}. A 1-hour meeting will take about {estimate}. |
| `TEST_LOCAL_DOWNLOAD_FAIL` | The model could not be downloaded. Check the internet connection and test again. |
| `TEST_LOCAL_NO_MEMORY` | There is not enough memory for this model. Choose a smaller model size. |
| `TEST_LOCAL_GPU_FAIL` | The graphics card could not be used. Choose "Processor (CPU)" or "Automatic". |
| `TEST_LOCAL_OTHER` | The test did not work. Press Details and send the text to someone who can help. |
| `TRX_REMOTE_INTRO` | Sends the audio to a remote GPU computer, runs the job there, and brings the text back. Faster and more accurate for long meetings. |
| `TRX_REMOTE_WARN` | With this engine, meeting audio leaves this PC. Private meetings are never sent. No passwords or keys are sent. |
| `TRX_REMOTE_PRESET` | Preset |
| `TRX_REMOTE_PRESET_COLAB` | Google Colab L4 (gpu-job) |
| `TRX_REMOTE_PRESET_CUSTOM` | Custom |
| `TRX_REMOTE_GPU` | GPU type |
| `TRX_REMOTE_LIMIT` | Time limit |
| `TRX_REMOTE_LIMIT_UNIT` | minutes |
| `TRX_REMOTE_LIMIT_HINT` | This preset is meant for jobs up to 60 minutes. Longer jobs may be stopped. |
| `TRX_REMOTE_MODEL` | Model |
| `TRX_REMOTE_CMD` | Command (advanced) |
| `TRX_REMOTE_CMD_HINT` | You can use: {placeholders} |
| `TRX_REMOTE_RESET` | Reset to preset |
| `TRX_REMOTE_TPL_MISSING` | The command must contain {missing}. Add it, or press Reset to preset. |
| `TRX_REMOTE_ASK` | Ask me every time before audio is sent |
| `TRX_REMOTE_TEST` | Test remote GPU |
| `TEST_REMOTE_INTRO` | The test sends a 10-second sample, not one of your meetings. It can take a few minutes. |
| `TEST_REMOTE_STEP_SEND` | Sending the sample… |
| `TEST_REMOTE_STEP_RUN` | Running on the remote GPU… |
| `TEST_REMOTE_STEP_GET` | Getting the result… |
| `TEST_REMOTE_OK` | Works. The sample came back in {duration}. |
| `TEST_REMOTE_NO_WSL` | WSL (Linux for Windows) was not found. The Colab preset needs it. Install WSL, or use the This PC engine. |
| `TEST_REMOTE_NO_CMD` | The command "{command}" was not found. Check the command, or press Reset to preset. |
| `TEST_REMOTE_NO_GPU` | No GPU is free right now. This is not a setup problem. Try again later. |
| `TEST_REMOTE_BUSY` | Another remote job is running. Wait until it ends, then test again. |
| `TEST_REMOTE_TIMEOUT` | The remote job did not finish in time. Try again later, or make the time limit longer. |
| `TEST_REMOTE_BAD_RESULT` | The job ran, but the result could not be read. Press Details and check the command. |
| `TEST_REMOTE_OTHER` | The test did not work. Press Details and send the text to someone who can help. |
| `UPLOAD_TITLE` | Audio will leave this PC |
| `UPLOAD_BODY` | The Remote GPU engine sends the meeting audio to another computer on the internet. The audio is transcribed there and the text comes back. |
| `UPLOAD_POINT_1` | Meetings marked Private are never sent. |
| `UPLOAD_POINT_2` | No passwords or keys are sent. |
| `UPLOAD_POINT_3` | Do not use it for meetings that must stay confidential. |
| `UPLOAD_ASK_AGAIN` | Ask me again every time before audio is sent |
| `UPLOAD_BTN_ALLOW` | Allow sending |
| `UPLOAD_BTN_KEEP` | Keep audio on this PC |
| `UPLOAD_ASK_EACH` | Send the audio of "{title}" ({duration}) to the remote GPU? — buttons: `Use this PC` / `Send this meeting` |

### 5.9 Settings: AI assistants

| ID | Text |
|---|---|
| `AI_INTRO` | An assistant such as Claude or ChatGPT can read your meetings and write summaries. There are three ways. Use the one that suits you. |
| `AI_G1_TITLE` | Copy and paste (always works, no setup) |
| `AI_G1_BODY` | Open a meeting and press "Copy for AI". Paste into any assistant. |
| `AI_G2_TITLE` | Connect an assistant on this PC |
| `AI_G2_BODY` | For Claude Desktop, Claude Code and other apps that support MCP. Nothing is opened to the network. |
| `AI_STEPS_LBL` | Show steps for: |
| `AI_STEPS_CLAUDE_DESKTOP` | Claude Desktop |
| `AI_STEPS_CLAUDE_CODE` | Claude Code |
| `AI_STEPS_CHATGPT` | ChatGPT |
| `AI_STEPS_OTHER` | Other |
| `AI_CD_1` | Open Claude Desktop. Go to Settings, Developer, Edit Config. |
| `AI_CD_2` | Add this to the file, inside "mcpServers": |
| `AI_CD_3` | Close Claude Desktop completely and open it again. |
| `AI_CD_4` | Ask: "List my meetings." |
| `AI_CC_1` | Open a terminal and run this command: |
| `AI_CC_2` | Start Claude Code and ask: "List my meetings." |
| `AI_OTHER_STDIO` | In your assistant's MCP settings, add a local (stdio) server with this command: |
| `AI_OTHER_HTTP` | In your assistant's MCP settings, add a server with this address and this header: |
| `AI_CHATGPT_NOTE` | ChatGPT connects from the internet, so it needs a public https address for this PC. This takes some technical work. If you only need a summary, "Copy for AI" is easier. |
| `AI_GPT_1` | Turn on the web connector and "Let other devices connect" above. |
| `AI_GPT_2` | Use a tunnel tool to give this address a public https address: |
| `AI_GPT_3` | In ChatGPT, open Settings, Connectors, and add a connector with the public address and this token: |
| `AI_GPT_4` | Ask: "List my meetings." |
| `AI_BTN_COPY` | Copy |
| `AI_COPIED` | Copied. |
| `AI_TEST_STDIO` | Test connector |
| `TEST_MCP_OK` | Works. The connector can read {n} meetings. |
| `TEST_MCP_NO_START` | The connector program could not start. Install the app again. If that does not help, press Details. |
| `TEST_MCP_NO_DATA` | The connector started but could not open the data folder. Check the folder in Storage. |
| `AI_G3_TITLE` | Connect over a web address |
| `AI_G3_BODY` | For ChatGPT and other assistants that connect to a URL. |
| `AI_HTTP_ON` | Turn on the web connector |
| `AI_HTTP_ADDR` | Address |
| `AI_HTTP_PORT` | Port |
| `AI_HTTP_PORT_HINT` | A number from 1024 to 65535. Change it only if another program uses this port. |
| `AI_HTTP_PORT_ERR` | Enter a number from 1024 to 65535. |
| `AI_HTTP_TOKEN` | Token |
| `AI_HTTP_TOKEN_HINT` | Anyone with this token can read your meetings. Keep it secret. |
| `AI_TIP_SHOW` | Show |
| `AI_TIP_HIDE` | Hide |
| `AI_TOKEN_NEW` | New token |
| `AI_TOKEN_NEW_CONFIRM` | Make a new token? Assistants that use the old token will stop working until you give them the new one. — buttons: `Cancel` / `Make new token` |
| `AI_EXPOSE` | Let other devices connect (not only this PC) |
| `AI_EXPOSE_WARN` | ChatGPT can only connect to a public https address. To use it, you must put this address on the internet yourself, for example with a tunnel tool. Then anyone who learns the address and the token can read your meetings. Turn this off when you do not need it. |
| `AI_EXPOSE_CONFIRM` | Let other devices connect? Other computers will be able to reach the connector. They still need the token. Only do this if you understand the risk. — buttons: `Cancel` / `Let other devices connect` |
| `AI_BADGE_OPEN` | Open to other devices |
| `AI_TEST_HTTP` | Test web connector |
| `TEST_HTTP_UP` | The connector answers on port {port}. |
| `TEST_HTTP_REFUSES` | A request without the token is refused. Good. |
| `TEST_HTTP_OK` | A request with the token works. The connector can read {n} meetings. |
| `TEST_HTTP_PORT_USED` | Port {port} is used by another program. Choose another port number. |
| `TEST_HTTP_NOT_RUNNING` | The connector does not answer. Save the settings, then test again. If it still fails, restart the app. |
| `TEST_HTTP_OPEN_NO_TOKEN` | A request without the token was accepted. This is not safe. Turn the web connector off and report this problem. |
| `AI_PRIVATE` | Let assistants read private meetings |
| `AI_PRIVATE_HINT` | Off: assistants cannot see meetings marked Private. |
| `AI_PRIVATE_CONFIRM` | Let assistants read private meetings? The text of a private meeting will then go to the assistant's company when the assistant reads it. — buttons: `Cancel` / `Allow` |
| `AI_G4_TITLE` | Let the app write summaries by itself (optional, can cost money) |
| `AI_SUM_ON` | Write a summary after each transcript |
| `AI_SUM_PROVIDER` | Provider |
| `AI_SUM_URL` | Address |
| `AI_SUM_KEY` | API key |
| `AI_SUM_KEY_HINT` | Stored safely by Windows, not in a file. |
| `AI_SUM_MODEL` | Model |
| `AI_SUM_TEMPLATE` | Template |
| `AI_SUM_COST` | This uses the provider's paid service. You pay the provider for each summary. |
| `AI_SUM_PRIVATE` | Also summarise private meetings |
| `AI_SUM_TEST` | Test summary service |
| `TEST_SUM_OK` | Works. The model "{model}" answered. |
| `TEST_SUM_BAD_KEY` | The provider did not accept the key. Check the key and try again. |
| `TEST_SUM_BAD_MODEL` | The provider does not know the model "{model}". Check the model name. |
| `TEST_SUM_NO_NET` | The provider could not be reached. Check the internet connection and the address. |

### 5.10 Settings: templates, Storage, About

| ID | Text |
|---|---|
| `TPL_INTRO` | A template tells the assistant what to write. Every assistant gets the same template, so every summary has the same shape. |
| `TPL_BTN_NEW` | New |
| `TPL_BTN_COPY` | Copy |
| `TPL_BTN_DELETE` | Delete |
| `TPL_NAME_LBL` | Name |
| `TPL_NEW_NAME` | New template |
| `TPL_COPY_NAME` | {name} (copy) |
| `TPL_DEFAULT_MARK` | (default) |
| `TPL_BTN_DEFAULT` | Use as default |
| `TPL_BTN_RESTORE` | Restore original text |
| `TPL_TEXT_HINT` | Ask the assistant to put the time after each point, like [00:14:02]. In the app you can click these times to hear that moment. |
| `TPL_NAME_EMPTY` | Enter a name for the template. |
| `TPL_NAME_USED` | Another template has this name. Choose a different name. |
| `TPL_TEXT_EMPTY` | The template is empty. Write what the assistant should produce. |
| `TPL_BUILTIN_TIP` | This template comes with the app and cannot be deleted. |
| `TPL_DEFAULT_TIP` | Choose another default template before you delete this one. |
| `TPL_DELETE_CONFIRM` | Delete the template "{name}"? Summaries already written with it are kept. — buttons: `Cancel` / `Delete template` |
| `TPL_RESTORE_CONFIRM` | Replace your text with the original text of this template? — buttons: `Cancel` / `Restore` |
| `STO_FOLDER_LBL` | Data folder |
| `STO_FOLDER_HINT` | All recordings, transcripts and settings are here. Nothing is stored anywhere else, except a backup if you choose a folder for it below. |
| `STO_FOLDER_USAGE` | Used: {size} in {n} meetings. Free on this disk: {free}. |
| `STO_BTN_CHANGE` | Change… |
| `STO_BTN_OPEN` | Open folder |
| `STO_KEEP_LBL` | Keep audio |
| `STO_KEEP_FOREVER` | Forever |
| `STO_KEEP_DAYS` | Delete audio after {n} days |
| `STO_KEEP_HINT` | Transcripts and summaries are always kept. |
| `STO_RETENTION_CONFIRM` | Delete audio after {n} days? The audio of {count} meetings is older than that and will be deleted now. Transcripts and summaries are kept. You cannot undo this. — buttons: `Cancel` / `Delete old audio` |
| `STO_DISK_HEAD` | Low disk space |
| `STO_DISK_WARN` | Warn me before recording when free space is below {n} GB |
| `STO_DISK_STOP` | Recording stops safely by itself when free space is below {limit}. |
| `STO_BACKUP_HEAD` | Backup |
| `STO_BACKUP_DAILY` | Back up every day |
| `STO_BACKUP_LBL` | Backup folder |
| `STO_BACKUP_CHOOSE` | Choose… |
| `STO_BACKUP_NONE` | None chosen |
| `STO_BACKUP_HINT` | Choose a folder on another disk, such as a USB disk. Everything is copied there, sound included. Without a folder, only the transcripts, summaries and notes are copied every day, and only to this same disk. |
| `STO_BACKUP_KEEPS` | Meetings that you delete in the app stay in the backup. |
| `STO_BACKUP_RUNNING` | Backing up… {p} % |
| `STO_BACKUP_INSIDE` | The backup cannot be inside the data folder, or contain it. Choose another folder. |
| `STO_BACKUP_OTHER` | That folder has a backup of other meetings, so nothing was changed there. Choose another folder. To use those meetings, open the backup with "Change…" above. |
| `STO_BACKUP_STOPPED` | The backup stopped because a recording started or the app was closed. Start it again after the meeting; the daily backup goes on by itself. |
| `STO_BACKUP_DAMAGED` | The file with your transcripts is damaged, so it was not copied. The last good backup was not changed. |
| `STO_BACKUP_NO_START` | The backup cannot start while a recording runs. Try again after the meeting. |
| `STO_BACKUP_BTN` | Back up everything now |
| `STO_BACKUP_LAST` | Last backup: {datetime} |
| `STO_BACKUP_NEVER` | Last backup: never |
| `STO_BACKUP_ERR` | The backup could not be saved to {path}. Check that the disk is connected and that you may write there. |
| `STO_BACKUP_SPACE` | The disk of {path} is too full. The backup needs {size} free. |
| `FOLDER_TITLE` | Change the data folder |
| `FOLDER_NEW` | New folder: {path} |
| `FOLDER_MOVE` | Move my {n} meetings ({size}) to the new folder |
| `FOLDER_EMPTY` | Start empty in the new folder. My old meetings stay where they are and will not be shown. |
| `FOLDER_RESTART` | The app will restart. |
| `FOLDER_BTN_CONTINUE` | Continue |
| `FOLDER_HAS_DATA` | This folder already has MeetMerge data ({n} meetings). The app will use it. |
| `FOLDER_BTN_USE` | Use this folder |
| `FOLDER_MOVING` | Moving your meetings… {p}% |
| `FOLDER_NO_SPACE` | The new disk has only {free} free. Your meetings need {size}. Choose another folder or free some space. |
| `FOLDER_NO_WRITE` | The app cannot write to {path}. Choose a folder inside Documents or on another disk. |
| `FOLDER_MOVE_FAIL` | The move did not finish. Nothing was lost: your meetings are still in {old_path}. Try again. |
| `FOLDER_BUSY` | The data folder cannot be changed while a recording, a transcription job or a backup is running. Try again when they are finished. |
| `ABOUT_VERSION` | version {version} |
| `ABOUT_PRIVACY` | Your meetings stay on this PC. The app sends nothing anywhere unless you turn on the Remote GPU engine, the web connector, or the summary service. The app collects no usage data. |
| `ABOUT_LOGS` | Log files |
| `ABOUT_LOGS_HINT` | Logs never contain what was said in meetings. |
| `ABOUT_LICENCES` | Licences of the open-source parts |
| `ABOUT_BTN_SHOW` | Show |

### 5.11 Dialogs and notices

| ID | Text |
|---|---|
| `FIRST_TITLE` | Welcome to MeetMerge |
| `FIRST_READY` | MeetMerge is ready. You do not need to set up anything. |
| `FIRST_CHECK_HEAD` | Sound check |
| `FIRST_MIC_HINT` | Say something. The bar should move. |
| `FIRST_HOW_HEAD` | How to record |
| `FIRST_HOW_BODY` | The app lives next to the clock. Click the icon, then press Start recording. |
| `FIRST_FOLDER` | Your meetings are saved on this PC in: |
| `FIRST_FOLDER_LINK` | Change in Settings |
| `FIRST_BTN` | Start using the app |
| `RECOVER_TRAY` | The app closed during a recording on {date} at {time}. The recording was recovered. Click to open it. |
| `RECOVER_LIB_BANNER` | The app closed during a recording on {date} at {time}. The recording was recovered and is in your list. |
| `RECOVER_BTN_OPEN` | Open |
| `RECOVER_FAIL_TITLE` | A recording could not be recovered |
| `RECOVER_FAIL_BODY` | The app closed during a recording on {date} at {time}, and the audio file is damaged. The file has been kept. Someone technical may be able to repair it. |
| `DEL_TITLE` | Delete this meeting? |
| `DEL_TITLE_MANY` | Delete {n} meetings? |
| `DEL_BODY` | It goes to the recycle bin with its audio, transcript, summaries and notes. You can bring it back for {days} days. After that it is deleted for good. Copies in a backup stay there. |
| `DEL_JOB_LINE` | The transcription job for this meeting will be stopped. |
| `DEL_BTN` | Delete meeting |
| `DEL_BTN_MANY` | Delete {n} meetings |
| `DEL_DONE` | Moved "{title}" to the recycle bin. |
| `DEL_ERR` | "{title}" could not be deleted because a file is in use. Close other programs that use the audio, then try again. |
| `DEL_RECORDING_TIP` | Stop the recording first. |
| `DEL_AUDIO_TITLE` | Delete the audio of this meeting? |
| `DEL_AUDIO_BODY` | The transcript, summaries and notes are kept. You will not be able to listen to the meeting or transcribe it again. You cannot undo this. |
| `DEL_AUDIO_BTN` | Delete audio |
| `DISK_WARN_TITLE` | Low disk space |
| `DISK_WARN_BODY` | Only {free} is free on disk {drive}. This is enough for about {hours} of recording. Free some space, or record anyway. |
| `DISK_BTN_ANYWAY` | Record anyway |
| `DISK_BTN_OPEN` | Open data folder |
| `DISK_BLOCK_TITLE` | Not enough disk space to record |
| `DISK_BLOCK_BODY` | Only {free} is free on disk {drive}. Free at least {needed}, then press Start recording again. |
| `DISK_REC_LOW` | Disk space is low ({free} free). Recording continues. Free some space soon. |
| `DISK_REC_STOPPED` | Recording stopped because the disk is almost full. The recording up to this moment is saved. Free some space, then start again. |
| `DISK_REC_STOPPED_TRAY` | Recording stopped: the disk is almost full. The recording is saved. |
| `REDO_TITLE` | Transcribe again |
| `REDO_ENGINE` | Engine |
| `REDO_MODEL` | Model |
| `REDO_LANG` | Language |
| `REDO_NOTE` | The transcript you have now stays until the new one is ready. Then it is replaced. Text you corrected by hand and speaker names you changed will be lost. |
| `REDO_LANG_HINT` | The language is for this meeting only. For new meetings, choose it in Settings, Transcription. |
| `REDO_PRIVATE_HINT` | This meeting is private, so it can only be transcribed on this PC. |
| `REDO_NO_AUDIO` | Not possible: the audio of this meeting was deleted. |
| `REDO_BTN` | Transcribe |
| `SPK_TITLE` | Rename speaker |
| `SPK_MERGE_TITLE` | The same person? |
| `SPK_MERGE` | This meeting already has a speaker named {other}. If both are the same person, all {n} lines of "{name}" become lines of {other}. You cannot undo this. |
| `SPK_MERGE_YES` | Same person, join them |
| `SPK_MERGE_NO` | Cancel |
| `SPK_LBL` | New name for "{name}" |
| `SPK_HINT` | This changes all {n} lines of this speaker in this meeting. |
| `SPK_BTN` | Rename |
| `SPK_NAME_EMPTY` | Enter a name. |
| `QUIT_TITLE` | Stop recording and quit? |
| `QUIT_BODY` | A recording is in progress ({time}). If you quit, the recording stops and is saved. |
| `QUIT_BTN_KEEP` | Keep recording |
| `QUIT_BTN_STOP` | Stop and quit |
| `BTN_CANCEL` | Cancel |
| `ERR_DB` | The meeting list could not be opened. Restart the app. If this message comes back, check that the data folder ({path}) is reachable. |
| `ERR_DB_LOCKED` | Your change could not be saved right now. Try again in a moment. |
| `ERR_UNEXPECTED` | Something went wrong. Your recordings are safe. Restart the app. If it happens again, open About and send the log file to someone who can help. |

---

## 6. Keyboard and accessibility

### 6.1 Shortcuts

All are window shortcuts (they work when the main window has focus) except the global hotkey.

| Keys | Action | Where |
|---|---|---|
| Ctrl+R | Start recording / Stop | Main window |
| Ctrl+Shift+R | Pause / Resume | Main window |
| (configurable; later-S) | Start / Stop from any app | Global |
| Ctrl+F | Go to the search box | Main window |
| Esc | Clear search; cancel an edit; close a dialog | - |
| Ctrl+, | Open Settings | Main window |
| Ctrl+J | Open Transcription jobs | Main window |
| Up / Down | Move in the meeting list or transcript | List, transcript |
| Enter | Open the meeting / play from the line | List / transcript |
| F2 | Rename the meeting / edit the line | List or title / transcript |
| Delete | Delete the selected meeting (asks first) | List |
| Space | Play / Pause | Meeting page, when focus is not in a text field |
| Ctrl+Left / Ctrl+Right | Back / forward 10 seconds | Meeting page |
| Ctrl+Shift+C | Copy for AI | Meeting page |
| Ctrl+E | Open the Export menu | Meeting page |
| Ctrl+1 / Ctrl+2 / Ctrl+3 | Transcript / Summaries / Notes tab | Meeting page |
| Ctrl+C | Copy the selected transcript lines | Transcript |
| Ctrl+S | Save | Settings |
| Alt+Up / Alt+Down | Move the engine up / down | Settings, fallback order |
| Shift+F10 or Menu key | Open the context menu | List, transcript |

Shortcuts are shown in tooltips. Menu items show them on the right.

### 6.2 Tab order

Set with `QWidget.setTabOrder`, left to right and top to bottom:

- **Recording pop-up:** Start/Stop → Pause → Private → warning button (if any). Start/Stop has focus when the pop-up opens, so Enter or Space starts recording.
- **Main window:** Start/Stop → Pause → Private → Settings gear → Search → Show filter → Tag filter → Meeting list (one tab stop; arrows inside) → Title edit → Tags → Private → Copy for AI → Export → More → banner buttons → Tab bar → Tab content (transcript is one tab stop; arrows inside) → Player: Play, Back, Forward, Seek, Speed, Volume, Follow → status-strip link.
- **Settings:** Page list (one stop; arrows change page) → page fields top to bottom → Cancel → Save.
- **Dialogs:** fields → the safe button → the action button. The safe button (Cancel, Keep recording, Keep audio on this PC) is the default for anything that deletes or sends data. For harmless dialogs (Rename, Transcribe again) the action button is the default.

### 6.3 Accessibility rules

- **Focus is always visible:** 2px `accent` ring on every focusable control, including list rows and custom widgets. Do not remove Qt's focus rectangle without replacing it in QSS (`:focus { border: 2px solid <accent>; }`). In the custom delegates, draw the ring in `paint()` when `State_HasFocus` is set.
- **Never colour alone.** Every status has an icon and a word. Meters have a level word. The current transcript line has a bar as well as a tint. Fields with errors have an icon and text. Tray states differ in shape.
- **Sizes.** Click targets at least 32 x 32px (24px absolute minimum for the tag x). At least 8px between separate targets. Main buttons 40px. No text under 12px.
- **Names for screen readers.** Call `setAccessibleName` on every icon-only button, both meters, the seek and volume sliders, and the status badge (name = its label). Use the tooltip text as the name. Custom list delegates must give a full row text through the model's `AccessibleTextRole`, for example "Client call: pricing, private, 25 December, 52 minutes, Ready".
- **Labels.** Every input has a visible `QLabel` linked with `setBuddy`. Hints are not a replacement for labels.
- **Windows settings.** Use the system font size as the base where Windows text scaling is set; layouts must use Qt layouts (no fixed positions) so text can grow 150% without clipping. Text in buttons must never be cut; let buttons grow.
- **High contrast.** When Windows high-contrast mode is on, drop the custom stylesheet colours and use the system palette; keep icons and words.
- **No time pressure.** Nothing important disappears by itself: status messages that matter are also banners; the device-change banner (15 s) is also written into the transcript as an event row.
- **Blinking.** The record dot blinks about 0.7 times a second, far under the 3-per-second limit. Nothing else blinks.

---

## 7. Version 1 scope

### Build in version 1

| Area | Included |
|---|---|
| Tray | Icon with all six states, menu, tray messages, pop-up recording panel |
| Recording panel | Start, Stop, Pause, timer, two live meters with level words, device names, silence warning, device-change notice, Private tick, disk checks and disk stop |
| Library | List with groups, search across everything, Show filter, tag filter, status badges with progress, empty states, context menu |
| Meeting page | Header with title, date, duration, tags, Private, engine; Transcript tab with click-to-play, edit line, rename speaker, event rows; Summaries tab with picker, clickable citations, copy, delete; Notes tab; player bar |
| Actions | Copy for AI (with template menu), export Markdown / text / JSON, Transcribe again, Delete meeting, Delete audio only |
| Jobs | Jobs window, status strip, retry / use this PC / cancel, Details |
| Settings | General (name, start with Windows), Audio, Transcription (General, This PC, Remote GPU, three Test flows), AI assistants groups 1 to 3 with setup steps and two Test flows, Summary templates, Storage (folder, retention, disk limit), About |
| Notices | First run, crash recovery, first upload, delete, disk space, quit while recording, change data folder |
| Theme | Light theme, built from tokens |

### Later (should-haves): leave room, do not build

| Item | Req | Where the room is |
|---|---|---|
| Dark theme and "Same as Windows" | UI-8 | Token table already has dark values; Theme row in General |
| Global hotkey | REC-11 | Hotkey row in General |
| Consent reminder and tick | REC-12 | Dialog 3.2.1; consent label in the header; setting in General |
| Merge speakers, move one line | SP-5 | Extra items in the speaker menu |
| Remove echo of other people from the mic | SP-6 | One tick on Transcription, General |
| Special words | TR-13 | Box on Transcription, General |
| Speech API engine | TR-14 | Fourth tab on Transcription |
| Built-in summary by API | AI-7 | Group 4 on AI assistants; button on the Summaries tab |
| Subtitles and Word export | ST-7 | Two more items in the Export menu |
| Backup | ST-8 | Built: block on Storage |
| Recycle bin | ST-9 | Built: link under the meeting list |
| Go back a version | - | Built: button in Settings, About, and in the message when the app cannot start |
| Full keyboard access as a tested promise | UI-9 | The shortcuts in 6.1 cost little; build them with each screen, but full testing is later |

### Not planned in this design

Auto-start when a meeting app opens (REC-15), live transcript during the meeting, editing a summary inside the app, finding text inside one open transcript (use the library search), waveforms, multiple windows per meeting.

---

## 8. Notes for the developer

- **One stylesheet.** Build the QSS string from the token dict at start-up and on theme change; apply it with `QApplication.setStyleSheet`. Use the `Fusion` style as the base so QSS behaves the same on Windows 10 and 11.
- **Custom-painted widgets** (only these): `LevelMeter`, the meeting list delegate, the transcript delegate, the status badge, the tray icons. Everything else is a standard control with QSS.
- **Shared widgets:** `RecordingPanel` (two layouts), `Banner`, `StatusBadge`, `LevelMeter`, `CopyField` (read-only mono text + Copy button), `TestRow` (Test button + busy line + result line + Details).
- **State comes from signals.** The panel, tray and list must all read the same recorder and queue state objects. Nothing in the UI keeps its own copy of "are we recording".
- **Never block the UI thread.** Tests, exports, moving the data folder and searching run in worker threads; the UI shows a busy state and stays usable. Recording never waits for the UI.
- **Dialog buttons:** right-aligned, safe action on the left, main action on the right, 8px apart.
- **Dates and numbers:** use `QLocale.system()` for dates, times and sizes.

---

## 9. Open questions and guesses

These were decided here so the developer is not blocked. The supervisor should confirm them.

1. **First-upload notice (TR-6).** "Before the first upload of any meeting" is read as: once, the first time the remote engine is chosen or used, plus an optional "ask every time" setting. Transcription starts by itself after Stop, often when the user has left, so the question is asked in Settings when the engine is chosen, not at the end of a meeting.
2. **Web connector default (AI-2).** "Listens on localhost by default" is read as: when it is on, it listens only on this PC. Whether it is **on** after install is not stated. This design ships it **off** (privacy, Q-2). The architecture may need it on; then only the tick's default changes.
3. **"Let other devices connect".** The requirements say exposing to the internet is the user's choice but do not say how. This design gives one tick that makes the server listen beyond this PC, and tells the user that a public https address is their own job (tunnel). The app does not start a tunnel.
4. **Editing and Transcribe again (UI-4 with TR-12).** A new transcript replaces hand corrections and speaker names. The dialog warns about it. Keeping corrections across a re-transcription is not designed.
5. **Delete audio only.** REC-13 says audio is kept "until the user deletes it", but ST-5 only describes deleting a whole meeting. This design adds "Delete audio only".
6. **Listening to an old meeting while recording.** Playback goes to the speakers, so it would be recorded into the new meeting as "what you hear". This design does not block it. Suggested rule: when recording, pressing Play first shows a one-line warning ("This sound will also be recorded in the current meeting.") with `Play anyway` / `Cancel`. Not in the microcopy tables yet; confirm first.
7. **Pause.** Assumed: nothing is recorded while paused, the timer shows recorded time, and the pause is written into the transcript as an event row.
8. **Defaults guessed here:** start with Windows on; low-disk warning 2 GB; hard stop 500 MB and not configurable; HTTP port 8765; local model "small"; placeholder names in the remote command. The architecture decides these.
9. **Silence warning for the microphone.** A user who only listens, or who is muted in the meeting app, is still heard by this app's microphone stream, so the warning should rarely be false. But a user with a hardware mute switch will get it each time. The setting on the Audio page turns the warning off for both streams together; a separate switch per stream may be wanted later.
10. **ChatGPT steps (AI-5).** The steps in group 3 are a shape, not final text. ChatGPT's connector rules must be checked when this page is built.
11. **Copy for AI on long meetings.** A 3-hour transcript can be larger than some assistants accept in one paste. The app warns (`COPY_AI_DONE_LONG`) but does not split the text.
12. **Private and Copy for AI.** Copy for AI works on private meetings with no extra warning, because the user is doing it by hand. "Private" is explained as "audio stays on this PC"; the text can still leave if the user pastes it or allows assistant access.
