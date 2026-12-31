"""Bed intent and the Overworld sleep condition, shared by dispatch and use."""

from collections.abc import Mapping

from minebot.contract.messages import BodyState, ToolResult

BED_INTENTS = ('sleep', 'approach', 'set_spawn')

SLEEP_START_TICK = 12542
SLEEP_END_TICK = 23459
DAY_TICKS = 24000


def ticks_to_bedtime(clock: int) -> int:
    tick = clock % DAY_TICKS
    if SLEEP_START_TICK <= tick < SLEEP_END_TICK:
        return 0
    return (SLEEP_START_TICK - tick) % DAY_TICKS


def sleep_clock_sentence(ticks: int) -> str:
    if ticks == 0:
        return "The clock is in the bed's sleep window."
    unit = "tick" if ticks == 1 else "ticks"
    return f"The bed accepts sleep by the clock in {ticks} {unit}."


def sleep_window(state: BodyState | Mapping) -> dict:
    get = state.get if isinstance(state, Mapping) else lambda key: getattr(state, key, None)
    clock = get('time')
    dimension = str(get('dimension') or '').removeprefix('minecraft:')
    dark, weather = get('dark_outside'), get('weather')
    known = not get('missing') and isinstance(clock, (int, float)) and bool(dimension)
    ticks = ticks_to_bedtime(int(clock)) if known and dimension == "overworld" else None
    # Legacy snapshots have only a weather name and the day clock.
    if not isinstance(dark, bool):
        dark = weather == 'thunder' or ticks == 0
    opened = known and dimension == 'overworld' and dark
    return dict(dimension=dimension, day=get('day'), time=clock, weather=weather,
                sleeping=get('sleeping'), open=opened, ticks_to_sleep=0 if opened else ticks)


def sleep_expired(start: Mapping, now: Mapping) -> bool:
    if start.get('day') is not None and now.get('day') is not None and start['day'] != now['day']:
        return True
    before, after = start.get('time'), now.get('time')
    return (isinstance(before, (int, float)) and isinstance(after, (int, float))
            and (after < before or before < SLEEP_END_TICK <= after and not now.get('open')))


def bed_check(intent: str, window: dict, start: Mapping | None = None) -> ToolResult | None:
    """None means this intent can proceed. No use is evidence of a night skipped."""
    metrics = {'bed_intent': intent, 'sleep_window': window}
    if intent not in BED_INTENTS:
        return ToolResult(False, 'unknown_bed_intent', False, metrics=metrics)
    if intent == 'approach':
        return None
    if window['dimension'] and window['dimension'] != 'overworld':
        return ToolResult(False, 'bed_wrong_dimension', False, metrics=metrics)
    if window['ticks_to_sleep'] is None:
        return ToolResult(False, 'bed_state_unknown', True, metrics=metrics)
    if window['sleeping'] is True:
        return ToolResult(intent == 'sleep', 'already_sleeping', False, metrics={**metrics, 'sleeping_before': True})
    if intent == 'set_spawn':
        return None
    if start and sleep_expired(start, window):
        return ToolResult(False, 'sleep_window_expired', False, metrics=metrics)
    if not window['open']:
        ticks = window['ticks_to_sleep']
        fact = sleep_clock_sentence(ticks) if ticks else 'The game still reports daylight.'
        return ToolResult(False, 'bed_not_night', False, metrics={
            **metrics, 'slept': False, 'ticks_to_sleep': ticks, 'deciding_fact': fact})
    return None
