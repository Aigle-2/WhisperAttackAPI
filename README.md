# VAIVOX - STT Backends for VoiceAttack

This repository provides a single-server approach for using modern speech-to-text (STT) backends with VoiceAttack, replacing Windows Speech Recognition with accurate push-to-talk transcription.

This fork keeps the WhisperAttack workflow but adds a provider-agnostic STT backend layer. The default backend is ElevenLabs Scribe v2 for API-based transcription that does not consume the GPU DCS needs. The original local `faster_whisper` workflow remains available as a configurable fallback.

This is a fork for further integration of **KneeboardWhisper** by the amazing creator [@BojoteX](https://github.com/BojoteX). A special thank you goes to [@hradec](https://github.com/hradec), whose original script used Google Voice Recognition, [@SeaTechNerd83](https://github.com/SeaTechNerd83) for helping combine the two approaches and creating a VA plugin and finally [@sleighzy](https://github.com/sleighzy) for VAICOM implementation and the lengthy list of bug fixes and enchancements that would fill this page

In short, SeaTechNerd83 and I combined the two scripts to run voice commands through Whisper using BojoteX's code and then pushed it into VoiceAttack using hradec's code. To speed this up, I unified the codebase into one file and made it run a server to send commands to VoiceAttack. With the default API backend (ElevenLabs), VAIVOX uses no GPU at all. The optional local `faster_whisper` backend runs on any Nvidia GPU with 6GB or more of VRAM alongside DCS (RTX 2060 6GB and GTX 1070 8GB confirmed working stutter-free alongside DCS in VR), or on CPU.

> **VAIVOX** is an independent companion project for the DCS voice ecosystem. It is **not
> affiliated with, or endorsed by, VAICOM Community** — it simply works alongside it.
> VAICOM(PRO)-Community is the community-maintained, open-source successor to VAICOM PRO
> ([VAICOM-Community on GitHub](https://github.com/Penecruz/VAICOM-Community)).
> VAIVOX is a divergence of [WhisperAttack](https://github.com/BojoteX/KneeboardWhisper) /
> KneeboardWhisper; see the credits above.

---

## Features

- **Provider-agnostic STT backends**:
  - Records mic audio on demand (via socket commands).
  - Transcribes the `.wav` file using the configured backend.
  - Sends recognized text into VoiceAttack.
  - Pushes transcribed text to clipboard - (perfect for voice to text DCS Chat...)
  - Supports the original local `faster_whisper` backend.
  - Supports ElevenLabs Scribe v2 via API.
  - Supports OpenAI `gpt-4o-transcribe` via API.
  - Supports Deepgram Nova-3 via API.

- **VoiceAttack Command Plugin**
  - Sends "start" / "stop" recording commands through VoiceAttack and reconnects cleanly
    after VoiceAttack restarts.

- **AI fallback (optional, off by default)**
  - When VoiceAttack does not know what you said, a language model picks the command you most
    likely meant from your own command list, or none.
  - Works with any provider: see [AI fallback](#ai-fallback).

- **Advantages:**
  - API-backed STT avoids using GPU resources needed by DCS.
  - Local Whisper can still be used offline when preferred.
  - Push-to-Talk style workflow with VoiceAttack press & release.
  - STT keyterms can bias recognition toward DCS, VAICOM, ATC, callsigns, and airfields.

---

## VAICOM integration

Instructions for integrating with VAICOM can be located in the [VAICOM INTEGRATION](./VAICOM%20PRO/VAICOM_INTEGRATION.md) documentation.

---

## Requirements

- **Windows**, **DCS World**, and a microphone set as the Windows default input.
- **[VoiceAttack 2](https://voiceattack.com)**, version 2.1.8 or later. VoiceAttack 1 is not supported.
- **[VAICOM Community](https://github.com/Penecruz/VAICOM-Community)**, to turn the commands into DCS radio calls.
- **An API key** for one speech-to-text provider: ElevenLabs (default), OpenAI, or Deepgram.
  VAIVOX sends it only what you say while holding push-to-talk. See the
  [cost estimate](#elevenlabs-cost-estimate).
- A graphics card is only needed for the local `faster_whisper` backend, which needs no API key.

---

## Installation

You do not need Python, Git, or any developer tool.

1. Download `VAIVOX v<version>.zip` from [GitHub Releases](https://github.com/Aigle-2/WhisperAttackAPI/releases)
   and extract it anywhere, for example to your Desktop.
2. Double-click `Set STT API Key.cmd` and paste your provider's API key.
3. Close VoiceAttack, then double-click `Install VAIVOX VoiceAttack Plugin.exe`.
4. In VoiceAttack, turn off speech recognition and enable plugins: steps 1 and 2 of
   [Configuring VoiceAttack](#configuring-voiceattack).
5. Connect your push-to-talk buttons to VAIVOX with the
   [VAICOM guide](./VAICOM%20PRO/VAICOM_INTEGRATION.md). Without VAICOM, create the
   [recording commands](#4-create-recording-commands) instead.
6. Double-click `VAIVOX.exe`, then start DCS.

The programs are not signed, so Windows may show "Windows protected your PC". Choose **More info**,
then **Run anyway**.

**VAIVOX changes one DCS file.** To read the mission's F10 menu and your aircraft, it adds a block
to `Scripts\UI\RadioCommandDialogPanel\RadioCommandDialogsPanel.lua`, which VAICOM also edits. If
it does so while DCS is running, VAIVOX asks you to restart DCS.

- To prevent it, set `vaicom_f10_live_menu=false` in `settings.cfg` before the first start. You lose
  the F10 commands and aircraft detection.
- To undo it, set the same option, then repair DCS and let VAICOM reinstall its own changes. The file
  as it was before VAIVOX is kept beside it as `RadioCommandDialogsPanel.lua.vaivox-backup`.

Keep the folder structure intact. Do not move only the `.exe` file elsewhere; it must stay
beside `_internal`, `settings.cfg`, `fuzzy_word.jsonl`, `word_mapping.jsonl`, the icon
files, and the `VoiceAttack\` release assets.

The release folder is expected to look like this:

```console
VAIVOX v<version>\
  _internal\
  VAIVOX.exe
  Install VAIVOX VoiceAttack Plugin.exe
  settings.cfg
  fuzzy_word.jsonl
  word_mapping.jsonl
  vaivox_icon.png
  add_icon.png
  Set STT API Key.cmd
  README_FIRST.txt
  LICENSE
  THIRD_PARTY_NOTICES.md
  VoiceAttack\
    VAIVOX - VA Profile.vap
    Apps\
      VAIVOX\
        VaivoxVAPlugin.dll
        VaivoxVAPlugin.deps.json
```

`Install VAIVOX VoiceAttack Plugin.exe` copies `VaivoxVAPlugin.dll` into
`%APPDATA%\VoiceAttack2\Apps\VAIVOX`. When a local VoiceAttack install is detected, it
also **removes** any stale VAIVOX plugin copy from that install's `Apps` folder —
the plugin lives only in the user Apps folder, so VoiceAttack never warns about a duplicate
plugin GUID.

The VoiceAttack plugin connects to the VAIVOX server on `127.0.0.1:65432`. Because VAIVOX
ships a freshly-GUID'd plugin (separate from upstream WhisperAttack), re-point each
VoiceAttack command's plugin function to the **VAIVOX** plugin — see
[plugin/VaivoxVAPlugin/README.md](plugin/VaivoxVAPlugin/README.md).

VAIVOX is intended to install side by side with upstream WhisperAttack: it uses its own
plugin GUID, VoiceAttack app folder, profile name, log, config, and
`%LOCALAPPDATA%\VAIVOX` data directory. Running both STT servers at the same time is not
supported in this release because the default localhost ports remain `65432` and `65433`.

For the local socket/API/telemetry posture, see [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md).

---

## Configuration

The default configuration files are stored beside the VAIVOX application. Custom configuration can be kept in
files of the same name in the `C:\Users\username\AppData\Local\VAIVOX` directory. These custom files can be created
if they do not exist and can be used to override (or add to for word mappings) the default configuration.

Keeping custom configuration at that location means it will not be overwritten when installing later versions of VAIVOX.

See below for the list of configuration files.

### settings.cfg

The `settings.cfg` file contains configuration for VAIVOX.

The default values should cover most cases but can be changed:

- `stt_backend` - The speech-to-text backend to use, `elevenlabs` by default in this fork.
  - Supported values: `elevenlabs`, `openai`, `deepgram`, `faster_whisper`
- `stt_language` - Language hint for transcription, `en` by default for VAICOM English commands.
- `stt_timeout_seconds` - API request timeout in seconds.
- `stt_keyterm_sources` - Comma-separated sources used to build provider keyterms without duplicating vocabulary in `settings.cfg`.
  - Supported values: `custom`, `phonetic_alphabet`, `fuzzy_words`, `word_mapping_replacements`, `word_mapping_aliases`, `dcs_default`, `vaicom`, `mission_f10`
- `stt_keyterms_extra` - Optional comma-separated extra provider keyterms. Prefer structured vocabulary for domain terms.
- `elevenlabs_api_key_env` - Environment variable containing the ElevenLabs API key. Defaults to `ELEVENLABS_API_KEY`.
- `elevenlabs_model` - ElevenLabs model ID, `scribe_v2` by default. `scribe_v3` is also told the [other languages](#other-languages) you selected.
- `elevenlabs_no_verbatim` - Removes filler words and false starts when supported. Defaults to `true`.
- `elevenlabs_tag_audio_events` - Enables or disables audio event tags. Defaults to `false`.
- `elevenlabs_timestamps_granularity` - Timestamp granularity. Defaults to `none` because VoiceAttack only needs text.
- `elevenlabs_max_keyterms` - Maximum generated keyterms to send to ElevenLabs. Defaults to `900`.
- `elevenlabs_max_keyterm_chars` - Maximum characters per ElevenLabs keyterm. Defaults to `50`.
- `openai_api_key_env` - Environment variable containing the OpenAI API key. Defaults to `OPENAI_API_KEY`.
- `openai_model` - OpenAI transcription model ID, `gpt-4o-transcribe` by default.
- `openai_include_keyterms_in_prompt` - Adds generated DCS/VAICOM keyterms to the OpenAI transcription prompt.
- `openai_max_prompt_keyterms` - Maximum generated keyterms to include in the OpenAI prompt.
- `openai_prompt_keyterm_char_budget` - Maximum generated keyterm text length to add to the OpenAI prompt.
- `deepgram_api_key_env` - Environment variable containing the Deepgram API key. Defaults to `DEEPGRAM_API_KEY`.
- `deepgram_model` - Deepgram model ID, `nova-3` by default.
- `deepgram_smart_format` - Enables Deepgram smart formatting. Defaults to `true`.
- `deepgram_detect_language` - Lets Deepgram detect the spoken language instead of sending `stt_language`.
- `deepgram_max_keyterms` - Maximum generated keyterms to send as Deepgram `keyterm` parameters.
- `whisper_model` - The Whisper model to use, `small.en` by default. See the table at the bottom of the README file for options.
  - A smaller size can be specified for reducing the amount of VRAM used, e.g. `base.en` or `tiny.en`
- `whisper_device` - Which device to run the Whisper transcription process on, `GPU` (default) or `CPU`
- `theme` - To display the VAIVOX UI in light or dark mode. Valid values: 
  - `default` - this will use the current theme you have set for Windows
  - `dark` - dark mode
  - `light` - light mode
- `voiceattack_await_result` - Read the plugin's match reply after each dispatched command (ADR-0006). Defaults to `true`; set to `false` to restore fire-and-forget dispatch.
- `voiceattack_read_timeout` - Per-read reply timeout in seconds for the return channel. Defaults to `0.5`; the overall reply deadline is 3x this value.
- `snap_high` / `snap_low` / `snap_margin` - Phrase-snap thresholds (ADR-0011). An inverted band set is reverted to the eval-calibrated defaults with a warning.
- `mission_f10_poll_enabled` / `mission_f10_poll_interval_seconds` / `mission_f10_log_path` / `mission_f10_max_phrases` - Mission F10 overlay polling from the VAICOM log. Leave the path empty for auto-discovery.
- `mission_f10_verbose_logging` - Detailed diagnostic block on each F10 poll (also toggleable in the Settings window).
- `vaicom_f10_live_menu` - Enable the live DCS F10 menu link (hook self-install + UDP menu listener, ADR-0012). Defaults to `true`.
- `vaicom_f10_host` / `vaicom_f10_port` - Where F10 action datagrams are sent (defaults `127.0.0.1:33491`).
- `vaicom_f10_menu_port` - UDP port receiving the DCS hook's menu snapshots (default `33493`).
- `dcs_install_dir` - DCS World install root override. Leave empty to auto-discover via the registry and Steam.
- `api_enabled` / `api_host` / `api_port` / `api_token` / `api_actions_enabled` / `api_max_post_bytes` - Optional localhost introspection API (ADR-0010), off by default. Mutating actions additionally require `api_actions_enabled=true`.
- `telemetry_enabled` - Local-only reconciliation telemetry (ADR-0006). Defaults to `true`.
- `vocab_auto_learn` - `false` by default (recommended): near-miss learning proposals are only logged for human review (see `GET /near-misses`). When `true`, proposals are written automatically as LEARNED entries — score-gated, merged by term, capped with LRU eviction, and reversible via the gated `POST /vocabulary/forget` action.

- `llm_enabled` / `llm_provider` / `llm_model` / `llm_base_url` / `llm_api_key_env` / `llm_protocol` / `llm_timeout_seconds` / `llm_effort` / `llm_max_candidates` / `llm_extra_body` - The [AI fallback](#ai-fallback), off by default.
- `llm_translation_enabled` / `llm_languages` - [Other languages](#other-languages), off by default. Codes: `fr`, `de`, `es`, `it`, `pt`, `nl`, `pl`.

### AI fallback

VoiceAttack needs the exact wording of a command. With the AI fallback on, saying "Switch
waypoint 4" can fire `Go to Flight plan 1 waypoint 4`. VoiceAttack is always asked first, so
commands that already work are not slowed down. A recovered command takes a second or two more.

To turn it on, set your provider's key with `Set STT API Key.cmd`, restart VAIVOX, then open
**Settings**, switch on **AI fallback**, and choose the provider and model. The window tells you
if something is missing.

| Provider | `llm_provider` | Model |
| --- | --- | --- |
| Anthropic | `anthropic` | empty for `claude-sonnet-5-6`, the only one measured on a full set of real calls |
| OpenAI, Gemini, Mistral, Groq, OpenRouter, DeepSeek, xAI, Together, Cortecs | `openai`, `gemini`, `mistral`, `groq`, `openrouter`, `deepseek`, `xai`, `together`, `cortecs` | the name your provider gives it |
| Ollama, LM Studio (on your computer, no key) | `ollama`, `lmstudio` | the name of the model you loaded |
| Any other | `custom` | the name your provider gives it; also set `llm_base_url` and `llm_api_key_env` |

With Cortecs, `llm_extra_body={"eu_native": true}` keeps requests on EU-based providers.

`custom` works with any service that offers an OpenAI-compatible or Anthropic-compatible
address, including gateways.

The choice of model matters: a small one can fire the wrong command. In our test a small local
model did so 4 times in 38. From the source tree, check yours first (38 billed requests):

```console
uv run python tools/evaluate_language_model.py --provider mistral --model <name>
```

The sentence you said and a short list of your command names are sent to the provider. See
[docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md#ai-fallback).

### Other languages

With the AI fallback on, you can also give commands in French, German, Spanish, Italian,
Portuguese, Dutch, or Polish, alone or mixed with English: "Enlève les wheel chocks" and
"Enlève les cales" both fire `Remove the Wheelchocks`, or the F-4E's own command in that aircraft.

In **Settings**, switch on **I also speak another language** and tick yours. VAIVOX then
translates your command list once, in the background, and keeps the result on your computer. It
sends about 1,000 commands per language, plus those of your aircraft the first time you fly it.
With Claude Sonnet, the first 1,141 commands cost $0.43 in French. A cheaper or local model can do it: select
it, let the translation finish, then switch back.

- Only French has been measured so far. Reports on the other languages are welcome.
- Calls to the mission's F10 menu (tower, ground, clearance) must stay in English.
- With ElevenLabs, `elevenlabs_model=scribe_v3` also tells speech recognition which languages you
  mix, while `scribe_v2` only knows about `stt_language`. To hear which one understands you
  better, read 12 sentences aloud (about $0.03) from the [source tree](DEVELOPMENT.md):

  ```console
  uv run --extra app python tools/compare_speech_to_text.py
  ```

### Commands of your aircraft

VAIVOX shows the aircraft it detects in DCS and ignores the commands of the others. In the F-4E,
"Place the wheelchocks" sends the F-4E's own `Ground Chocks Place`, and the same goes for ground
power and air. If no aircraft is shown, every command stays available.

### API key setup

For release users, use the helper included beside the exe:

```console
Set STT API Key.cmd
```

This stores the selected provider key in your Windows user environment. The key is not written to `settings.cfg`.

PowerShell alternative:

```console
setx ELEVENLABS_API_KEY "your-api-key"
setx OPENAI_API_KEY "your-api-key"
setx DEEPGRAM_API_KEY "your-api-key"
```

Restart VAIVOX after setting the environment variable.

### VAICOM keyterms

VAIVOX does **not** ship VAICOM-derived vocabulary — redistributing data derived from a
VAICOM install is a licensing grey zone (ADR-0005). Out of the box VAIVOX runs on a
generic, non-VAICOM seed (the phonetic alphabet plus widely-documented DCS callsigns and
ATC vocabulary), so recognition is biased toward DCS terms immediately.

To bias recognition toward *your* actual VAICOM install, generate the vocabulary locally.
The generator **auto-discovers** the VAICOM install (it checks `VAICOMPRO_DIR`, per-user
VoiceAttack `Apps` folders, Program Files installs, and Steam libraries from
`libraryfolders.vdf`) and writes two files into `%LOCALAPPDATA%\VAIVOX`:

- `vaicom_keyterms.txt` — STT keyterms (the `vaicom` keyterm source loads it; override the
  path with `VAIVOX_VAICOM_KEYTERMS`).
- `phrase_index.txt` — the valid command phrases the Axis B phrase snapper matches against
  (override with `VAIVOX_PHRASE_INDEX`).

Before refreshing VAIVOX, make sure VAICOM has exported its full keyword database. In the
VAICOM UI, set the correct DCS variant in **Config** so the log points at the active Saved
Games profile. For example, an OpenBeta install should show:

```text
SavedGamesFolder: C:\Users\<you>\Saved Games\DCS.openbeta
dcsprogramfolder: E:\DCS World OpenBeta
```

If VAICOM is set to its `STEAM` profile while the real DCS profile is `DCS.openbeta`,
VAICOM may write into `Saved Games\DCS` and VAIVOX will miss the enriched data. In that
case, use VAICOM **Config** -> `Use custom path`, select the DCS install root, and set the
variant to OpenBeta. Then open VAICOM **Editor** and click **FINISH**. This exports
VAICOM's enriched keyword files and copies the full keyword list to the clipboard; the
Config export/reset writes DCS-side Lua files, but it does not necessarily create
`Export\keywords.txt` / `Export\keywords.html`.

After pressing **FINISH**, also update the active VoiceAttack profile as VAICOM requests:
open VoiceAttack's profile editor, double-click **AI Communications** in the **Keyword
Collections** category, clear the existing **When I Say** field, paste the clipboard
contents, then apply/save the profile. If the command label is hard to spot, look for the
very long **When I Say** field. In VSPX mode, which VAIVOX needs, it is made of keyword lists in
square brackets. If yours is full of `*` signs instead, VAICOM is not in VSPX mode.

If this VoiceAttack profile step is skipped, VAIVOX may recognize a phrase from
`keywords.html` but VoiceAttack will still answer `Command '<phrase>' not found`.

Useful checks:

```powershell
Test-Path "$env:USERPROFILE\Saved Games\DCS.openbeta\Scripts\Export.lua"
Test-Path "<VoiceAttack Apps>\VAICOMPRO\Export\keywords.txt"
Test-Path "<VoiceAttack Apps>\VAICOMPRO\Export\keywords.html"
```

After that, press **Refresh VAICOM vocabulary** in VAIVOX, or restart VAIVOX and let the
background refresh run. VAIVOX reads `keywords.txt`, `keywords.html`, VAICOM profiles, and
WSO/RIO caches when present; this is what brings in module-specific phrases such as
`Ground Air Connect Left`.

The same can be done from the source tree:

```console
uv run python tools\generate_vaicom_keyterms.py
```

Pass `--vaicom-root` / `--saved-games` if auto-discovery misses a non-standard install or
Saved Games profile, and `--data-dir` to write elsewhere. The packaged app also honors the
`VAICOMPRO_DIR` and `DCS_SAVED_GAMES` environment variables.

The generated list is post-processed into unique words: composed phrases, numeric tokens,
low-value UI words, and code-only terms such as ICAO identifiers are removed. Technical
acronyms such as `IFF`, `TV`, and `TACAN` are placed first, high-value command words such
as `boresight`, `clearance`, and `wheelchocks` follow, then callsigns, common DCS terms,
and selected proper names. Use `--max-terms` to raise or lower the shortlist size.

Spelled aviation codes are normalized after transcription, so the keyterm list does not
need to include every code. For example, `U L M B`, `U-L-M-B`, or `E.S.N.J` are compacted
to `ULMB` and `ESNJ` before text is sent to VoiceAttack.

> VAIVOX runs this generation **automatically in the background** on first launch and
> whenever it detects your VAICOM install changed, hot-applying the new phrase index
> without a restart (ADR-0005/0009). The generator is packaged with the frozen app; the
> manual command above stays available as a fallback.

### Optional STT providers

ElevenLabs remains the default because it has worked well for DCS/VAICOM push-to-talk with French-accented English. Users can switch providers by editing `settings.cfg`:

```console
stt_backend=openai
```

OpenAI uses the official transcription endpoint with `gpt-4o-transcribe` by default. VAIVOX sends the DCS/VAICOM prompt and a budgeted set of generated keyterms as transcription context. See the official [OpenAI Speech-to-Text guide](https://developers.openai.com/api/docs/guides/speech-to-text) and [transcription API reference](https://developers.openai.com/api/reference/resources/audio/subresources/transcriptions/methods/create/).

```console
stt_backend=deepgram
```

Deepgram uses prerecorded transcription with `nova-3` by default. VAIVOX sends a budgeted set of generated DCS/VAICOM keyterms as Deepgram `keyterm` query parameters. See the official [Deepgram prerecorded audio guide](https://developers.deepgram.com/docs/pre-recorded-audio), [Nova-3 model overview](https://developers.deepgram.com/docs/models-languages-overview), and [Keyterm Prompting docs](https://developers.deepgram.com/docs/keyterm).

### ElevenLabs cost estimate

Checked on 2026-12-30. Prices change, so see the [ElevenLabs API pricing page](https://elevenlabs.io/pricing/api).

- Scribe v2 and v3 cost the same: `$0.20` per hour of audio, plus `$0.05` with keyterms, before taxes.
- With more than 100 keyterms, ElevenLabs bills each request as [at least 20 seconds](https://elevenlabs.io/docs/api-reference/speech-to-text/convert). VAIVOX sends up to 900, so a short command costs about `$0.0014`, and `$5` covers about 3,600 commands.
- To pay less, set `elevenlabs_max_keyterms=100` in `settings.cfg`. A 3-second command then costs about `$0.0002`, but fewer DCS names are favored, so more of them may be misheard.

### Building the executable (maintainers only)

Normal users should download the release ZIP and should not run this step. The recommended maintainer build is the API-only executable. It avoids bundling Torch and faster-whisper, so the package is smaller and DCS keeps priority on the GPU.

Double-click:

```console
build_api_only.cmd
```

The executable is created at:

```console
dist\release\VAIVOX v<version>\VAIVOX.exe
```

The distributable ZIP is created beside it:

```console
dist\release\VAIVOX v<version>.zip
```

Any intermediate PyInstaller output is kept under `build`; only `dist\release` is meant to be published.

The release folder contains the exe, `_internal`, `settings.cfg`, `fuzzy_word.jsonl`,
`word_mapping.jsonl`, icons, API-key helpers, `README_FIRST.txt`, the VoiceAttack plugin
installer, plus the VoiceAttack profile and plugin under `VoiceAttack\`. The maintainer checklist is
[docs/RELEASE.md](docs/RELEASE.md).

To build the larger offline-capable executable that includes the local `faster_whisper` backend, double-click:

```console
build_full.cmd
```

### Local Whisper setup

To run fully offline, update `settings.cfg`:

```console
stt_backend=faster_whisper
whisper_model=small.en
```

This requires the full executable built with `build_full.cmd` or a Python environment set up with `uv sync --extra full`.

### Structured vocabulary

VAIVOX ships default reconciliation vocabulary as JSONL source files:
`fuzzy_word.jsonl` for fuzzy correction terms and `word_mapping.jsonl` for transcription
replacement aliases. New word mappings added from the configuration screen are written to
the per-user structured vocabulary under `%LOCALAPPDATA%\VAIVOX` and apply immediately.

---

## Running VAIVOX

Double click the `VAIVOX.exe` file or shortcut. This will open an application window and start the server.

The application window will display startup logging information, including the effective STT keyterm context, the raw text transcribed from the speech, and the final cleaned up command text that was sent to VoiceAttack or DCS. The window can be closed, and then shown again from the menu in the VAIVOX icon in the Windows system tray. VAIVOX will continue running even when the window is closed.

VAIVOX will have completed loading once the "Server started and listening" message is displayed.

```
Loaded STT keyterm context:
provider: elevenlabs
sources: custom=0, phonetic_alphabet=26, fuzzy_words=..., word_mapping_replacements=..., dcs_default=24, vaicom=850
available: ... unique terms
effective: ... terms sent to elevenlabs
Loading STT backend (elevenlabs) ...
Server started and listening on 127.0.0.1:65432...
```

> The screenshots below predate the VAIVOX rebrand and still show the WhisperAttack
> branding; the workflow they illustrate is unchanged.

![VAIVOX UI and VoiceAttack](./screenshots/WhisperAttack%20UI%20and%20VoiceAttack.png)

A VAIVOX icon will be placed in your Windows system tray. Right-clicking this will give options to show the VAIVOX window, or to exit the application.

![VAIVOX system tray icon](./screenshots/WhisperAttack%20system%20tray.png)

Closing VoiceAttack does not stop VAIVOX: it reconnects when VoiceAttack starts again.

**NOTE:** There may be a slow startup time for the Whisper Model to download. This process only needs to take place once (unless you change the Whisper Model to be used)

VAIVOX will output logs to the `C:\Users\username\AppData\Local\VAIVOX\VAIVOX.log` file.

---

## Configuring VoiceAttack

The release includes `VoiceAttack\VAIVOX - VA Profile.vap` and
`VoiceAttack\Apps\VAIVOX\VaivoxVAPlugin.dll`. It is recommended to read through the steps
below to understand how the push-to-talk injection works.

### 1. Disable all speech recognition within VoiceAttack

<img width="825" alt="Disable_speech_recognition" src="https://github.com/user-attachments/assets/1bf08530-4a05-4b19-92a5-560879b50936" />

<img width="840" alt="VoiceAttack_startup" src="https://github.com/user-attachments/assets/fc0bfd3c-d0aa-4501-95ce-a31fa9c78790" />

### 2. Enable Plugin support in VoiceAttack

Go to **Options → General → Enable Plugin Support**.

![EnablePluginsVA](https://github.com/user-attachments/assets/8bb6faf2-4aa4-416b-99cd-6b9b2a6c0097)

### 3. Place Plugin in VoiceAttack Apps folder

From the release ZIP, double-click `Install VAIVOX VoiceAttack Plugin.exe`. It copies the
bundled plugin into `%APPDATA%\VoiceAttack2\Apps\VAIVOX`, the VoiceAttack 2 per-user
plugin folder. If the installer detects older `Apps\VAIVOX` copies under a VoiceAttack
install folder, it removes those stale duplicates so VoiceAttack does not load VAIVOX
twice.

If automatic detection fails, copy the contents of `VoiceAttack\Apps\VAIVOX` into
`%APPDATA%\VoiceAttack2\Apps\VAIVOX` manually. Maintainers can rebuild the plugin with
`dotnet build plugin/VaivoxVAPlugin/VaivoxVAPlugin.csproj -c Release`.

![image](https://github.com/user-attachments/assets/dcd75f43-b957-4551-86bf-650468586834)

Locate the VoiceAttack Apps Folder

![image](https://github.com/user-attachments/assets/413de21d-e7a8-4086-ad9f-c97354716ab3)

Paste the entire `VAIVOX` folder into the Apps folder

![image](https://github.com/user-attachments/assets/fd856417-34b7-4f39-b3a9-bf4ea0e79871)

If the plugin is enabled and active and everything is set up correctly, VoiceAttack should give these messages on startup:

![image](https://github.com/user-attachments/assets/287e0a3c-7891-40a1-96bf-842f26dccd77)


### 4. Create Recording commands

In VoiceAttack, go to **Edit Profile**.

#### New Command for "Start VAIVOX Recording":

- **When this command executes:**
  - Go to **Other → Advanced → Execute an External Plugin Function**.
  - **Plugin**: Point it to the 'VAIVOX' plugin
  - **Plugin Context:**

```
Start VAIVOX Recording
```

Assign a joystick or key press to this command (e.g., "Joystick Button 14 (pressed)").

![Start recording command setup (screenshot predates the VAIVOX rebrand)](https://github.com/user-attachments/assets/ee96bc06-8fe6-45b0-9999-076eb0e0cc00)

#### Another Command for "Stop VAIVOX Recording":

Same steps, except that the **Plugin Context** is:

```
Stop VAIVOX Recording
```

Assign the same joystick button but check **"Shortcut is invoked only when released."**

![Stop recording command setup (screenshot predates the VAIVOX rebrand)](https://github.com/user-attachments/assets/9c84d4f8-00c0-4525-8cda-0c0ddda24298)

---
## Adding new word mappings

Word mappings can be added to VAIVOX so that when these words are found within transcribed sentences they will be replaced with the replacement word you provide. This can aid with replacing words that are consistently transcribed incorrectly into the word you actually want.

Click the Add word mapping button to open this configuration screen. Multiple aliases can be entered, separated by semicolons, for a single replacement.

![VAIVOX add new word mapping (screenshot predates the VAIVOX rebrand)](./screenshots/WhisperAttack%20add%20new%20word%20mapping.png)

---
## Clipboard & DCS Kneeboard Integration - Optional

This script preserves BojoteX original vision for the code and copies the commands into clipboard for use with the Kneeboard.
The original repo can be found here: [https://github.com/BojoteX/KneeboardWhisper](https://github.com/BojoteX/KneeboardWhisper?tab=readme-ov-file#troubleshooting)

Do the following to enable DCS Kneeboard to transcribe what you say:
Once completed, you must say "Note" followed by what you would like to transcribe to kneeboard/clipboard

![assignments](https://github.com/user-attachments/assets/6528e6a7-4114-4fdb-a1bc-1ed68bd6a1f8)

![kneeboardwhisper](https://github.com/user-attachments/assets/71874a7d-5c09-4b8c-b174-8693653ac82f)

---

## Troubleshooting

### Library cublas64_12.dll is not found

If the below below is displayed in the logs then ensure that CUDA 12 is available, e.g. by installing the [CUDA Toolkit 12](https://developer.nvidia.com/cuda-downloads)

```console
ERROR - Failed to transcribe audio: Library cublas64_12.dll is not found or cannot be loaded
```

### ValueError: Requested int8_float16 compute type ###

For some GPUs which do not support certain compute types, i.e. do not have tensor cores, the below message will be output to the logs:

```
WARNING - GPU does not have tensor cores, major=6, minor=1
```

VAIVOX can detect this and will fallback on supported values for cuda cores.

If however the below error message is displayed then the `settings.cfg` file can be updated.

```console
ValueError: Requested int8_float16 compute type, but the target device or backend do not support efficient int8_float16 computation.
```

The `settings.cfg` file can be updated to add the below entry:

```console
whisper_core_type=standard
```

---

## Performance (AI Model)

If DCS is GPU constrained, use an API backend such as ElevenLabs so transcription does not consume VRAM. This is the default in VAIVOX:

```console
stt_backend=elevenlabs
elevenlabs_model=scribe_v2
```

If you use the local `faster_whisper` backend and VAIVOX is causing significant studders, it is likely that the current model is overloading your VRAM. In that case, reduce the local Whisper model size:

```console
stt_backend=faster_whisper
whisper_model=base.en
```

- Using smaller models will reduce VRAM and compute costs. See below for a full speed breakdown
- First activation with a new AI model will prompt the model to be downloaded which may take an extended amount of time depending on internet speed.

---

## Available models and languages

There are six model sizes, four with English-only versions, offering speed and accuracy tradeoffs.
Below are the names of the available models and their approximate memory requirements and inference speed relative to the large model.
The relative speeds below are measured by transcribing English speech on a A100, and the real-world speed may vary significantly depending on many factors including the language, the speaking speed, and the available hardware.

|  Size  | Parameters | English-only model | Multilingual model | Required VRAM | Relative speed |
|:------:|:----------:|:------------------:|:------------------:|:-------------:|:--------------:|
|  tiny  |    39 M    |     `tiny.en`      |       `tiny`       |     ~1 GB     |      ~10x      |
|  base  |    74 M    |     `base.en`      |       `base`       |     ~1 GB     |      ~7x       |
| small  |   244 M    |     `small.en`     |      `small`       |     ~2 GB     |      ~4x       |
| medium |   769 M    |    `medium.en`     |      `medium`      |     ~5 GB     |      ~2x       |
| large  |   1550 M   |        N/A         |      `large`       |    ~10 GB     |       1x       |
| turbo  |   809 M    |        N/A         |      `turbo`       |     ~6 GB     |      ~8x       |

The `.en` models for English-only applications tend to perform better, especially for the `tiny.en` and `base.en` models. We observed that the difference becomes less significant for the `small.en` and `medium.en` models.
Additionally, the `turbo` model is an optimized version of `large-v3` that offers faster transcription speed with a minimal degradation in accuracy.

Whisper's performance varies widely depending on the language. The figure below shows a performance breakdown of `large-v3` and `large-v2` models by language, using WERs (word error rates) or CER (character error rates, shown in *Italic*) evaluated on the Common Voice 15 and Fleurs datasets. Additional WER/CER metrics corresponding to the other models and datasets can be found in Appendix D.1, D.2, and D.4 of [the paper](https://arxiv.org/abs/2212.04356), as well as the BLEU (Bilingual Evaluation Understudy) scores for translation in Appendix D.3.

Enjoy your local (offline) speech recognition with OpenAI Whisper + VoiceAttack! If you run into issues, open an issue or check the logs for clues.
