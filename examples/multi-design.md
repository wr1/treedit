---
name: multi-design
description: Two independent design graphs in one file; each owns the tree sections below it
treedit: design
---

# Two systems in one file

This file holds two independent design graphs. Each graph owns the tree sections
below it, up to the next graph, and the graph on the canvas follows the editor's
caret: click into a fence, or into one of its trees, to switch. Node ids may
repeat — both graphs below have an `Idle`, with a different tree each — and each
graph keeps its own positions and folds. D2 blocks work the same way.

## Door

```mermaid
stateDiagram-v2
    %% the door's life cycle
    [*] --> Idle
    Idle --> Open : open
    Open --> Idle : close
    Idle --> Locked : lock
    Locked --> Idle : unlock
```

## Idle

- entry: motor off
- accepts
  - open (if not blocked)
  - lock
- shows: green LED

## Open

- entry: start the 30 s timer
- on timeout: close
  - beep twice first

## Locked

- entry: engage the bolt
- accepts
  - unlock (with a valid badge)

## Build

```mermaid
flowchart LR
    %% a pipeline, not a life cycle
    Idle[Waiting] -->|job| Busy
    Busy -->|ok| Done
    Busy -.->|retry| Idle
    Busy -->|fail| Failed
```

- Idle
  - waits for a job
- Busy
  - runs the job
    - step one
    - step two
  - retries once
- Done
  - reports success
- Failed
  - reports the error
  - keeps the log
