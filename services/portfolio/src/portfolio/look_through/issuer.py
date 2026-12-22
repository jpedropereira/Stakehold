"""The issuer a constituent line belongs to, for single-name overlap (risk spec §8).

Funds list share classes as separate lines (IWDA: "ALPHABET CLASS A" and "ALPHABET CLASS C"),
and no source gives an issuer id. The key is the name, normalised, plus the line's location. The
location keeps apart different companies that share a name: IWDA holds an "EQT" in the US and
another in Sweden.

Normalising: upper case, "&" read as "AND", "/THE" dropped, apostrophes, full stops and commas
removed, hyphens read as spaces; then trailing share-class words and legal forms are stripped,
repeatedly. The legal forms are what let one issuer match across providers, which spell names
differently: iShares writes "APPLE" and "ELI LILLY", Vanguard "Apple Inc" and "Eli Lilly & Co".
Against IWDA's 2026-08-30 snapshot and VWCE's 2026-11-30 one, this matches the Vanguard issuer
for 92.1% of IWDA's equity weight (31.6% before legal forms were stripped).

**A heuristic, with known failures.**
- A name that differs by more than its suffix doesn't match: iShares abbreviates and truncates
  ("TEXAS INSTRUMENT", "ROCHE PS PAR") and sometimes uses a newer name ("GE AEROSPACE" where
  Vanguard still has "General Electric Co").
- "REIT" is never stripped, though iShares appends it ("PROLOGIS REIT" vs "Prologis Inc"):
  stripping it merged "Sekisui House Ltd" with "Sekisui House Reit Inc", two issuers.
- Two different companies with the same normalised name in the same country would merge.
The exact fix is an issuer id from the data source, which the knowledge graph (KG-9) brings.
"""

import re

# Repeated, from the end: "SUBORDINATE VOTING CLASS A" strips both, "LOWES COMPANIES INC" both.
_SUFFIX = re.compile(
    r"\s+(?:CLASS\s+[A-Z]|SUBORDINATE\s+VOTING|NON[\s-]?VOTING|PARTICIPATION\s+CERTIFICATE"
    r"|PREF(?:ERRED)?|REG(?:ISTERED)?"
    # Legal forms. "N" is iShares' marker for German registered shares ("SIEMENS N AG"), and
    # "AND" is what is left of "& CO" once "CO" has gone.
    r"|INC|INCORPORATED|CORP|CORPORATION|CO|COS|COMPANY|COMPANIES|PLC|LTD|LIMITED|LLC|LP"
    r"|SA|AG|NV|SE|ASA|AB|OYJ|SPA|A/S|AS|N|AND|THE)$"
)
_DROPPED = re.compile(r"['.,]")


def issuer_key(name: str | None, location: str | None) -> tuple[str, str | None] | None:
    """(normalised name, location), or None for a line with no name."""
    if name is None:
        return None
    normalised = name.upper().replace("&", " AND ").replace("/THE", " ")
    normalised = " ".join(_DROPPED.sub("", normalised).replace("-", " ").split())
    if not normalised:
        return None
    while True:
        stripped = _SUFFIX.sub("", normalised)
        if stripped == normalised or not stripped:
            break
        normalised = stripped
    return normalised, location
