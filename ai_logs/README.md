# AI session transcripts

AI assistants are allowed (docs/TASK.md section 11), and their **full session transcripts are part of
your submission**. Put them in this folder and commit them at least once a day, with your work.
Using AI costs you nothing. Transcripts that are missing, edited, or show the course AI policy
being removed or bypassed are an integrity issue.

| Tool | How to export |
| --- | --- |
| Claude Code | Copy the session files from `~/.claude/projects/<folder named after this repository>/*.jsonl` |
| Codex CLI | Copy the session files from `~/.codex/sessions/YYYY/MM/DD/*.jsonl` |
| Cursor, Copilot Chat, Windsurf | Use the chat's export or "copy all" command and save as Markdown |
| Web chats (claude.ai, ChatGPT, Gemini) | Export the conversation, or save it as Markdown or PDF. A share link alone is not enough: it can be deleted |

Name each file `YYYY-MM-DD_<tool>_<n>.<ext>`. Compress large files with `gzip`; do not trim them.

`policy_events.jsonl` is written by the harness when it restores a removed or edited policy file
(CLAUDE.md, AGENTS.md and the others). Do not edit or delete it.
