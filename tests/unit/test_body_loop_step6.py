"""Declared interruption execution and cancellation, not semantic acceptance."""
from minebot.app import commit_next
import asyncio
import copy
import time
import pytest
from types import SimpleNamespace
from minebot.app import reflex_question as rq
from minebot.app.body_control import BodyControl
from minebot.app.body_loop import BodyLoop
from minebot.app.wake_channel import FACT, attention
from tests.unit.frame_answers import answer as frame_answer, answering


def test_a_switch_stop_preserves_the_program_generation_and_does_not_notify_agent():
    async def run():
        steps=[];notifications=[]
        async def cancel(reason,**kw):
            steps.append((reason,kw));return {'settled':True}
        owner=SimpleNamespace(decision_client=SimpleNamespace(),direct_call_handoffs={},
            cancel_active_execution_with_facts=cancel,notify_reflex_fact=notifications.append,
            trace=SimpleNamespace(emit=lambda *a,**k:None))
        body=BodyLoop(owner);body.loop_state='work'
        record={'call_id':'plan-original','cancel_requested':False,'supervision_context':{'is_plan':True}}
        body.current=record
        await body._handoff(record,{'tool':'move_to','facts':{'position':[0,64,0]}},
                            {'reason':'decision_switch','confirmed':False},decision='switch')
        assert steps[0][1]['invalidate_generation'] is False
        assert notifications==[]
        assert owner.direct_call_handoffs['plan-original']['facts']['decision']['choice']=='switch'
    asyncio.run(run())


def test_protection_handoff_is_notice_only_and_other_direct_handoff_keeps_wake():
    async def handoff(*, protection):
        notifications = []

        async def cancel(reason, **kwargs):
            return {"settled": True}

        owner = SimpleNamespace(
            decision_client=SimpleNamespace(), direct_call_handoffs={},
            cancel_active_execution_with_facts=cancel, notify_reflex_fact=notifications.append,
            post_wake=notifications.append, trace=SimpleNamespace(emit=lambda *args, **kwargs: None),
        )
        loop = BodyLoop(owner)
        loop.loop_state = "work"
        record = {"call_id": "call-protection" if protection else "call-direct",
                  "tool": "pillar_up" if protection else "craft_item", "cancel_requested": False,
                  "supervision_context": {"is_reflex_action": protection}}
        loop.current = record
        execution = {"tool": record["tool"], "facts": {"position": [2, 65, 4],
                     "health_before": 18, "health": 16}}
        await loop._handoff(record, execution,
                            {"reason": "decision_call_agent", "confirmed": False}, decision="call_agent")
        return notifications

    protection = asyncio.run(handoff(protection=True))
    assert len(protection) == 1
    assert protection[0]["kind"] == "protection_result" and attention(protection[0]["kind"]) == FACT
    fact = protection[0]["fact"]
    assert fact["tool"] == "pillar_up" and fact["health_before"] == 18 and fact["health_after"] == 16
    direct = asyncio.run(handoff(protection=False))
    assert len(direct) == 1 and "wake" not in direct[0]


def test_equipment_is_only_a_failed_result_option_for_an_owned_other_tool_of_same_category():
    body={'selected_item':'wooden_pickaxe','inventory':{'stone_pickaxe':1,'iron_sword':1,'iron_pickaxe':0}}
    unrelated={'success':False,'reason':'target_unreachable'}
    assert not {k for k in rq.frame_options(tool='collect_resource',params={'item':'stone'},intent='Collect stone',
                                           facts=body,running=False,result=unrelated) if k.startswith('equip:')}
    failed={'success':False,'reason':'missing_required_tool'}
    options=rq.frame_options(tool='collect_resource',params={'item':'stone'},intent='Collect stone',facts=body,running=False,result=failed)
    assert options['equip:stone_pickaxe']=='Equip stone_pickaxe from the inventory and run the same call again: collect_resource(item="stone").'
    assert not {k for k in rq.frame_options(tool='collect_resource',params={},intent='Collect stone',facts=body,running=True) if k.startswith('equip:')}
    body['selected_item']=''
    failed['summary']={'broken_item':'wooden_pickaxe'}
    assert rq.equipment_candidates(body,failed)=={'equip:stone_pickaxe':'stone_pickaxe'}
    body['selected_item']='stone_pickaxe'
    assert rq.equipment_candidates(body,failed)=={}


def test_failed_protection_result_offers_same_owned_equipment_as_work_result():
    facts={'selected_item':'','inventory':{'stone_sword':1}}
    result={'success':False,'reason':'tool_broke','canRetry':False,
            'metrics':{'broken_item':'wooden_sword'}}
    options=rq.after_default_options(original_call='engage_entity(target="id")',
        intent='Kill the target',default_call='engage_entity(target="id")',result=result,facts=facts)
    assert list(options)==['resume','equip:stone_sword','call_agent']
    assert options['equip:stone_sword']=='Equip stone_sword from the inventory and run the same call again: engage_entity(target="id").'
    result['success']=True
    assert not any(k.startswith('equip:') for k in rq.after_default_options(
        original_call='engage_entity(target="id")',intent='Kill the target',
        default_call='engage_entity(target="id")',result=result,facts=facts))


def test_protection_equipment_is_judged_then_retries_protection_without_agent_wake():
    async def run():
        calls=[];retries=[];questions=[];notifications=[];stops=[]
        # Still burning: the equipment chosen inside the protective episode is protection's own step.
        facts={'health':20,'selected_item':'','inventory':{'stone_sword':1},'on_fire':True}
        async def state():return copy.deepcopy(facts)
        async def cancel(reason,**kw):stops.append((reason,kw));return {'settled':True}
        async def call(tool,*args,**kw):
            calls.append(kw)
            assert kw['claim_holder']=='threat'
            assert kw['supervision_context']['is_reflex_action'] is True
            assert kw['supervision_context']['reflex_action_choice']=='engage'
            facts['selected_item']='stone_sword'
            return {'success':True,'reason':'equipped','_execution':{'delivered':True}}
        owner=SimpleNamespace(decision_client=SimpleNamespace(),
            registry=SimpleNamespace(get=lambda name:SimpleNamespace(name=name)),
            run_tool=call,cancel_active_execution_with_facts=cancel,
            notify_reflex_fact=notifications.append,post_wake=notifications.append,trace=SimpleNamespace(emit=lambda *a,**kw:None))
        loop=BodyLoop(owner)
        loop._read_idle_facts=state
        async def judge(*args,**kw):
            questions.append(kw['options'])
            if len(questions)==1:
                assert 'equip:stone_sword' in kw['options']
                return 'equip:stone_sword'
            return 'resume'
        loop._judge_terminal_frame=answering(judge)
        async def equip_judge(**kw):
            assert kw['tool'].name=='equip_item'
            assert facts['selected_item']=='stone_sword'
            return 'next_step'
        loop.decide_plan_result=equip_judge
        async def retry(chosen,record,**kw):
            assert facts['selected_item']=='stone_sword'
            retries.append(chosen.bound_act)
            facts.pop('on_fire')  # the fight with the new sword put the danger out
            return chosen,{'success':True,'reason':'killed'},kw['call_id']
        loop._execute_protection=retry
        record={'call_id':'original','tool':'engage_entity','params':{'target':'id'},
            'started_at':time.monotonic(),'timeout_s':2,'questions':0,
            'supervision_context':{'intent':'Kill the target'}}
        failed={'success':False,'reason':'tool_broke','canRetry':False,'metrics':{'broken_item':'wooden_sword'}}
        answer=await loop._after_default_action(record,('engage_entity',{'target':'id'}),failed,'fight',protective_choice='engage', episode=True)
        assert answer=='resume'
        assert len(calls)==1 and len(questions)==2
        assert retries==[('engage_entity',{'target':'id'})]
        assert all(not kwargs['invalidate_generation'] for _,kwargs in stops)
        assert not notifications
    asyncio.run(run())


def test_idle_protection_keeps_its_terminal_for_decision_before_next_idle_frame():
    async def run():
        questions=[];notifications=[];actions=[]
        tool=SimpleNamespace(name='engage_entity',sidecar=SimpleNamespace(timeout_s=1))
        owner=SimpleNamespace(decision_client=SimpleNamespace(),registry=SimpleNamespace(get=lambda _:tool),
            trace=SimpleNamespace(emit=lambda *a,**kw:None),notify_reflex_fact=notifications.append,post_wake=notifications.append)
        loop=BodyLoop(owner)
        facts={'health':20,'selected_item':'','inventory':{'stone_sword':1}}
        loop._read_idle_facts=lambda:asyncio.sleep(0,result=facts)
        loop._default_action=lambda *args:('engage_entity',{'target':'id'})
        async def execute(chosen,record=None,**kw):
            actions.append(chosen.bound_act)
            return chosen,{'success':False,'reason':'tool_broke','canRetry':False,
                'metrics':{'broken_item':'wooden_sword'}},'native-fight'
        loop._execute_protection=execute
        async def judge(*args,**kw):
            questions.append(kw)
            assert 'equip:stone_sword' in kw['options']
            assert 'resume' not in kw['options'] and 'stay' in kw['options']
            assert kw['supervision_context']['goal']==''
            return 'stay'
        loop._judge_terminal_frame=answering(judge)
        await loop._run_idle_protection(frame_answer('engage'),facts)
        assert len(questions)==1 and len(actions)==1
        assert not notifications and len(loop.recent_experiences)==1
        assert loop.loop_state=='idle'
    asyncio.run(run())


@pytest.mark.parametrize('answer', ['unknown', 'call_agent'])
def test_idle_protection_result_unknown_obeys_tool_deadline_and_call_agent_notifies_once(answer,monkeypatch):
    async def run():
        calls=[];notifications=[];questions=[]
        tool=SimpleNamespace(name='engage_entity',sidecar=SimpleNamespace(timeout_s=.025))
        owner=SimpleNamespace(decision_client=SimpleNamespace(),registry=SimpleNamespace(get=lambda _:tool),
            trace=SimpleNamespace(emit=lambda *a,**kw:None),notify_reflex_fact=notifications.append,post_wake=notifications.append)
        loop=BodyLoop(owner)
        loop._default_action=lambda *args:('engage_entity',{'target':'id'})
        async def execute(chosen,record=None,**kw):
            calls.append(chosen.bound_act)
            return chosen,{'success':False,'reason':'tool_broke','metrics':{'broken_item':'wooden_sword'}},'fight'
        loop._execute_protection=execute
        loop._read_idle_facts=lambda:asyncio.sleep(0,result={'health':20,'inventory':{'stone_sword':1},'selected_item':''})
        async def judge(*args,**kw):questions.append(kw);return answer
        loop._judge_terminal_frame=answering(judge)
        started=time.monotonic()
        await loop._run_idle_protection(frame_answer('engage'),{})
        assert len(calls)==1 and questions
        assert len(notifications)==(1 if answer=='call_agent' else 0)
        assert time.monotonic()-started < .15
    monkeypatch.setattr('minebot.app.body_loop.FACT_FRAME_INTERVAL_S',.001)
    asyncio.run(run())


def test_idle_protection_dispatch_does_not_inherit_completed_agent_goal():
    async def run():
        contexts=[]
        owner=SimpleNamespace(decision_client=SimpleNamespace(),
            agent_context=SimpleNamespace(goal_text='Walk to a location; this task has ended.'),
            registry=SimpleNamespace(get=lambda name:SimpleNamespace(name=name)),
            trace=SimpleNamespace(emit=lambda *a,**kw:None))
        async def call(*args,**kw):contexts.append(kw['supervision_context']);return {'success':True}
        owner.run_tool=call
        loop=BodyLoop(owner)
        idle_record={'supervision_context':{'idle_protection':True}}
        await loop._execute_protection(frame_answer('engage', action=('engage_entity',{'target':'id'})),idle_record,call_id='fight')
        assert contexts[0]['goal']==''
        assert loop._plan_context(supervision_context=contexts[0],tool=SimpleNamespace(name='engage_entity'),params={})['goal']==''
        assert owner.agent_context.goal_text=='Walk to a location; this task has ended.'
        # The original work context is still available during a work interruption.
        await loop._execute_protection(frame_answer('engage', action=('engage_entity',{'target':'id'})),
            {'supervision_context':{'is_plan':True}},call_id='work-fight')
        assert 'goal' not in contexts[1]
    asyncio.run(run())


def test_direct_equipment_unknown_waits_without_replaying_the_write(monkeypatch):
    async def run():
        calls=[];stops=[];judged=[]
        async def cancel(reason, **kw): stops.append((reason, kw))
        async def tool_call(tool, *args, **kw):
            calls.append(kw)
            return {'success': True, 'reason': 'equipped', '_execution': {'delivered': True}}
        runtime = SimpleNamespace(decision_client=SimpleNamespace(),
            registry=SimpleNamespace(get=lambda name:SimpleNamespace(name=name)),
            cancel_active_execution_with_facts=cancel, run_tool=tool_call, body_control=BodyControl(),
            trace=SimpleNamespace(emit=lambda *a, **kw: None))
        commit_next.take(runtime.body_control, 'fight', holder='agent_plan')
        loop = BodyLoop(runtime)
        async def state(): return {'selected_item': 'stone_sword', 'inventory': {'stone_sword':1}}
        async def judge(**kw):
            judged.append(kw)
            return 'unknown' if len(judged)==1 else 'next_step'
        loop._read_idle_facts = state
        loop.decide_plan_result = judge
        record = {'claim_id':'fight', 'started_at':time.monotonic(), 'timeout_s':2,
                  'supervision_context':{'intent':'Kill the zombie'}}
        answer = await loop._run_result_equipment(record, SimpleNamespace(name='engage_entity'), {'target':'id'},
                                                  'stone_sword', answer=frame_answer('equip:stone_sword'))
        assert answer == 'repeat'
        assert len(calls)==1 and len(judged)==2
        assert calls[0]['tool_call_id'].startswith('plan-equipment_')
        # A step of the work it serves: under the work's own claim and role, with nothing stopped.
        assert calls[0]['body_claim_id'] == 'fight' and calls[0]['claim_holder'] == 'agent_plan'
        assert stops == []
        assert record['equipment_result']['result']
    monkeypatch.setattr('minebot.app.direct_call_supervision.FACT_FRAME_INTERVAL_S', .001)
    asyncio.run(run())


def test_a_fight_that_lost_its_target_does_not_offer_the_spare_sword():
    """Target gone, sword intact: equipping the spare to fight nothing was
    chosen each time."""
    facts = {'selected_item': 'wooden_sword', 'inventory': {'wooden_sword': 1, 'stone_sword': 1}}
    lost = {'success': False, 'reason': 'target_lost', 'canRetry': True}
    options = rq.after_default_options(original_call='', intent='', default_call='engage_entity(target="id")',
                                       result=lost, facts=facts, protective_choice='engage')
    assert not any(k.startswith('equip:') for k in options)
    broke = {'success': False, 'reason': 'tool_broke', 'metrics': {'broken_item': 'wooden_sword'}}
    options = rq.after_default_options(original_call='', intent='', default_call='engage_entity(target="id")',
                                       result=broke, facts=facts, protective_choice='engage')
    assert 'equip:stone_sword' in options
