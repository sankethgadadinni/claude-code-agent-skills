# Claude Code Streamlit File Analyzer

This repo contains a Streamlit app that uploads files, stores them locally in a session directory, and asks the **Claude Agent SDK for Python** to analyze them using a project skill.

## What it does

- Uploads one or more local files through Streamlit
- Saves them under `data/uploads/<session-id>/...`
- Exposes a project skill in `.claude/skills/uploaded-file-analysis/SKILL.md`
- Runs the Claude Code agent against **Amazon Bedrock** with project settings enabled
- Shows the final answer, prompt, and agent transcript in the UI
- Enforces an upload size limit and surfaces clearer runtime errors for production hosting

## Requirements

- Python 3.11+
- AWS credentials with access to Amazon Bedrock
- Claude model access enabled in your AWS account for the model you want to use
- Claude Agent SDK dependencies from `requirements.txt`

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Run

```bash
streamlit run app.py
```

Then open the local Streamlit URL, set your AWS Region, optionally pin a Bedrock model ID, upload one or more files, and click **Analyze files**.

## Docker

Build the image:

```bash
docker build -t claude-file-analyzer .
```

Run the container:

```bash
docker run --rm -p 8501:8501 \
  -e AWS_REGION=us-east-1 \
  -e AWS_ACCESS_KEY_ID=your-access-key-id \
  -e AWS_SECRET_ACCESS_KEY=your-secret-access-key \
  -v "$(pwd)/data:/app/data" \
  claude-file-analyzer
```

If you use AWS profiles or SSO-backed credentials, mount the relevant AWS config directory and set `AWS_PROFILE` instead of passing long-lived keys directly.

## Production notes

- The Docker image runs as a non-root user and exposes Streamlit on port `8501`.
- Container health is checked through `/_stcore/health`.
- Uploaded files are written under `data/uploads/<session-id>`; mount `/app/data` if you need persistence across container restarts.
- The default upload limit is `25 MB`. Override it with `MAX_UPLOAD_SIZE_MB`.
- The app resets the Bedrock-related environment variables it manages between runs so one user session does not leak runtime settings into another.

## AWS auth options in the UI

- `Use current environment`: use your existing AWS auth chain such as `aws sso login`, shell env vars, or an attached IAM role
- `AWS profile`: set `AWS_PROFILE` for this app session
- `Access key + secret`: provide temporary or long-lived credentials directly in the UI

## Notes

- The app enables Bedrock mode by setting `CLAUDE_CODE_USE_BEDROCK=1` before invoking the Agent SDK.
- The app sets `AWS_REGION` and `AWS_DEFAULT_REGION`, and can optionally set `ANTHROPIC_MODEL` to pin a specific Bedrock Claude model ID.
- The app uses `setting_sources=["project"]` so the agent can discover the project skill.
- The SDK is configured with `allowed_tools=["Skill", "Read", "Glob", "Grep", "Bash"]`.
- `acceptEdits` is the default permission mode in the UI because it is safer than unrestricted execution.
- The app does not pre-parse uploads locally. The agent is pointed at the saved session directory and inspects the uploaded files directly.
