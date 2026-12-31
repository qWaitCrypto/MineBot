"""Native player observations and handler continuation; not model acceptance."""
import pytest
from minebot.app import reflex_question as rq
from minebot.app.direct_call_supervision import CallSupervisor


@pytest.mark.parametrize('key', ['entities', 'nearby_entities', 'entities_near'])
def test_native_player_list_feeds_prose_options_and_binding(key):
    player = {'id': '47adfe28-5d0f-31e3-992c-e409ace53612', 'type': 'player',
              'name': 'Visitor', 'dist2': 36, 'pos': [256.5, 121, 250.5]}
    facts = {key: [player], 'position': [250.5, 121, 250.5],
             'life_profile': {'relationships': [{'player': 'Visitor'}]}}
    assert rq.nearby_players(facts) == [player]
    options = rq.idle_options(facts)
    assert {'look_player', 'approach_player', 'follow_player'} <= options.keys()
    assert 'seek_player' not in options
    assert rq.idle_state(facts, options)['players'] == 'Player Visitor is 6 blocks away.'
    assert CallSupervisor._default_action('look_player', {'facts': facts}) == (
        '__reflex_look_at', {'pos': player['pos'], 'timeout_s': 5.0})
    assert CallSupervisor._default_action('follow_player', {'facts': facts}) == (
        'follow_entity', {'target': player['id'], 'timeout_s': 60.0})


def test_explicit_empty_nearby_player_sample_does_not_revive_stale_native_players():
    assert rq.nearby_players({'nearby_entities': [], 'entities': [{'type': 'player'}]}) == []
