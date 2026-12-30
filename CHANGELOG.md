# Changelog

## 0.11.0 (not released yet)

First public release under the name VAIVOX. It replaces WhisperAttackAPI `v1.2.2-api.2`: the
version numbers start again, so 0.11.0 is newer than 1.2.2.

### New

- **AI fallback**, off by default. When VoiceAttack does not know what you said, a language model
  picks the command you meant from your own list, or none. Works with Anthropic, OpenAI, Gemini,
  Mistral, a local model, and others.
- **Other languages**, off by default, needs the AI fallback. Give commands in French, German,
  Spanish, Italian, Portuguese, Dutch, or Polish, alone or mixed with English. Only French has been
  measured.
- **Commands of your aircraft.** VAIVOX detects the aircraft you fly and ignores the commands of the
  others. In the F-4E, "Place the wheelchocks" sends the F-4E's own command.
- **ElevenLabs Scribe v3**, with `elevenlabs_model=scribe_v3`. Scribe v2 stays the default.

### Fixed

- A command that vaguely resembled an item of the mission's F10 menu could be dropped.
- Commands beyond the first 2,000 were missing from the generated vocabulary. It is regenerated
  once, at the first start.
- The README gave an ElevenLabs cost about six times too low. A short command costs about $0.0014.

### Since WhisperAttackAPI

- Commands are corrected toward the ones your VAICOM install really has, and VAIVOX shows whether
  VoiceAttack knew them.
- The mission's F10 menu is read live from DCS, and its items can be called by voice.
- A **Commands** window lists everything you can say.
- VAIVOX needs VoiceAttack 2 and its own plugin. It installs beside WhisperAttack, but the two cannot
  run at the same time.
- `README_FIRST.txt`, in the ZIP, explains how to keep your WhisperAttack vocabulary.

### Known limits

- Aircraft detection and the F10 fix pass the automated tests, but have not been confirmed in a live
  mission.
- Calls to the mission's F10 menu must stay in English.
- The programs are not signed, so Windows may warn you at the first start.
