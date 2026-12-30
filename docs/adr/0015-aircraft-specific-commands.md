# ADR-0015: Aircraft-specific commands

**Status:** Accepted
**Date:** 2026-12-30
**Deciders:** Project owner (Aigle_2)

## Context

About half of the generated commands belong to one aircraft (AH-64D, F-14, F-4E). Only the
bracketed patterns and the language-model shortlist took that into account, so commands of
other aircraft competed with the right one everywhere else.

The F-4E also ships its own ground crew. `Place the Wheelchocks` is VAICOM's general command and
`Ground Chocks Place` is the F-4E's, for the same request. Both looked valid in every aircraft,
VoiceAttack knows both, and VAIVOX reported a match either way.

The aircraft itself was not reliable: the last menu snapshot recorded during a live mission had
no aircraft name. The DCS hook read it from `LoGetSelfData`, while VAICOM uses
`DCS.getPlayerUnitType`.

## Decision

1. **Read the aircraft as VAICOM does**, and keep `LoGetSelfData` as a fallback. VAIVOX shows
   the detected aircraft in its window.
2. **Leave out commands of other aircraft** in every matching step.
3. **Replace general commands with the aircraft's own.** A short hand-written table maps the
   general chocks, power and air commands to the F-4E's. It applies only if the installed VAICOM
   has the F-4E command. When the request has several answers (air on the left or right side),
   nothing is sent and VAIVOX says what to say.
4. **A command of another aircraft said word for word is still sent**, with a warning. The pilot
   may have a VoiceAttack command of their own with that name. It is never turned into the
   closest remaining command: "Ground Air Disconnect" would become "Connect Ground Air".
5. **An unknown aircraft changes nothing.** A live mission F10 item keeps its priority.
6. **"Gunner ..." and "Steve ..." commands belong to the AH-64D**, like their "George ..." twins.
   VAICOM's export does not say so.

## Consequences

- Replaying the 276 different utterances recorded so far as if flown in the F-4E changes the
  command sent for 13 of them, all to an F-4E command.
- The table rests on the owner's report that the general commands do nothing in the F-4E. This
  was not checked in DCS.
- Other aircraft with their own ground crew need their own lines in the table.
- A wrong aircraft name would hide valid commands, which is why VAIVOX displays it.
