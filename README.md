# MeetMerge

MeetMerge is a free Windows app that records any meeting, writes down who said what, and lets Claude or ChatGPT write the summary.

It records what you hear in your headphones and what you say into your microphone. It works with Zoom, Teams, Meet or any other app, because it records the sound of your PC. No bot joins the call. **The other people get no notification, so tell them that you are recording. In many places the law requires it.**

![The start page with recent meetings](docs/screenshots/01_overview_idle.png)

[See all screenshots, dark and light](docs/SCREENSHOTS.md)

## Install

You need 64-bit Windows 10 or 11 and about 2 GB of free disk space. You do not need administrator rights. Open PowerShell and run:

```powershell
irm https://github.com/nisar87/MeetMerge/releases/latest/download/install.ps1 | iex
```

The installer puts the app in `%LOCALAPPDATA%\Programs\MeetMerge`, adds it to the Start menu and opens it. The first transcription downloads its speech models once (about 520 MB).

## Update

When a new version is out, an **Update** button appears at the bottom left. Click it, go on working while it installs, then click **Restart to update**. You can also check by hand in Settings, About.

![The Update button](docs/screenshots/40_update_available.png)

- The new version is installed beside the old one and tried out first. If anything fails, your version stays as it was.
- Every downloaded file must match the checksum of the release.
- The app does not restart while you are recording.
- Your meetings and settings are in another folder and are not touched.

The app looks for a new version when it starts and every 6 hours. You can switch this off in Settings, About.

## What it does

**Recording**
- Records the meeting sound and your microphone as two separate tracks, so your own words are always marked correctly.
- Writes to disk all the time. After a crash or a power cut, the recording is recovered at the next start.
- Warns you when there is no sound, when Windows uses another device for calls, when a device is lost and when the disk is getting full.
- If the PC sleeps during a recording, that time is left out and the meeting page says so.

**Transcription**
- On your own PC, free and private, with Whisper (`small` by default; you can choose a larger model).
- Or on a remote GPU with Whisper `large-v3`. This is faster and more accurate, but the audio leaves your PC. Long meetings are sent in parts.
- Separates the voices of the other people (Speaker 1, Speaker 2 and so on). Rename a speaker once and the whole transcript changes.
- A line with the wrong speaker can be given to the right one, and two speakers who are one person can be joined.
- Can remember voices, if you turn it on: when you have named a person, the app suggests that name in later meetings and you confirm. Voices stay on your PC, and you can delete them.
- Write down names and special words in Settings, Transcription, so they are spelled right.
- On loudspeakers your microphone also hears the other people. Most of these repeated lines are left out. Headphones still give the best result.
- If one engine fails, the app tries again and then uses the next one.

**Working with a meeting**
- Search in all transcripts, play the sound from any line, correct the text, add notes and tags.
- Export the transcript.
- Mark a meeting as **Private**: it is never sent to a remote GPU, and assistants cannot read it unless you allow it.

![A meeting with its transcript](docs/screenshots/02_meetings_transcript.png)

## Summaries with Claude or ChatGPT

There are three ways. The exact steps for each assistant are in Settings, AI assistants.

1. **Copy for AI.** One button copies the transcript with instructions. Paste it into any assistant.
2. **Connect an assistant on this PC** (Claude Desktop, Claude Code and other apps that support MCP). Ask "Summarise my last meeting", and the summary is saved in the app.
3. **Connect over a web address**, for assistants such as ChatGPT on the web. This is off until you turn it on, and it is protected by a token.

Summary templates decide what every summary contains, for example questions, requirements, important discussion, decisions and actions, each with its time in the recording. Your own notes about the meeting are used too.

An assistant can add tags and notes but cannot remove yours. When it changes a title, the app shows the old one and can put it back.

![A summary written by an assistant](docs/screenshots/03_meetings_summaries.png)

## Privacy

- Recordings, transcripts and summaries are stored in `%USERPROFILE%\MeetMerge`. You can change the folder in Settings, Storage.
- They leave your PC only when you choose it: the remote GPU, a connected assistant, or text you copy yourself (Copy for AI includes your notes).
- The app collects no usage data. It contacts GitHub to look for updates, and GitHub or Hugging Face to download the speech models.
- Tokens are kept in the Windows Credential Manager, not in a file.

## Recycle bin and older versions

A deleted meeting stays in the recycle bin for 30 days and can be brought back. If a new version gives trouble, Settings, About goes back to the version before it. Your meetings stay.

## Backup

- Every day the app copies your transcripts, summaries and notes. These copies are in the data folder, for the last 14 days.
- That does not help when the disk breaks. So choose a folder on another disk in Settings, Storage, under Backup. Everything is then copied there every day, sound included. "Back up everything now" does it at once.
- Only new and changed files are copied. Meetings that you delete in the app stay in the backup.
- A backup is not encrypted. Anyone who has the disk can read and hear your meetings.
- To get your meetings back, copy the folder "MeetMerge backup" to your PC, give the copy another name, and choose it with "Change…" in Settings, Storage. The same steps are in a text file inside the backup.

## Remote GPU

The remote engine runs a command that you can change in Settings, Transcription, Remote GPU. The ready-made preset calls `~/.local/bin/gpu-job` in WSL, a separate script that runs a job on Google Colab. **That script is not part of this repository.** Any command that takes the input files, runs `job.py` on a GPU and brings back the output folder will work. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), section 9, describes what it must do.

## How well it is tested

More than 500 automated tests run on every change. With 30 minutes of computer-made speech, Whisper `large-v3` on a Colab T4 missed 1 of 3,528 words, and 1.3 % of the words were given to the wrong speaker. Most of those mistakes have since been fixed.

Real people are harder. On 18 recorded meetings of the [AMI Meeting Corpus](https://groups.inf.ed.ac.uk/ami/corpus/) (CC BY 4.0), each with four people who mostly are not native English speakers:

- **Who spoke:** 95 to 99 % of the words went to the right person in 16 meetings. In the other two, full of quick remarks of a few words, it was 91 and 94 %. Words spoken while two people talk at once are not counted here. Recordings of only 2 to 4 minutes are less exact: 92 % on average, and somebody who says little can be missed.
- **What was said:** with the `small` model on a PC, 11 to 23 % of the words were wrong or missing while one person was speaking (9 meetings measured), and about half when several spoke at once. Check names, numbers and decisions against the sound.

Not tested yet: mixed languages in one meeting, and a real meeting of 3 hours.

## Remove the app

1. Quit MeetMerge from its icon next to the clock. If you turned on "Start MeetMerge when Windows starts", turn it off first.
2. Delete the folder `%LOCALAPPDATA%\Programs\MeetMerge` and the Start menu entry.
3. Your meetings stay in `%USERPROFILE%\MeetMerge`. Delete that folder too if you do not want them.

## For developers

You need [uv](https://docs.astral.sh/uv/).

```powershell
git clone https://github.com/nisar87/MeetMerge.git
cd MeetMerge
uv sync
uv run meetmerge-gui
```

```powershell
uv run pytest                  # no GPU, network or audio device needed
uv run pytest -m hardware      # uses the real headset and microphone
uv run python scripts/make_screenshots.py        # draws docs/screenshots again; add "light" for the light theme
```

Tests must set `MEETMERGE_HOME` to a folder inside `.tmp/` (the test fixtures do this). Never use the real data folder.

**To publish a new version**, change `version` in `pyproject.toml`, run `uv lock`, commit, and push a tag with the same number:

```powershell
git tag v0.5.0
git push origin main v0.5.0
```

GitHub then runs the tests and publishes the release. Installed copies show the Update button the next time they look.

- [Requirements](docs/REQUIREMENTS.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Interface specification](docs/UI-SPEC.md)
