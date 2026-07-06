# Third-party notices

VAIVOX interoperates with — but does not contain, bundle, or redistribute code or data
from — the following third-party software.

## VAICOM (VAICOM PRO / VAICOM-Community)

VAICOM PRO was created by **Hollywood_315** and open-sourced on 2022-10-31; it is
maintained by the community as **VAICOM-Community**, licensed under the **MIT License**
(Copyright (c) 2023 Penecruz):
<https://github.com/Penecruz/VAICOM-Community>

VAIVOX ships **no VAICOM code or data**. At runtime, on the user's machine only, VAIVOX:

- generates its vocabulary (keyterms + phrase index) locally from the user's own VAICOM
  installation and never redistributes the derived data (see
  [`docs/adr/`](docs/adr/) — ADR-0005);
- reads VAICOM's log file to surface mission F10 commands;
- speaks VAICOM's documented UDP protocol shapes for mission-menu actions with its own,
  independently written implementation.

[`docs/VAICOM_F10_EXECUTION_CONTRACT.md`](docs/VAICOM_F10_EXECUTION_CONTRACT.md) quotes a
few short VAICOM source excerpts for interoperability documentation; those excerpts are
© the VAICOM authors, reproduced under the MIT License with source citations.

## WhisperAttack

VAIVOX is a divergence of **WhisperAttackAPI** by Jesus Altuve, licensed under the MIT
License (see [`LICENSE`](LICENSE)).
