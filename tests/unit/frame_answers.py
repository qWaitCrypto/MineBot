"""Decision's frame answers for tests that stand in for a judge with a bare choice.

A bare choice comes back as a protective answer would be taken on danger the facts show: a protective
act, an Agent rule or staying put as protection, with danger as its evidence; anything else as
ordinary work (act_frame.choice)."""

from __future__ import annotations

import functools

from minebot.app import reflex_question as rq


def answer(choice, *, branch=None, action=None):
    """The frame answer for choice, bound to action when given."""
    if isinstance(choice, rq.FrameChoice):
        return choice
    if choice == "unknown":
        return rq.UNKNOWN
    if branch is None:
        branch = "p" if rq.is_protective(choice) or choice == "stay_put" else "q"
    evidence = {"danger": "in_danger"} if branch == "p" else None
    return rq.FrameChoice(choice, branch, bound_act=action, evidence=evidence)


def answering(judge):
    """A judge stand-in whose bare choices come back as frame answers."""
    @functools.wraps(judge)
    async def answered(*args, **kwargs):
        return answer(await judge(*args, **kwargs))
    return answered
