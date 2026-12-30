---
title: Reload another running Pi session through iTerm
date: 2026-12-30
category: developer-experience
module: host Pi sessions
problem_type: developer_experience
component: development_workflow
severity: low
applies_when:
  - Pi extensions, settings or AGENTS.md changed and other open sessions must pick them up
  - The owner is working remotely and cannot type /reload in each session
retire_when: "Pi gains a way to reload a session from outside it; check the Pi CLI help and docs"
tags: [pi, reload, iterm, osascript, sessions]
---

# Reload another running Pi session through iTerm

## Context

Open Pi sessions keep their old extensions, settings and `AGENTS.md` until `/reload` runs inside them. Two sessions separately worked out how to do that from outside. The method below reloaded eight sessions on December 30, 2026 (Pi 1.12.0, iTerm2).

## Guidance

The scripts are on the owner's Mac in `~/.pi/agent/bin/pi-reload/`, outside this repo.

1. List sessions with `ps -axo pid,tty,command`, looking for the command `pi`. Find your own by following parent processes from your shell, and leave it out.
2. Read a session's screen with `osascript send.scpt /dev/ttysNNN`. This types nothing.
3. Reload only when the turn has ended and the input box is empty: the last two horizontal rules are adjacent and neither shows `Working`.
4. For an idle session, run `osascript send.scpt /dev/ttysNNN go`. It types `/reload`, waits a second, then sends `ESC [13;2u` (Shift+Enter), which is the submit key in the owner's Pi setup. It takes about 13 seconds.
5. For a busy session, or your own, start the watcher detached. It waits up to 12 hours for the turn to end:

   ```bash
   nohup python3 watch.py /dev/ttysNNN <pi pid> <session .jsonl> > ttysNNN.log 2>&1 < /dev/null & disown
   ```

   The log says `RELOADED` when it is done.

## Why This Matters

- Typing into a busy session, or one with a draft in its input box, can disturb the owner's work.
- "Reloaded keybindings, extensions..." on screen is not proof by itself, because the line may be left from an earlier reload. The watcher's `RELOADED` has the same weakness. Compare the process's listening ports before and after: a reload opened new ones in all seven sessions checked this way.

  ```bash
  lsof -nP -a -p <pi pid> -iTCP -sTCP:LISTEN
  ```

- Finish and merge settings changes first. A reload reads the files as they are at that moment, including the main checkout's `AGENTS.md`.

## When to Apply

- After changing anything under `~/.pi/agent` or a project `AGENTS.md` while other sessions are open.
- Only when the owner has asked for other sessions to be reloaded.
