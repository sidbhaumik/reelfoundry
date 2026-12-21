# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem. Report it privately through GitHub instead: on the repository's **Security** tab, choose **Report a vulnerability**.

Include what you found, how to reproduce it, and the version or commit of ReelFoundry you used. You should get a reply within a week. If the report is confirmed, a fix is released and the advisory is published with credit to you, unless you prefer otherwise.

## Supported versions

Only the latest release gets security fixes.

## What counts

ReelFoundry runs with your Anthropic and Gemini API keys and spends money on your behalf, so these are in scope:

- API keys reaching logs, the web app, generated files in `studio/`, reports or anything committed to git
- Money spent without the approval the pipeline promises, for example a step that runs past an approval gate, ignores the per-story budget, or starts a gate-3 redo before you confirm its plan
- Text in a brief, storyboard, reviewer notes or an uploaded file that makes an agent read or write files outside the story's own folders, or run commands
- Uploaded reference photos or music being written outside their intended folders, or a crafted file name escaping its folder
- The web app being reachable from other machines when it is started with its default settings

Problems in Claude, Gemini, FFmpeg or the libraries ReelFoundry depends on should go to their maintainers.
