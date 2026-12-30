# ADR-0013: Language-model fallback for unrecognized commands

**Status:** Accepted
**Date:** 2026-12-30
**Deciders:** Project owner (Aigle_2)

## Context

VoiceAttack needs the exact wording of a command. Pilots paraphrase ("Switch waypoint 4" for
"Go to Flight plan 1 waypoint 4") and speech recognition mishears ("Plates wheel chocks").
The phrase snapper (ADR-0011) compares spelling, so it cannot tell a paraphrase from a
different command, and lowering its thresholds fires wrong commands.

On 120 recorded utterances, 34 meant an existing command. The snapper alone found 9 of them.
A language model choosing from a shortlist found all 34 with no wrong command (Claude Sonnet
5.6, low effort, about 1.4 s and $0.002 per request). Smaller models were faster and cheaper
but found fewer or fired wrong commands. The prompt was written with these utterances known,
so expect somewhat less on new ones.

## Decision

Add an optional language-model step, **off by default**, after VoiceAttack has said it has no
such command.

1. **VoiceAttack answers first.** The model is asked only when the return channel confirms "no
   command". With no reply, the command may have fired, and a second one could double it.
   Mission F10 commands, kneeboard notes, and rejected actions never reach the model.
2. **The model chooses, it never writes.** VAIVOX builds a shortlist of the user's own commands
   by spelling (no embeddings, about 20 ms), and the model returns one id or "none".
3. **VAIVOX checks the choice.** The command must carry exactly the digits spoken, and a negated
   sentence cannot fire a positive command. `Eject`, `Transmit`, and `Action` commands are never
   offered. These rules hold whichever model answers.
4. **It never blocks push-to-talk.** The request runs in the background. If the pilot speaks
   again before the answer, the answer is dropped.
5. **Any provider.** A provider is a protocol plus an address. Two protocols are supported, over
   the standard library: OpenAI-compatible chat completions, which most providers, gateways, and
   local servers speak, and Anthropic Messages. Presets only fill in the address and the name of
   the key variable; `custom` reaches anything else.

A failure (no key, timeout, unusable answer) fires nothing and is shown in the window.

## Consequences

- When the feature is on, the unrecognized sentence and the shortlist leave the computer
  (see [SECURITY_MODEL.md](../SECURITY_MODEL.md)). The shortlist can hold VAICOM command names.
  They come from the user's own install and go to the provider that user chose, so ADR-0005 (no
  redistribution by this project) still holds.
- A command recovered this way arrives a second or two late.
- Quality depends on the model. Only the default has been measured on the full set, so the other
  presets have no default model. `tools/evaluate_language_model.py` measures any of them.
- The phrase index lost its 2,000-phrase cap. The cap was alphabetical and hid every command
  after about "Radar" from both the snapper and this step.

## Alternatives considered

- **One SDK per provider:** more dependencies in the frozen build for one small request.
- **LiteLLM or a similar library:** covers more protocols, but adds a large dependency tree. A
  user who needs it can run it as a gateway and set `custom`.
- **Embeddings only:** cannot separate "on" from "off", or left from right.
- **Asking the model for every utterance:** adds a second to commands that already work.
