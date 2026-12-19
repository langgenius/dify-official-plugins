# TypeSafe AI Jev

Ask [Jev](https://docs.typesafe.ai) typed questions about any content from a Dify workflow or agent. One request can carry many questions, and each one comes back with its own answer and probability, so that a workflow can apply its own thresholds.

To use Jev as the model of a Question Classifier node, install the **TypeSafe AI** model plugin instead.

## Set up

Enter your API key. To go through a gateway, also set **API base URL**, up to the version, for example `https://api.tokener.ai/typesafe/v1`. Saving asks Jev one short question to check both.

## Ask Jev

| Input | Meaning |
| --- | --- |
| Content | What the questions are about: text, or a JSON object or array |
| Questions | A JSON object from your name for a question to the question |
| Model | `jev-latest`, or a version to keep scores comparable |

```json
{
  "urgent": { "type": "noul", "instructions": "Does this need an answer today?" },
  "topic": {
    "type": "choice",
    "instructions": "What is this about?",
    "criteria": { "billing": "Charges and refunds", "bug": "Something is broken" }
  }
}
```

The questions go to Jev as they are, and so do its answers to you:

```json
{
  "answers": {
    "urgent": { "type": "noul", "noul": 0.91 },
    "topic": { "type": "choice", "choice": "billing", "confidence": 0.88 }
  },
  "usage": { "input_tokens": 120, "output_tokens": 2 },
  "model": "jev-latest"
}
```

`answers`, `usage` and `model` are output variables; the same object is in `json`.

## When it fails

A failed request, or a reply that leaves a question unanswered, fails the node. The tool sends each request once: turn on **Retry on failure** on the node to have it sent again, and use its error handling for what should happen then.
