# State lobbying modules: the shared contract

Each state with usable bill-level lobbying data gets one module, `tracker/lobbying_<st>.py`. The module writes `data/state_lobbying/<st>.json`. The site and `tracker/orgs.py` read every file in that folder the same way. `tracker/lobbying_co.py` is the reference implementation.

## Output shape

```json
{
  "state": "NY",
  "source": "New York State Commission on Ethics and Lobbying in Government, bi-monthly lobbying reports",
  "source_url": "https://data.ny.gov/...",
  "retrieved_at": "2026-12-09T20:00:00Z",
  "kinds": ["bills", "spending"],
  "note": "One sentence a reader needs to interpret the data, e.g. 'Positions come from committee analyses.'",
  "by_bill": {
    "ny-2025-s-06953": [
      {"organization": "TechNet", "position": "lobbied", "date": "2025-05-31", "lobbyist": "Firm or person or null",
       "source_url": "https://... (the most specific public page for this row)"}
    ]
  },
  "spending": {
    "TechNet": {"amount": 123456.0, "period": "2025-2026", "basis": "compensation plus reimbursed expenses reported to the state, all issues"}
  }
}
```

- `kinds` lists what the file holds: `"positions"` (support or oppose by bill), `"bills"` (lobbied on a bill, with no stance) and/or `"spending"`.
- `position` must be one of `support`, `oppose`, `amend`, `neutral`, `monitor` or `lobbied`. Use `lobbied` when the source names the bill without a stance.
- `by_bill` keys must be record ids that exist as files in `data/bills/`. Rows for bills the tracker doesn't publish are dropped.
- Keep one row per organization per bill: the latest position, with its date.
- `spending` is optional. Include it only for organizations that appear in `by_bill`, and state the basis in the source's own terms. Never prorate money to individual bills.
- Organization names are kept as the source spells them. `tracker/orgs.py` merges variants across sources.

## Matching bill numbers to record ids

Record ids look like `<state>-<session start year>[s<n> for special sessions]-<type>-<number>`, all lowercase. Examples: `ca-2025-sb-53`, `ny-2025-s-06953` (New York keeps LegiScan's five-digit zero padding), `il-2025-hb-1806`, `md-2026-hb-1331`, `co-2025s1-sb-004`.

Don't rebuild the id from the source's bill number. Index the existing records instead: read every `data/bills/<st>-*.json`, take `identifier` (e.g. "SB53", "S06953", "HB1806") and `session` (e.g. "2025-2026 Regular Session", "104th General Assembly") plus `dates.introduced`, and normalize both sides to (type letters, integer number). Pick the record whose session covers the source row's year. When two sessions match, as with a regular session and a special session in one year, use the source's own session marker. If the match is still ambiguous, drop the row; never guess.

## Rules every module follows

- Plain Python with `requests` and the standard library (plus `beautifulsoup4` or `pypdf` if needed), with `main()` and `argparse`. It must take `--bills` (default `data/bills`) and `--out` arguments, so tests can point it at a temp folder.
- Verify the real URLs, columns and formats by fetching them. Never guess a field name.
- On any download or format failure, exit non-zero with a clear message and leave the previous output untouched. Write to a temp file and swap it in.
- Respect robots.txt and published terms. If a source forbids automated access, don't use it; say so in your report.
- Be polite: at most one request per second unless the source documents a higher rate.
- Tests go in `tests/test_lobbying_<st>.py`, with a small fixture in `tests/fixtures/` that uses the real format and fictional names. Run `python -m pytest -q tests/test_lobbying_<st>.py`.
- Create only your module, its test and its fixture. Don't edit any other file.
