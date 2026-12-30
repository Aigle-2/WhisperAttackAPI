# VAICOM integration

VAICOM is the VoiceAttack plugin that talks to the AI units in Digital Combat Simulator
(DCS) without going through the comms menus. This guide connects it to VAIVOX: your radio
push-to-talk (TX) buttons start and stop the VAIVOX recording, and VoiceAttack hands the
transcribed command to VAICOM.

The VAICOM manual is available on the VAICOM Community Discord server.

> Some screenshots below predate VAIVOX and show the old `WASC` plugin with
> `Start Whisper Recording` / `Stop Whisper Recording`. **Do not copy those values**: follow
> the text, which gives the ones VAIVOX expects.

## Before you start

- VAICOM works in DCS and its **VAICOM for DCS World** profile is imported in VoiceAttack 2.
- The VAIVOX plugin is installed and plugin support is enabled in VoiceAttack
  (see [Configuring VoiceAttack](../README.md#configuring-voiceattack)).
- Your speech-to-text API key is set (see [API key setup](../README.md#api-key-setup)).

## 1. Set VAICOM to VSPX mode

In the VAICOM preferences, set the speech processing engine to **VSPX**.

VoiceAttack does not support wildcards (`*`) in "When I say" when a plugin submits the
command, so full sentences do not match in the other mode. In VSPX mode VAICOM exports
keywords in a syntax that supports full sentences, optional words, and participant names.

## 2. Disable speech recognition in VoiceAttack

Disable VoiceAttack's own speech recognition (see
[the README](../README.md#1-disable-all-speech-recognition-within-voiceattack)), then
restart VoiceAttack. Its log should say that speech recognition is disabled. If you leave it
on, each command can fire twice: once from Windows, once from VAIVOX.

## 3. Connect the TX buttons to VAIVOX

Edit the **VAICOM for DCS World** profile. In the **Push-To-Talk** category, every TX button
you use has two commands, `Transmit TXn press` and `Transmit TXn release`. For each one:

1. Open the command.
2. Choose **Other > Advanced > Execute an External Plugin Function**.
3. Set **Plugin** to **VAIVOX**.
4. Set **Plugin Context** to the exact value below:

   | Command | Plugin Context |
   | --- | --- |
   | `Transmit TXn press` | `Start VAIVOX Recording` |
   | `Transmit TXn release` | `Stop VAIVOX Recording` |

5. Leave "Wait for the plugin function to finish before continuing" unchecked.
6. Click **OK**, then **Up** until the VAIVOX action comes first. Keep the existing VAICOM
   action (`ptt.hotkey.TXn.press` or `ptt.hotkey.TXn.release`) after it.

**Coming from WhisperAttack?** Replace the old `WASC` action instead of adding a second one.
Any context other than the two above is refused with `Unknown VAIVOX plugin context` in the
VoiceAttack log.

The command editor and plugin window (older screenshot, use the values above):

![Adding a plugin action to a TX command](./screenshots/Start%20and%20stop%20on%20all%20tx%20buttons.png)

The Push-To-Talk category once every TX button is done (older screenshot, use the values
above):

![Plugin actions on every TX button](./screenshots/Add%20execute%20plugin%20to%20push%20to%20talk.png)

## 4. Export the VAICOM keywords

1. Open the VAICOM **Editor** tab and click **FINISH**. This exports the keyword database
   and copies the keyword list to the clipboard.
2. In the VoiceAttack profile, open the command described as **AI Communications**, in the
   **Keyword Collections** category.
3. Clear **When I say**, paste the clipboard, then save the command and the profile.
4. In VAIVOX, click **Refresh VAICOM vocabulary**.

Repeat these steps after every VAICOM update or alias change. If you skip step 3, VAIVOX may
recognize a phrase that VoiceAttack does not know.

![VAICOM keyword editor](./screenshots/VAICOM%20keywords%20database.png)

### Numbers in aliases

VAIVOX converts spoken numbers to digits ("two" becomes `2`), so a keyword containing a
number word needs an alias with the digit. For example, the JTAC command "Ten seconds" needs
the alias `10 seconds`. VAICOM 3.0.0 and later already includes the numeric aliases for
wingmen and other items.

## 5. Test in DCS

1. Start VoiceAttack with the VAICOM profile, then VAIVOX, then DCS.
2. Load an instant action mission, and turn on the battery and the radio.
3. Hold the TX button of the right radio, say "ATC request startup" in one go, and release.
   You do not need to pause between the recipient and the command. If VAICOM has no ATC
   selected, say "ATC select" first with its own press and release.

You should see, in order:

1. `Start VAIVOX recording`, then `Stop VAIVOX recording` in the VoiceAttack log.
2. The transcription, then `VoiceAttack matched: ...` in the VAIVOX window.
3. The radio call in DCS.

## Troubleshooting

| What you see | What to check |
| --- | --- |
| Nothing in the VAIVOX window when you press TX | VAIVOX is running, and the TX command calls the **VAIVOX** plugin |
| `Unknown VAIVOX plugin context` | The Plugin Context must match step 3 exactly |
| `VoiceAttack has no command for: ...` | Redo step 4, and check that the VAICOM profile is active |
| Each command fires twice | Speech recognition is still on (step 2), or an old `WASC` action is still there (step 3) |
| `VoiceAttack matched`, but nothing in DCS | The problem is between VAICOM and DCS: check the radio, its power, and the VAICOM log |
