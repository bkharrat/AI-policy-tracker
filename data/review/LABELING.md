# How to label a bill

Label each bill against scope.md. Your inputs are its title, its official description, and up to three passages from its text (the `snippet` field). The snippet ends with a count of AI-related mentions in the full text.

- **1**: AI is the main subject. Examples: an AI chatbot law, an election deepfake law, an AI-generated child sexual abuse material law, an algorithmic rent-setting ban, a facial recognition limit, an AI task force.
- **2**: A broader bill with a substantive AI provision. The operative text regulates, funds, studies, restricts or requires disclosure of AI systems or AI-generated content. One clear operative sentence is enough, for example "an insurer may not deny a claim based solely on an artificial intelligence tool".
- **0**: Not an AI policy. That covers:
  - passing mentions, such as AI in a list of technologies, findings, whereas clauses, or a definition that is never used to regulate anything;
  - topics that scope.md excludes, such as autonomous vehicles, drones, data centers, license plate readers, artificial insemination, code-revision bills and ceremonial resolutions;
  - bills where "AI" means something else.

Be strict about precision and fair about recall. A bill that creates a crime for sexual images "created or altered using artificial intelligence or other computer software" is a 1 or 2, depending on whether that is the bill's main subject. A budget bill that appropriates money for AI is a 2 only if the AI item is specific; a 0 if AI is one word in a long list.

When the snippet doesn't settle the call, open the bill's `url`. If the page won't load, use the state legislature's own page found by search. If you still can't tell, label `"unsure"` rather than guess.

Output: a JSON object mapping each bill id to {"label": 0|1|2|"unsure", "why": "one short sentence"}.
