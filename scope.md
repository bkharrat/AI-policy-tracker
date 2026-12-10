# Scope: what counts as an AI policy

Every filter in this repo is built to match this file. Change the rules here first, then the code.

## The rule

A policy counts if its operative text regulates, funds, studies or restricts AI systems, their development or use, or the content they produce. Findings, whereas clauses and passing mentions do not count.

## Tiers

| Tier | Meaning | Shown |
| --- | --- | --- |
| 1 | AI is the main subject (e.g. a frontier model safety act, a chatbot age-verification bill, an election deepfake law) | Yes |
| 2 | A broader bill with a substantive AI section (e.g. a defense authorization with AI provisions, a privacy law with an automated decision-making section) | Yes, labeled "contains AI provisions" |
| 0 | Not an AI policy | No |

## Included

- Deepfakes, synthetic media and digital replicas
- Automated decision tools and algorithmic discrimination
- Algorithmic pricing (e.g. rent-setting software, surveillance pricing)
- Facial recognition
- Frontier and foundation model safety
- Chatbots, AI companions and minors
- Disclosure, labeling and provenance of AI content
- Government use of AI
- AI in health care, insurance and employment
- AI task forces, studies and offices
- Export controls and security requirements for advanced AI chips and model weights
- Legal personhood for AI
- Federal executive orders, rules and notices with AI in the title or official abstract

## Excluded

- Autonomous vehicles and drones
- Data center siting and energy, unless the bill regulates AI itself. A presidential order that sets national policy for AI infrastructure is listed with the executive actions.
- General privacy or cybersecurity bills with no AI section
- Automation that is not AI: traffic and speed cameras, license plate readers, voting machines, ATMs, defibrillators
- "AI" meaning artificial insemination
- Ceremonial and simple resolutions
- Code revision and technical-correction bills, which restate existing law without new policy
- Governors' executive orders (no free source yet; revisit after v1)

## Status rules

- Enacted only on a signature, became-law or veto-override action in the official record. The second source is compared nightly; an enactment it does not show is logged to data/state/enactment_disagreements.json for review and does not hold the status back (an audit found every such hold was the second source missing a signature).
- Vetoed only on a recorded veto action.
- Dead only after the session's official end date, with no enacting action, and never in carryover sessions.
- Stages never move backward without a recorded action.
- Effective dates only when the official record states them.
