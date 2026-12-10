# AI Policy Tracker

An open-source tracker of where US AI regulation stands, in Congress and all 50 states. It runs itself: a nightly job pulls official records, decides which policies are about AI using fixed, published rules, and rebuilds the site. Nothing is written by hand and nothing costs money to run.

Live at **https://bkharrat.github.io/AI-policy-tracker/**. The Method page there explains how bills are found and sorted, and reports how accurate the tracker measured on its last checks.

## Hosting

The site is static. Two copies are built from `main`:

- Cloudflare (Workers static assets, free plan): `wrangler.jsonc` points at `site/dist`. Cloudflare's Git integration (Workers Builds) runs `cd site && npm ci && npm run build`, then `npx wrangler deploy`, on every push to `main`, including the nightly data commits. Set `SITE_URL` in the build variables to the public address so pages carry a canonical link. `site/public/_headers` sets caching and security headers. The free plan allows 20,000 files; the build prints the count and fails above the limit.
- GitHub Pages: `.github/workflows/deploy.yml`, served under `/AI-policy-tracker/`, kept running until the Cloudflare address is the public one.

## API budgets

Every API the jobs call has a budget, kept in `tracker/quota.py` with a ledger per API in `data/state/usage/` that is committed after every run (failed runs included), so reruns and the separate workflows all draw on the same count. Before each request a client asks its ledger; when the answer is no, it stops and the next run continues from where it stopped. `python -m tracker.quota` prints the table below, and each nightly run writes it to the job summary.

| API | Provider's limit | How runs share it |
|---|---|---|
| LegiScan | 10,000 queries a month for this key | A run may spend what the rest of the month won't need: the month's remainder, less 1,000 held in reserve and 150 for each night still to come (at most 4,000 in one run). A normal night uses about 70. When LegiScan reports the limit reached, no run calls it again until the 1st. Bill text read through LegiScan draws on the same budget. |
| Open States | 250 a day, 10 a minute | Shared by every run that day (235, keeping 15 in reserve); 120 per nightly run. |
| Congress.gov | 5,000 an hour | 4,000 across the runs of the last hour, at most 3,000 in one run. |
| GovInfo | 36,000 an hour | At most 2,000 in one run. |
| LDA (lda.gov) | 120 a minute | Paced at 80 a minute by the client; the ledger records use. |
| Federal Register | no published limit | At most 1,000 in one run. |

The raw LegiScan cache is saved whenever it grows, so a catch-up that has to spread over several nights (after the cache is lost, say) keeps its progress instead of starting over.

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
| `tracker/legiscan.py`, `tracker/congress.py` | State bills (all 50 states) and bills in Congress |
| `tracker/lobbying*.py`, `tracker/orgs.py` | Who lobbies on AI bills: lda.gov plus state witness and lobbying records |
| `tracker/build.py` | Builds every bill record the site reads |
| `tracker/review.py` | Review batches, held-out accuracy sample and scoring |
| `data/overrides.json` | Documented decisions from bill-by-bill review |
| `checks/` | Independent lists of known AI laws, used to measure recall |
| `site/` | The website (Astro, deployed to GitHub Pages) |
| `data/` | Output, updated nightly |
| `tests/` | Checks every rule against known cases |

## Sources

Open States, GovInfo, Congress.gov, the Federal Register, LegiScan (CC BY 4.0) and lda.gov.
