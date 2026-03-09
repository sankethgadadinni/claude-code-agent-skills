# Claude Code Streamlit File Analyzer

This repo contains a Streamlit app that stores uploaded files in Azure Blob Storage, persists session metadata and conversation history in Postgres, and uses the Claude Agent SDK to analyze files within a resumable session.

## What it does

- Creates durable app sessions backed by Postgres
- Stores Claude session IDs so later prompts resume the same Claude conversation
- Uploads files to Azure Blob Storage under a session-specific blob prefix
- Generates SAS URLs for uploaded files and stores them with file metadata
- Stores user queries and final Claude responses in session history
- Shows the final answer, prompt, transcript, file metadata, and conversation history in the UI

## Requirements

- Python 3.11+
- PostgreSQL reachable through `DATABASE_URL`
- Azure Blob Storage credentials through `AZURE_BLOB_CONNECTION_STRING`
- Azure Blob container name through `AZURE_BLOB_CONTAINER`
- AWS credentials with access to Amazon Bedrock
- Claude model access enabled in your AWS account for the model you want to use

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export DATABASE_URL=postgresql://user:password@host:5432/claude_file_analyzer
export AZURE_BLOB_CONNECTION_STRING='DefaultEndpointsProtocol=https;AccountName=...;AccountKey=...;EndpointSuffix=core.windows.net'
export AZURE_BLOB_CONTAINER=claude-file-analyzer
```

Optional Blob env vars:

- `AZURE_BLOB_SESSION_PREFIX` defaults to `sessions`
- `AZURE_BLOB_SAS_TTL_HOURS` defaults to `168`

## Run

```bash
streamlit run app.py
```

Then open the local Streamlit URL, create or select an app session, upload files into that session, and send a message to Claude.

## Docker

Build the image:

```bash
docker build -t claude-file-analyzer .
```

Run the container:

```bash
docker run --rm -p 8501:8501 \
  -e DATABASE_URL=postgresql://user:password@host:5432/claude_file_analyzer \
  -e AZURE_BLOB_CONNECTION_STRING='DefaultEndpointsProtocol=https;AccountName=...;AccountKey=...;EndpointSuffix=core.windows.net' \
  -e AZURE_BLOB_CONTAINER=claude-file-analyzer \
  -e AWS_REGION=us-east-1 \
  -e AWS_ACCESS_KEY_ID=your-access-key-id \
  -e AWS_SECRET_ACCESS_KEY=your-secret-access-key \
  claude-file-analyzer
```

## Storage model

- App session metadata and conversation turns are stored in Postgres.
- Uploaded file binaries are stored in Azure Blob Storage.
- File metadata stores `blob_name`, `blob_url`, `sas_url`, `sas_expires_at`, MIME type, and size.
- SAS URLs are refreshed when needed and persisted back to Postgres for later use in the same app session.

## Notes

- The app enables Bedrock mode by setting `CLAUDE_CODE_USE_BEDROCK=1` before invoking the Agent SDK.
- The app sets `AWS_REGION` and `AWS_DEFAULT_REGION`, and can optionally set `ANTHROPIC_MODEL` to pin a specific Bedrock Claude model ID.
- The agent prompt includes SAS URLs for uploaded files so the Claude agent can access them during the session.
- The app does not keep uploaded files on the local filesystem as its primary storage path.
