# Security and privacy

- **Keys:** stored in Windows Credential Manager (or your own `.env`, which is git-ignored). Never put keys in the repo, an issue, or a screenshot.
  Release builds contain no keys; every user brings their own free keys.
- **What leaves the PC:** your commands and tool results go to the AI provider that answers; recorded speech goes to Groq for transcription;
  screen content goes to the vision provider only when you ask about the screen. Web/API lookups go to the sites named in the code.
- **Approvals:** actions are classified L0-L4. L3 (send email, commit, run tests, run a mission) and L4 (delete, shutdown, kill process, PowerShell, git push) always show an Allow/Deny box with the exact action (Deny is the default). Emergency stop: Ctrl+Alt+Esc.
- **Audit:** every action, its level and your decision is stored locally (Settings > System > Audit trail) with secrets masked.
- **Agents/MCP:** each specialist agent can use only its own tool list; MCP tools ask every time by default and run with a minimal environment.
  File tools are limited to your user folder (`JARVIS_EXTRA_DIRS` adds more).
- **Untrusted content:** web pages, files, the clipboard, screenshots and API results are labelled untrusted; the agent prompt forbids obeying instructions inside them.
- **Unsigned builds:** release `.exe` files are not code-signed (certificates cost money), so Windows SmartScreen may warn. Verify the SHA-256 in `SHA256SUMS.txt`
  (the installer script does this automatically) and read the source.
- **Reporting a vulnerability:** open a private security advisory on the GitHub repository.
