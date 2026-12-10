# How to label a bill

Label each bill against scope.md. Your inputs are its title, its official description, and up to three passages from its text (the `snippet` field). The snippet ends with a count of AI-related mentions in the full text.

- **1**: AI is the main subject. Examples: an AI chatbot law, an election deepfake law, an AI-generated child sexual abuse material law, an algorithmic rent-setting ban, a facial recognition limit, an AI task force.
- **2**: A broader bill with a substantive AI provision. The operative text regulates, funds, studies, restricts or requires disclosure of AI systems or AI-generated content. One clear operative sentence is enough, for example "an insurer may not deny a claim based solely on an artificial intelligence tool".
- **0**: Not an AI policy. That covers:
  - passing mentions, such as AI in a list of technologies, findings, whereas clauses, or a definition that is never used to regulate anything;
  - topics that scope.md excludes, such as autonomous vehicles, drones, data centers, license plate readers, artificial insemination, code-revision bills and ceremonial resolutions;
  - bills where "AI" means something else.

Be strict about precision and fair about recall. A bill that creates a crime for sexual images "created or altered using artificial intelligence or other computer software" is a 1 or 2, depending on whether that is the bill's main subject. A budget bill that appropriates money for AI is a 2 only if the AI item is specific; a 0 if AI is one word in a long list.

Calls settled in review (December 2026), to keep labels consistent:

- Judge the bill's latest text. AI language that was in an earlier version and dropped doesn't count; AI language added by a later amendment does.
- AI language a bill only reprints from existing law, unchanged, is a 0. Only new or amended text counts.
- A study, task force, report or plan counts when the bill gives it a specific AI duty (study AI's use in hiring, adopt an AI plan, use AI tools to review regulations): a 2, or a 1 if AI is the whole subject. AI as one topic among several in a list of things to study, report on or teach is a 0.
- Simple (one-chamber) resolutions are 0, as are ceremonial resolutions and memorials urging Congress. A concurrent or joint resolution creating an AI study is in scope.
- An operative facial recognition ban or limit inside a camera, drone or license plate reader bill is a 2.
- Algorithmic rent-setting, surveillance pricing and automated claim denial count even when the text never says "artificial intelligence".

When the snippet doesn't settle the call, open the bill's `url`. If the page won't load, use the state legislature's own page found by search. If you still can't tell, label `"unsure"` rather than guess.

Output: a JSON object mapping each bill id to {"label": 0|1|2|"unsure", "why": "one short sentence"}.
