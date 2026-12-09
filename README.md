# AI Policy Tracker

An open-source tracker of where US AI regulation stands, in Congress and all 50 states. It runs itself: a nightly job pulls official records, decides which policies are about AI using fixed, published rules, and rebuilds the site. Nothing is written by hand and nothing costs money to run.

Status: building the data pipeline. No site yet.

## How a policy gets included

The rules live in [`scope.md`](scope.md) and the vocabulary in [`terms.yaml`](terms.yaml). A bill counts when its operative text regulates, funds, studies or restricts AI. Each included bill is Tier 1 (AI is the main subject) or Tier 2 (a broader bill with a substantive AI section), and stores the reason it was included.

## Layout

| Path | What it is |
| --- | --- |
| `scope.md` | What counts as an AI policy |
| `terms.yaml` | Terms, exclusions and definitions used for matching |
| `schema/` | The bill record every page reads from |
| `tracker/classify.py` | Tier decision for each bill |
| `tracker/stage.py` | Stage from official action histories |
| `tracker/federal_register.py` | Federal executive orders, rules and notices |
| `data/` | Output, updated nightly |
| `tests/` | Checks every rule against known cases |

## Sources

Open States, GovInfo, Congress.gov, the Federal Register, LegiScan (CC BY 4.0) and lda.gov.
