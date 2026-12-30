# Release Procedure

Run the automated gates from the repository root:

The VoiceAttack 2 plugin targets `net8.0`, so the `dotnet build
plugin/VaivoxVAPlugin/...` step requires the .NET 8 SDK on `PATH`.

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run lint-imports --config pyproject.toml --no-cache
uv run pytest --cov=vaivox
dotnet build plugin/VaivoxVAPlugin/VaivoxVAPlugin.csproj -c Release
dotnet build plugin/VaivoxPluginInstaller/VaivoxPluginInstaller.csproj -c Release
dotnet test plugin/VaivoxVAPlugin.Tests/VaivoxVAPlugin.Tests.csproj -c Release
```

Build the release artifact:

```powershell
.\build_exe.ps1 -Profile api -Clean
```

The build script creates:

```text
dist\release\VAIVOX v<version>\
dist\release\VAIVOX v<version>.zip
```

Verify the ZIP contains:

```text
VAIVOX.exe
Install VAIVOX VoiceAttack Plugin.exe
_internal\
settings.cfg
fuzzy_word.jsonl
word_mapping.jsonl
vaivox_icon.png
add_icon.png
Set STT API Key.cmd
README_FIRST.txt
LICENSE
THIRD_PARTY_NOTICES.md
VoiceAttack\VAIVOX - VA Profile.vap
VoiceAttack\Apps\VAIVOX\VaivoxVAPlugin.dll
VoiceAttack\Apps\VAIVOX\VaivoxVAPlugin.deps.json
```

Before publishing, run dependency audits:

```powershell
uv export --locked --no-emit-project --extra app --extra mcp --group dev --group build --format requirements-txt --output-file requirements-audit.txt
uvx pip-audit --disable-pip -r requirements-audit.txt --ignore-vuln CVE-2026-137940 --ignore-vuln PYSEC-2026-3447 --ignore-vuln GHSA-xmj3-9gf7-h52w
dotnet list plugin/VaivoxVAPlugin/VaivoxVAPlugin.csproj package --vulnerable --include-transitive
dotnet list plugin/VaivoxPluginInstaller/VaivoxPluginInstaller.csproj package --vulnerable --include-transitive
```

The ignored advisories are justified in `.github/workflows/ci.yml`; keep both lists in sync and
drop an exception as soon as a fixed version can be locked.

Manual release checks that require the real user stack:

- Import `VoiceAttack\VAIVOX - VA Profile.vap`.
- Run `Install VAIVOX VoiceAttack Plugin.exe` and confirm it installs
  `%APPDATA%\VoiceAttack2\Apps\VAIVOX\VaivoxVAPlugin.dll` and removes any stale
  duplicate `Apps\VAIVOX\VaivoxVAPlugin.dll` under the real VoiceAttack install folder.
- Confirm `Start VAIVOX Recording` and `Stop VAIVOX Recording` point to the VAIVOX
  plugin.
- Run a known VAICOM command in DCS and confirm in-game action, `matched=true`,
  telemetry, and usage stamping.
- Run an unknown command and confirm `matched=false`, near-miss telemetry, and no usage
  stamp.
- Verify VAICOM vocabulary generation against a real VAICOM install:
  - VAICOM Config points at the active Saved Games profile (`DCS.openbeta` for OpenBeta).
  - VAICOM Editor -> FINISH has exported `Export\keywords.txt` or `Export\keywords.html`.
  - The FINISH clipboard payload has been pasted into VoiceAttack's `AI Communications`
    command (`Keyword Collections` -> `When I Say`; in VSPX mode, keyword lists in square
    brackets) and the profile has been saved.
  - VAIVOX refresh imports module-specific phrases such as `Ground Air Connect Left`.
  - Speaking one imported phrase does not produce `Command '<phrase>' not found`.
- In the F-4E, the VAIVOX window shows `Aircraft: F-4E-45MC`, and "Place the wheel chocks" works.

VAICOM-derived data is generated locally and must not be redistributed in the release ZIP.

## Publish

1. In `CHANGELOG.md`, replace "not released yet" with the date, and update the known limits.
2. Merge into `main`, then create the release. `--latest` is required: GitHub would otherwise keep
   the older WhisperAttackAPI `v1.2.2-api.2` as the latest one.

```powershell
gh release create v<version> "dist\release\VAIVOX v<version>.zip" -R Aigle-2/WhisperAttackAPI --target main --latest --title "VAIVOX <version>" --notes-file <notes>
```
