"""Restored real inputs, verified offline before the running-only wording change."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from minebot.app.direct_call_supervision import CallSupervisor
from minebot.app import reflex_question as rq
from tests.unit.reflex_expected import animals_and_totals, health_measured_beside_health, intent_question_while_running, main_hand_beside_inventory


def test_real_running_inputs_compile_the_offline_verified_done_question_beside_the_act_request():
    # The request itself is now the act frame (act_frame); what the historical fixture still verifies is the
    # separate question whether the intent is reached, written on the frame's words as recorded.
    fixture=json.loads((Path(__file__).parents[1]/'fixtures/reflex_step2_running_intent_frames.json').read_text())
    assert len(fixture['cases']) == 15
    for case in fixture['cases']:
        compiler=CallSupervisor(SimpleNamespace(
            trace=SimpleNamespace(emit=lambda *a,**k:None),
            agent_context=SimpleNamespace(goal_text=case['goal'])))
        saved=case['frame_input']
        compiler._vitals._samples=copy.deepcopy(saved['vital_samples'])
        with patch('time.monotonic',return_value=saved['monotonic_s']):
            execution=compiler._frame(saved['execution'])
        tool=SimpleNamespace(name=case['tool'])
        options=compiler._options_for(tool,{'tool':tool.name,'params':case['params'],
            'supervision_context':case['supervision_context']},execution=execution)
        request=compiler._question(case['call_id'],tool,case['params'],execution,
            idle_s=case['idle_s'],purpose=case['purpose'],options=options,
            supervision_context=case['supervision_context'])
        done=request.pop('_done',None)
        sent={key:value for key,value in request.items() if not key.startswith('_')}
        assert set(sent['questions'])<={'act','target'} and 'continue' in sent['questions']['act']['criteria'],case['seq']
        facts=execution.get('facts',{})
        expected=main_hand_beside_inventory(case['expected_request'],facts)
        expected=animals_and_totals(expected,facts)
        expected=health_measured_beside_health(expected,facts)
        if rq._CJK.search(expected['state'].get('task') or ''):
            expected['state'].pop('task')
        context=case['supervision_context']
        if context.get('intent') and not context.get('is_reflex_action'):
            _,expected_done=intent_question_while_running(expected,context['intent'])
            assert done==expected_done,case['seq']
        else:
            assert done is None,case['seq']


def test_terminal_and_idle_wording_is_not_changed_by_running_intent_clarification():
    state=rq.frame_state(goal='make a pickaxe',intent='there is a pickaxe in the inventory',
        tool='craft_item',params={'item':'wooden_pickaxe'},facts={'inventory':{'wooden_pickaxe':1}},
        running=False,result={'success':True})
    assert state['agent_intent']=='there is a pickaxe in the inventory'
    assert 'current_work' not in state
    idle=rq.idle_state({'health':20,'oxygen':300},rq.idle_options({'health':20,'oxygen':300}))
    assert 'agent_intent' not in idle
