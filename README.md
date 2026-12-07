# Freehand in Tern

This wrapper runs the Microsoft Freehand agent in a native Tern chat. Install [Tern](https://github.com/stencil-hq/tern-sdk), [uv](https://docs.astral.sh/uv/), and [Freehand](https://github.com/microsoft/FreeHand) first. With `uv` and `freehand` on your PATH, run `./freehand-tern` from this checkout in a Tern pane. Enter commands in the composer and press Return.

| Command or shortcut | What it does |
| --- | --- |
| Return while Freehand is working | Steer the active turn with a text follow-up. |
| **Option+Q** (also Ctrl+Q) | Queue the draft and its attachments as a separate turn. When idle, send immediately. |
| Up on an empty composer | Take back the last undelivered follow-up. Stopping a turn returns unsent follow-ups to the composer. |
| `/switch` or Option+P | Open the model picker. `/switch <model-id>` switches directly. |
| `/resume` | Find and reopen a saved session without leaving Tern. |
| `/git` | Review the current checkout: branch, upstream, changed files, and diffs. |

| `/fast`, `/fast on`, `/fast off` | Toggle OpenAI priority processing for GPT in this session. Requires provider support and may cost more. |
| `/skills` | List skills. Use `/skill <name> [instructions]` or `/<name> [instructions]` to invoke one. |
| `/` | Open the command menu. Keep typing to filter it. |
| Up / Down (command menu) | Browse and highlight commands. Tab or Return fills in the highlighted command; press Return again to run it. Esc dismisses the menu. |
| `/help` or `?` on an empty composer | Show commands and shortcuts. |
| `/exit` or `/quit` | Close the chat and return to the shell. |
| Shift+Tab | Cycle through the model's supported thinking levels between turns. |
| Option+Backspace / Option+Delete | Delete the previous / next word. |
| Option+Left / Option+Right | Move by word. |
| Option+Up / Option+Down | Move to the start or end of the current line. Repeat to move to the previous or next line. |
| Command+Backspace | Delete to the start of the line. |
| Ctrl+W / Ctrl+U / Ctrl+K | Delete backward by word / to the start of the line / to the end of the line. |

If Option types characters instead of sending an Alt chord, set **Settings → Keyboard → Modifiers → Option as Alt** in Tern, or use Ctrl+Q or the **Queue** button.

## Git review

In native chat, type `/git` to inspect the checkout containing the session’s working directory. Type to filter files, then select a change and press Return (or click **Inspect diff**). A partially staged file appears under both **Staged** and **Unstaged**, with a separate diff for each. Untracked files are previewed as additions. The panel reads cached upstream information without fetching, refreshes when an active turn ends, and has a **Refresh** button for changes made elsewhere. It never stages, commits, or pushes. Press Esc to return to the draft.

## Full Freehand TUI

Type `/tui` or launch `freehand-tern --tui` to use the installed Freehand TUI directly in the same pane. That mode uses Freehand's own commands, keymap, history, Vim editing, file mentions, and interactive screens, with Option+Q and Shift+Tab added. Commands that don't have a native composer UI, such as `/login`, `/vim`, and `/context`, hand off to that TUI with the current session. Use `/tern` there to return to the native chat without starting a new session.

`/init`, `/review`, and personal and trusted-project Markdown commands use Freehand's own expansion in both modes. A leading space sends a slash command as text instead of running it.
