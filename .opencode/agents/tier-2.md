---
description: "AA: $0.26/task · Intelligence Index 43"
mode: subagent
model: openai/gpt-6.1-terra#high
permissions:
  - action: subagent
    resource: "*"
    effect: deny
  - action: question
    resource: "*"
    effect: deny
---
