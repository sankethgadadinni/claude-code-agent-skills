---
name: uploaded-file-analysis
description: Analyze uploaded files from the current session directory and produce a structured report.
---

# Uploaded File Analysis

Use this skill whenever the user asks to inspect or analyze uploaded files that live in the current project workspace.

## Goals

1. Identify which uploaded files are present in the provided session directory.
2. Inspect the uploaded files directly from disk.
3. If there are multiple files, explain how they relate to each other when relevant.
4. Produce a concise but useful report.

## Workflow

1. Read the uploaded session directory path from the prompt and confirm what files exist there.
2. Inspect the files directly. Choose the right inspection method based on what is actually present.
3. If a file is code, review for correctness, bugs, readability, and security issues.
4. If a file is data or a document, summarize the main points, anomalies, risks, and decisions.
5. Call out uncertainty clearly when files are missing, truncated, binary, or unreadable.

## Output format

Return Markdown with exactly these sections:

- `TL;DR`
- `Detailed Findings`
- `Risks or Issues`
- `Suggested Next Steps`

Keep the answer grounded in the file contents. Do not invent details.
