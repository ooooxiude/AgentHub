# Stage 08.2 — GitHub publication checklist

This is a private-repository preparation, not authorization to publish publicly. Resolve the NexusFlow license/copyright notice first (see THIRD_PARTY_NOTICES.md). No business logic changed.

## Windows / PowerShell

Use the clean directory, not the old project or its Git history. Back up local data separately. Do not copy Pi auth.json into the repository.

```powershell
Set-Location 'C:\path\to\AgentHub'
git init -b main
git add .
python scripts/check_publish.py
git status --short
git diff --cached --stat
```

Stop if the scanner returns nonzero; it is heuristic, not a complete secret scanner. Review staged contents manually, including prompts, paths and fixtures. Never force-add ignored files. If a local file was staged, use `git rm --cached -- <file>` (add `-r` for a directory). If credentials were ever committed/shared, rotate them and check the entire history; .gitignore alone cannot undo a leak.

After review, create an empty **Private** repository named AgentHub via https://github.com/new (no README, license or gitignore initialization). Then run:

```powershell
git commit -m "Initialize AgentHub multi-agent harness"
git remote add origin https://github.com/YOUR_USERNAME/AgentHub.git
git push -u origin main
```

Replace YOUR_USERNAME; authenticate with Git Credential Manager or GitHub CLI, not a token embedded in the remote URL. If origin already exists, inspect `git remote -v` locally before changing it. Do not share remote URLs containing credentials.

Keep private until the upstream license is resolved, all content is reviewed, and the final README is prepared. The scanner checks only current Git index content, not historical commits, external Pi configuration, or files on your PC. Runtime audit records may contain user prompts, tool arguments and absolute paths; do not publish WorkDatabase or raw screenshots/logs without reviewing them.
