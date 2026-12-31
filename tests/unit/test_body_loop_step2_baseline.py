"""Equal-input compiler baseline; missing historical snapshots are NOT reconstructed.

The request itself is now the act frame (act_frame). What the recorded inputs still verify is the separate
question whether the intent is reached, written on the frame's words with only the verified changes applied."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from minebot.app import reflex_question as rq
from minebot.app.direct_call_supervision import CallSupervisor
from tests.unit.reflex_expected import animals_and_totals, intent_question_while_running, main_hand_beside_inventory


def test_step2_inputs_compile_the_verified_done_question_beside_the_act_request():
    root = Path(__file__).parents[2]
    fixture = json.loads((root / 'tests/fixtures/reflex_step2_equivalent_inputs.json').read_bytes())
    cases = fixture['cases']
    assert len(cases) == 118
    assert sum(bool(c['execution']['facts']) for c in cases) == 109
    runtime = SimpleNamespace(agent_context=SimpleNamespace(goal_text=''),
                              trace=SimpleNamespace(emit=lambda *a, **kw: None))
    compiler = CallSupervisor(runtime)
    with patch('time.monotonic', return_value=fixture['clock_s']):
        for case in cases:
            tool = SimpleNamespace(name=case['execution']['tool'])
            record = {'tool': tool.name, 'params': case['params'], 'supervision_context': case['context']}
            options = compiler._options_for(tool, record, execution=case['execution'])
            request = compiler._question(str(case['seq']), tool, case['params'], case['execution'],
                                         idle_s=0, purpose='running_frame',
                                         supervision_context=case['context'], options=options)
            done = request.pop('_done', None)
            assert 'continue' in request['questions']['act']['criteria'], case['seq']
            expected = copy.deepcopy(case['old_request'])
            intent = expected['state'].get('agent_intent')
            if intent:
                expected['state']['agent_intent'] = f'The Agent wants the following result: “{intent}”.'
            expected = main_hand_beside_inventory(expected, case['execution']['facts'])
            expected = animals_and_totals(expected, case['execution']['facts'])
            # A task Decision cannot read (Chinese) is left out of the frame (reflex_question._CJK).
            if rq._CJK.search(expected['state'].get('task') or ''):
                expected['state'].pop('task')
            if intent and not case['context'].get('is_reflex_action'):
                _, expected_done = intent_question_while_running(expected, intent)
                assert done == expected_done, case['seq']
            else:
                assert done is None, case['seq']
