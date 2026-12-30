# Security Model

VAIVOX is a local desktop companion for VoiceAttack, VAICOM, and DCS. It is not designed
as a network service.

## Local Sockets

- The inbound control socket binds to `127.0.0.1:65432` by default.
- The VoiceAttack plugin listener is expected on `127.0.0.1:65433`.
- Non-local control binds are refused at runtime.
- A non-local `voiceattack_host` logs a warning because commands would leave the local
  machine.

These defaults allow VAIVOX to be installed side by side with upstream WhisperAttack
without clobbering files or VoiceAttack plugin identity, but they do not support running
both STT servers at the same time while the localhost ports are shared.

## Introspection API

The HTTP introspection API is off by default. When enabled, it is restricted to localhost
binds and can require a bearer token with `api_token`.

Mutating actions are separately gated by `api_actions_enabled=false` by default. POST
bodies are capped by `api_max_post_bytes`; oversized requests return `413 Payload Too
Large`.

## Secrets

Provider keys should live in user environment variables, not in `settings.cfg`. VAIVOX
redacts config keys containing `api_key`, `token`, `secret`, or `password` before writing
configuration to the UI, logs, or introspection responses.

## AI Fallback

The AI fallback (ADR-0013) is off by default. When it is on and VoiceAttack does not know a
command, VAIVOX sends the provider you chose the transcribed sentence and a shortlist of your
command names (30 by default). It sends no audio, file, or account detail. What the provider
keeps is governed by its own terms.

If you also turn on other languages (ADR-0014), VAIVOX sends your command names to that provider
once per language, to translate them.

- Keys are read from environment variables only and are never logged.
- Addresses must use `https`, except on this computer. Redirects are refused, so a key cannot
  be forwarded to another host.
- A preset's key is not sent to a changed address unless `llm_api_key_env` names it explicitly.
- The model can only pick from the shortlist. VAIVOX then checks numbers and negations, and
  never offers `Eject` commands.

## Telemetry

Telemetry is local-only and enabled by default. It writes reconciliation records,
including transcribed utterance text, to `%LOCALAPPDATA%\VAIVOX\telemetry.jsonl`.

Set `telemetry_enabled=false` in `settings.cfg` to disable telemetry.
