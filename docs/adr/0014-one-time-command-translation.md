# ADR-0014: One-time command translation for other languages

**Status:** Accepted
**Date:** 2026-12-30
**Deciders:** Project owner (Aigle_2)

## Context

Pilots mix languages ("Enlève les wheel chocks") or speak their own ("Enlève les cales"), while
VoiceAttack commands are in English. Speech recognition already returns such sentences
correctly, and a language model understands them. The shortlist of ADR-0013 is the obstacle: it
compares spelling, so "cales" never reaches "Wheelchocks". On 20 written French and mixed
sentences, the right command was among the 30 candidates 12 times.

Sending the whole command list instead works, but it is about 15,000 tokens. With Claude
Sonnet 5.6 that is about $0.002 per command while the provider's cache is warm and $0.04 after
a few quiet minutes.

## Decision

Add an option, **off by default**, that translates the command list **once per language** and
uses the translations only to build the shortlist.

1. **What is dispatched never changes.** A translation helps to find a command. The model still
   sees and picks the original English command, and VoiceAttack receives that.
2. **Translate once, keep it on disk.** Batches of 30 run in the background and are saved as
   they arrive, so an interruption loses little and only missing commands are sent again. The
   files stay in `%LOCALAPPDATA%\VAIVOX`. They derive from VAICOM data and are never shipped
   (ADR-0005).
3. **Do not pay for aircraft that are not flown.** General commands are translated first, and
   those of an aircraft once DCS reports it. When the live menu is off, the aircraft is never
   known and everything is translated.
4. **The guards understand each language.** Number and negation words are rewritten to digits and
   "not" before the checks of ADR-0013. A language is offered only if it has an entry in
   `domain/commands/languages.py`: French, German, Spanish, Italian, Portuguese, Dutch, Polish.

## Consequences

- The right command is now among the candidates for all 20 sentences, with translations made by
  a small local model. That model then picked 18 of 20 with no wrong command.
- Claude Sonnet 5.6 was measured on the whole chain with the real VAICOM catalog, and VoiceAttack
  and DCS simulated. It translated 1,141 commands in 70 seconds for $0.43, then handled 30 of 30
  French and mixed sentences correctly in the F-4E, with a median answer time of about 1 second.
- The small local model (Gemma 4 E4B) fired a wrong command for 5 of the same 30 sentences. It is
  not good enough for French.
- Only French has been measured, on sentences written for the test. The other languages use the
  same code and need native speakers to confirm their words.
- Speech recognition must hear the mix first. ElevenLabs Scribe v2 takes a single language. Scribe
  v3 also takes a list of others, so VAIVOX sends it the selected ones. Scribe v2 stays the
  default: on 12 sentences read by a synthetic French voice, v3 was no better (7 exact against 8)
  and equally fast. `tools/compare_speech_to_text.py` repeats this on a real voice.
- Every command name is sent to the provider once per language.
- Bracketed patterns are not translated. They are found through the number they carry.
- Radio calls to the mission F10 menu stay in English: they never reach the model.
- Numbers above twelve must be transcribed as digits, which speech recognition usually does.

## Alternatives considered

- **Translate each utterance first:** a second request on every command, which doubles the wait.
- **Send the whole list:** simple, but up to twenty times the price per command.
- **Hand-written glossaries:** cheap, but someone must maintain one per language and aircraft.
- **Multilingual embeddings:** a large dependency for a list this small.
