---
name: recovery-and-continuation
description: Recover interrupted physical work without replaying stale actions when preemption, death, restart, mobility failure, or partial completion occurs.
tools:
  - read_state
---

# Recovery And Continuation

## Use When

Use this methodology after preemption, death, restart reconciliation, mobility
failure, or a tool result that leaves the admitted objective incomplete.

## Do Not Use When

Do not use it to manufacture continuation after terminal impossibility, to
repeat a stale action, or to turn routine errors into durable memory.

## Method

Compare the original goal with current Body evidence. An interruption can
leave partial effects, so the current position, inventory and terminal
results determine what work remains. A new program waiting for active
protection still has to wait on its first Body function.

A stalled item carries the outcome of its last attempt. You can revise
its target, references or conditions, take over directly, or set it aside.
Pausing an item removes its work from the ladder while you deliberate.

## Evidence Of Success

Check the original objective against fresh Body state, inventory changes
and action results. A blocker describes what prevented an attempt.

## Failure And Adaptation

A failure with `canRetry=false` (`r.can_retry` is `False` in
Python) says an unchanged retry has no useful path. While the attempt
memory matches the failure, the same call returns `same_as_before` without dispatch.
The program can try another method, choose a different target, or end the program.

## Boundaries

Recovery never bypasses authoritative terminal truth, the single Body owner,
or the admitted task lifetime.
