"""The consequence an option carries, said as facts: what the mobs within reach
of the Body do while it acts, and what an action leaves behind. Who can reach the Body
where an option leaves it is exposure's (test_exposure_consequences.py)."""
from minebot.app import reflex_question as rq


# What one blow of each item takes, for the Body's per-item counts (blow_by_item) the test mobs carry.
BLOW_HURT = {'iron_sword': 6, 'diamond_sword': 7, 'bare_hand': 1}


def _mob(kind, name, dist, mob_id, health=None, most=None):
    mob = {'type': kind, 'name': name, 'hostile': True, 'id': mob_id, 'pos': [10 + dist, 64, 0], 'dist': dist}
    if health is not None:
        mob.update(health=health, max_health=most, blow_by_item={
            item: {'hurt': hurt, 'blows_to_kill': -(-health // hurt)} for item, hurt in BLOW_HURT.items()})
    return mob


def _facts(*mobs, inventory=None):
    return {'position': [10.5, 64, 0.5], 'health': 14, 'food': 20, 'oxygen': 300,
            'inventory': inventory or {'bow': 1, 'arrow': 16, 'iron_sword': 1}, 'selected_item': 'iron_sword',
            'nearby_entities': list(mobs)}


def test_ranged_says_a_mob_in_reach_strikes_while_the_bow_is_drawn():
    ranged = rq.protective_options(_facts(_mob('wither_skeleton', 'Wither Skeleton', 2.0, 'w-1')))['ranged']
    assert 'Drawing the bow takes about a second; the Wither Skeleton at 2 blocks is within striking reach of the Body.' in ranged


def test_ranged_names_another_mob_in_reach_and_not_a_far_one():
    far = rq.protective_options(_facts(_mob('skeleton', 'Skeleton', 10.0, 's-1')))['ranged']
    assert 'Drawing the bow' not in far
    both = rq.protective_options(_facts(_mob('skeleton', 'Skeleton', 10.0, 's-1'),
                                        _mob('zombie', 'Zombie', 1.5, 'z-1')))['ranged']
    assert 'Drawing the bow takes about a second; the Zombie at 1.5 blocks is within striking reach of the Body.' in both


def test_a_shot_struck_in_reach_says_which_mob_struck():
    result = {'success': False, 'reason': 'struck_in_reach',
              'metrics': {'target_distance': 2.0, 'max_range': 64,
                          'struck_by': {'id': 'w-1', 'type': 'wither_skeleton', 'name': 'Wither Skeleton',
                                        'distance': 1.8}}}
    sentence = rq.result_sentence('ranged_attack(target="w-1")', result)
    assert 'It reported failure: struck_in_reach.' in sentence
    assert 'The target is 2 blocks away' in sentence
    assert 'The Wither Skeleton at 1.8 blocks struck the Body while it drew the bow.' in sentence


def test_a_move_says_how_far_the_body_moved():
    ended = {'success': True, 'reason': 'moved_away', 'metrics': {'moved_blocks': 5.7}}
    assert rq.result_sentence('move_away()', ended) == 'move_away() has ended normally. The Body moved 5.7 blocks.'
    stopped = {'success': False, 'reason': 'no_route', 'metrics': {'moved_blocks': 0}}
    assert 'The Body moved 0 blocks.' in rq.result_sentence('move_away()', stopped)


def test_move_away_says_which_mobs_it_leaves_within_reach():
    run = rq.protective_options(_facts(_mob('zombie', 'Zombie', 2.2, 'z-1', health=5, most=20)))['move_away']
    assert 'Moving away leaves within the Body\'s reach: the Zombie at 2.2 blocks with 5 of 20 health.' in run
    far = rq.protective_options(_facts(_mob('zombie', 'Zombie', 6.0, 'z-1', health=5, most=20)))['move_away']
    assert 'Moving away leaves' not in far


def _paced(kind, name, dist, mob_id, pace):
    return {**_mob(kind, name, dist, mob_id), 'moves_at': pace}


def test_a_spider_with_a_pace_is_not_said_as_faster_than_the_body():
    # Its pace (3.9 blocks a second) is under the Body's walk (4.3) and sprint (5.6).
    spider = {**_facts(_paced('spider', 'Spider', 6.0, 's-1', 3.9)), 'walks_at': 4.3, 'sprints_at': 5.6}
    run = rq.protective_options(spider)['move_away']
    assert 'faster than the Body' not in run and 'blocks a second' not in run



IRON_ARMOUR = {'head': 'iron_helmet', 'chest': 'iron_chestplate', 'legs': 'iron_leggings', 'feet': 'iron_boots'}


def _warden(dist=2.0):
    return {**_mob('warden', 'Warden', dist, 'w-9', health=500, most=500), 'strikes_for': 16.0}


def _fight_facts(*mobs, inventory=None, hand='iron_sword', **extra):
    return {**_facts(*mobs, inventory=inventory), 'health': 9.4, 'selected_item': hand, 'armor': dict(IRON_ARMOUR),
            **extra}


def test_engage_says_the_trade_of_blows():
    engage = rq.protective_options(_fight_facts(_warden(), health=20))['engage']
    assert ('The Warden strikes for 16 before armour, 11.5 through the Body\'s armour 15: 2 of its blows take the'
            ' Body\'s 20 health, while its 500 health takes about 84 blows of the iron_sword.') in engage


def test_each_creature_at_hand_says_its_blow():
    zombie = {**_mob('zombie', 'Zombie', 1.5, 'z-1', health=20, most=20), 'strikes_for': 2.5}
    husk = {**_mob('husk', 'Husk', 1.8, 'h-1', health=20, most=20), 'strikes_for': 2.5}
    assert 'The Zombie strikes for 2.5 and the Husk for 2.5 before armour.' in rq.protective_options(
        _fight_facts(_warden(), zombie, husk))['engage']
    engage = rq.protective_options(_fight_facts(_warden(), zombie))['engage']
    assert 'The Warden strikes for 16 before armour, 11.5 through the Body\'s armour 15: 1 of its blows takes' in engage
    assert 'The Zombie strikes for 2.5 before armour.' in engage
    assert 'With the iron_sword, the Zombie\'s 20 health takes about 4 blows and the Warden\'s 500 about 84 blows.' in engage


def test_engage_counts_blows_of_the_weapon_the_body_draws():
    facts = _fight_facts(_warden(), inventory={'diamond_sword': 1, 'cobblestone': 9}, hand='cobblestone')
    assert 'its 500 health takes about 72 blows of the diamond_sword.' in rq.protective_options(facts)['engage']


def test_a_hand_item_the_body_gives_no_count_for_says_unknown():
    facts = _fight_facts(_warden(), inventory={'diamond_pickaxe': 1}, hand='diamond_pickaxe')
    engage = rq.protective_options(facts)['engage']
    assert 'How many blows of the diamond_pickaxe its 500 health takes is unknown.' in engage


def test_bare_hands_and_no_armour_are_said():
    facts = _fight_facts(_warden(), inventory={'bread': 1}, hand='', armor={'head': '', 'chest': '', 'legs': '', 'feet': ''})
    engage = rq.protective_options(facts)['engage']
    assert ('16 through the Body\'s armour 0: 1 of its blows takes the Body\'s 9 health, while its 500 health'
            ' takes about 500 blows with bare hands.') in engage


def test_keep_fighting_says_the_trade():
    keep = rq.protecting_options(_fight_facts(_warden()), 'engage', 'w-9')['keep_fighting']
    assert ('The Warden strikes for 16 before armour, 11.5 through the Body\'s armour 15: 1 of its blows takes the'
            ' Body\'s 9 health, while its 500 health takes about 84 blows of the iron_sword.') in keep


def test_a_rule_that_fights_says_the_trade():
    rule = {'when': 'a hostile mob is near', 'then': 'fight it',
            'call': {'tool': 'engage_entity', 'arguments': {'target': 'nearest_hostile'}}}
    options = rq.protective_options(_fight_facts(_warden(), life_profile={'rules': [rule]}))
    assert 'The Warden strikes for 16 before armour' in options['rule_1']
    assert 'while its 500 health takes about 84 blows of the iron_sword.' in options['rule_1']


def test_a_creature_that_does_not_strike_says_only_the_blows():
    skeleton = _mob('skeleton', 'Skeleton', 2.0, 's-1', health=20, most=20)
    engage = rq.protective_options(_fight_facts(skeleton))['engage']
    assert 'strikes for' not in engage
    assert 'Its 20 health takes about 4 blows of the iron_sword.' in engage
    wounded = _mob('zombie', 'Zombie', 2.0, 'z-1', health=3, most=20)
    assert 'Its 3 health takes about 1 blow of the iron_sword.' in rq.protective_options(_fight_facts(wounded))['engage']


def test_low_air_is_a_consequence_of_fighting_including_rules_and_continuation():
    rule = {'when': 'in danger', 'then': 'fight', 'call': {'tool': 'engage_entity', 'arguments': {'target': 'w-9'}}}
    facts = _fight_facts(_warden(), item_rules=[rule], oxygen=-3, head_in_liquid=True,
                         water_mobility={'eyes_underwater': True, 'air_way_blocks': 8})
    options = rq.protecting_options(facts, 'engage', 'w-9')
    for key in ('engage', 'rule_1', 'keep_fighting'):
        assert 'without air' in options[key]
    assert 'without air' not in options['swim_up']
    assert 'without air' not in rq.protective_options({**facts, 'head_in_liquid': False, 'water_mobility': {}})['engage']


def test_pillar_rule_says_what_material_is_missing_without_hiding_the_choice():
    rule = {'when': 'hurt', 'then': 'climb', 'call': {'tool': 'pillar_up',
            'arguments': {'blocks': 6, 'scaffold_blocks': ['tuff', 'moss_block']}}}
    facts = {'item_rules': [rule], 'inventory': {'dirt': 64}}
    words = rq.protective_options(facts)['rule_1']
    assert 'cannot' in words and '0 of 6' in words
    for inventory in (None, {'minecraft:tuff': 4, 'moss_block': 2}):
        assert 'cannot' not in rq.protective_options({**facts, 'inventory': inventory})['rule_1']
