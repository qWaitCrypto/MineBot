"""Exercise CombatTransactions.engage_entity through the Python tool interface."""

import unittest

from minebot.body.combat import CombatTransactions
from minebot.contract import Action, BodyState, Event, PerceptionResult, Result


TARGET_UUID = "11111111-1111-4111-8111-111111111111"


def no_wait() -> dict[str, object]:
    """A clock the search's waits move on at once."""
    now = [0.0]
    return {"settle": lambda seconds: now.__setitem__(0, now[0] + seconds), "clock": lambda: now[0]}


def state_at(pos):
    return BodyState(
        bot="Bot1",
        pos=(float(pos[0]), float(pos[1]), float(pos[2])),
        yaw=0.0,
        pitch=0.0,
        health=20.0,
        food=20,
        oxygen=300,
        inventory_raw="",
        inventory_hash="",
        effects=None,
        time=0,
        weather="clear",
        dimension="overworld",
        complete=True,
    )


class CreeperFirstBody:
    """Nearest hostile is a creeper, then a zombie; records the radius asked."""
    bot_name = "Bot1"

    def __init__(self):
        self.radii = []

    def perceive(self, scope, params):
        self.radii.append(params.get("radius"))
        entities = [
            {"id": "c", "type": "minecraft:creeper", "name": "Creeper", "pos": [1.0, 64.0, 0.0], "dist2": 1.0,
             "blast": {"swells_within": 3.0, "stops_beyond": 7.0, "power": 3, "hurts_within": 6.0}},
            {"id": TARGET_UUID, "type": "minecraft:zombie", "name": "Zombie", "pos": [3.0, 64.0, 0.0], "dist2": 9.0},
        ]
        return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                data={"count": len(entities), "entities": entities}, uncertainty=[])


class FakeBody:
    bot_name = "Bot1"

    def __init__(self, *, accept=True, terminal_reason=None, terminal_attacks=5):
        self.accept = accept
        self.terminal_reason = terminal_reason
        self.terminal_attacks = terminal_attacks
        self.actions: list[Action] = []
        self.await_timeouts: list[float] = []

    def get_state(self):
        return state_at((0, 64, 0))

    def perceive(self, scope, params):
        entities = [{
            "id": TARGET_UUID,
            "type": "minecraft:zombie",
            "name": name,
            "pos": [1.0, 64.0, 0.0],
            "health": 20.0,
            "dist2": 1.0,
        } for name in ("Ghost", "Runner", "Brute", "X", "Zombie")]
        if scope == "nearbyHostiles":
            entities = entities[:1]
        elif scope != "nearbyEntities":
            raise AssertionError(f"unexpected scope {scope}")
        return PerceptionResult(
            bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
            data={"count": len(entities), "entities": entities}, uncertainty=[],
        )

    def execute(self, action: Action) -> Result:
        self.actions.append(action)
        return Result(
            id=action.id,
            bot="Bot1",
            type="result",
            ok=self.accept,
            accepted=self.accept,
            complete=True,
            data={"action": action.name},
            error=None if self.accept else "rejected",
        )

    def await_action_terminal(self, action_id: str, timeout_s: float = 15.0, **kwargs) -> Event:
        self.await_timeouts.append(timeout_s)
        reason = self.terminal_reason or "killed"
        success = reason == "killed"
        attacks = self.terminal_attacks if success else 0
        return Event(
            seq=1,
            tick=1,
            bot="Bot1",
            name="engageDone",
            data={
                "action_id": action_id,
                "success": success,
                "reason": reason,
                "attacks": attacks,
                "target_id": TARGET_UUID,
                "target_health": 0.0 if success else None,
                "target_initial_health": 20.0,
                "damage_observed": success,
                "persistent_target": True,
                "cooldown_ticks": 10,
                "min_attack_interval_ticks": 10 if success else None,
                "max_attack_interval_ticks": 10 if success else None,
            },
        )


class EngageRuntimeTests(unittest.TestCase):
    def test_ranged_attack_uses_target_gone_for_any_target_without_health(self):
        class CrystalBody(FakeBody):
            observations = 0

            def perceive(self, scope, params):
                if scope != "nearbyEntities":
                    return super().perceive(scope, params)
                self.observations += 1
                entities = [] if self.observations > 1 else [{
                    "id": TARGET_UUID, "type": "minecraft:end_crystal", "name": "End Crystal",
                    "pos": [12.0, 64.0, 0.0], "dist2": 144.0,
                }]
                return PerceptionResult(
                    bot="Bot1", scope=scope, type="perception", ok=True, complete=self.terminal_reason != "partial",
                    data={"entities": entities}, uncertainty=[],
                )

            def await_action_terminal(self, action_id, timeout_s=15.0, **kwargs):
                return Event(seq=1, tick=1, bot="Bot1", name="rangedDone", data={
                    "action_id": action_id, "success": False,
                    "reason": self.terminal_reason if self.terminal_reason != "partial" else "target_persisted",
                    "target_id": TARGET_UUID,
                })

        body = CrystalBody(terminal_reason="target_persisted")
        result = CombatTransactions(body).ranged_attack(TARGET_UUID, timeout_s=5)
        self.assertTrue(result.success)
        self.assertTrue(result.metrics["target_gone"])
        self.assertEqual(result.metrics["target_id"], TARGET_UUID)
        self.assertEqual(body.actions[0].name, "rangedAttack")
        self.assertEqual(body.actions[0].params["max_range"], 64)
        self.assertNotIn("max_blast_damage", body.actions[0].params)
        # Same release destroyed the target and killed the player.
        for reason in ("death", "blast_exceeds_budget", "target_lost", "partial"):
            with self.subTest(reason=reason):
                body = CrystalBody(terminal_reason=reason)
                result = CombatTransactions(body).ranged_attack(TARGET_UUID)
                self.assertFalse(result.success)
                self.assertEqual(result.reason, reason if reason != "partial" else "target_persisted")
                self.assertIs(result.metrics["target_gone"], None if reason == "partial" else True)

    def test_one_blast_estimate_from_the_shot_reaches_the_program_and_supervisor(self):
        from minebot.app.body_program import Result as Step
        from minebot.app.phase1_runtime import _ranged_tool
        from minebot.app.reflex_question import result_sentence
        from minebot.app.runner import _model_tool_payload
        body = FakeBody(terminal_reason="blast_exceeds_budget")
        terminal = body.await_action_terminal

        def blocked(*args, **kw):
            event = terminal(*args, **kw)
            event.data.update(shots=0, blast_damage=6.21, health_available=20, max_blast_damage=4,
                              blocks_broken_in_way=1, clear_shot_from=[8, 62, -1])
            return event

        body.await_action_terminal = blocked
        call = _ranged_tool(CombatTransactions(body))
        result = call.callable({"target": TARGET_UUID, "max_blast_damage": 4})
        self.assertEqual(body.actions[0].params["max_blast_damage"], 4)
        payload = _model_tool_payload("ranged_attack", result.to_payload(), trace_ref="exposed")
        self.assertFalse(payload["success"])
        report = Step.from_payload("ranged_attack", payload).report()
        self.assertEqual(report["failure"]["blast_damage"], 6.21)
        self.assertEqual(report["failure"]["blocks_broken_in_way"], 1)
        self.assertEqual(report["failure"]["clear_shot_from"], [8, 62, -1])
        for event in (result.to_payload(), payload):
            msg = result_sentence("ranged_attack()", event)
            self.assertIn("6.21", msg)
            self.assertIn("[8, 62, -1]", msg)
            self.assertNotIn("blocked", msg.lower())

    def test_blast_budget_may_be_zero_and_is_never_silently_normalised(self):
        for invalid in (-1, float("inf"), float("nan"), True):
            body = FakeBody()
            with self.assertRaises(ValueError):
                CombatTransactions(body).ranged_attack(TARGET_UUID, max_blast_damage=invalid)
            self.assertFalse(body.actions)
        body = FakeBody()
        CombatTransactions(body).ranged_attack(TARGET_UUID, max_blast_damage=0)
        self.assertEqual(body.actions[0].params["max_blast_damage"], 0)

    def test_explicit_entity_read_and_report_keep_blast_cost_even_when_shortened(self):
        from minebot.app.body_capability_tools import nearby_entities_observation_projector
        from minebot.app.projection import entity_report
        fields = {f"extra{n}": "padding" * 16 for n in range(32)}
        entities = [dict(fields, id=str(i), type="end_crystal", pos=[i, 80, 39],
                         blast_damage=cost) for i, cost in enumerate((41.84, 0, .74))]
        sample = nearby_entities_observation_projector("", {"data": {"entities": entities}})["entities"]
        self.assertEqual([e["blast_damage"] for e in entity_report(sample)["entities"]], [41.84, 0, .74])

    def test_native_broken_item_survives_python_result_and_agent_projection(self):
        from minebot.app.runner import _model_tool_payload
        body = FakeBody(terminal_reason="tool_broke")
        terminal = body.await_action_terminal
        def broken(*args, **kwargs):
            event = terminal(*args, **kwargs)
            event.data["broken_item"] = "wooden_sword"
            return event
        body.await_action_terminal = broken
        result = CombatTransactions(body).engage_entity("nearest_hostile", timeout_s=5)
        self.assertEqual(result.metrics["broken_item"], "wooden_sword")
        projected = _model_tool_payload("engage_entity", result.to_payload(), trace_ref="broken")
        self.assertEqual(projected["summary"]["broken_item"], "wooden_sword")

    def test_a_fight_ended_beside_an_unseen_target_says_what_blocks_the_view(self):
        """Long beside a spider with no swing; the stop says why."""
        from minebot.app.reflex_question import result_sentence
        from minebot.app.runner import _model_tool_payload
        body = FakeBody(terminal_reason="no_line_of_sight")
        terminal = body.await_action_terminal
        def unseen(*args, **kwargs):
            event = terminal(*args, **kwargs)
            event.data.update(target_distance=1.26, max_range=2.0,
                              sight_blocked_by={"block": "stone", "pos": [20, 78, -16]})
            return event
        body.await_action_terminal = unseen
        result = CombatTransactions(body).engage_entity("nearest_hostile", timeout_s=5)
        self.assertEqual(result.metrics["sight_blocked_by"]["pos"], [20, 78, -16])
        self.assertIn("[20, 78, -16]", result.next_suggestion)
        expected = ("engage_entity() has ended. It reported failure: no_line_of_sight. The target is 1.26 blocks away; "
                    "the call allowed 2. The stone at [20, 78, -16] is between the Body's eyes and the target.")
        self.assertEqual(result_sentence("engage_entity()", result.to_payload()), expected)
        projected = _model_tool_payload("engage_entity", result.to_payload(), trace_ref="unseen")
        self.assertEqual(result_sentence("engage_entity()", projected), expected)

    def test_missed_strike_reports_the_fractional_gap_even_at_the_deadline(self):
        from minebot.app.body_program import Result as ProgramResult
        from minebot.app.reflex_question import result_sentence
        from minebot.app.runner import _model_tool_payload

        class OutOfReach(FakeBody):
            def await_action_terminal(self, *args, **kwargs):
                end = super().await_action_terminal(*args, **kwargs)
                end.data.update(attacks=0, target_distance=3.14, max_range=3.0)
                return end

        result = CombatTransactions(OutOfReach(terminal_reason="deadline_exceeded")).engage_entity(
            "nearest_hostile", hold_position=True)
        payload = _model_tool_payload("engage_entity", result.to_payload(), trace_ref="slit")
        row = ProgramResult.from_payload("engage_entity", payload).compact()
        self.assertEqual((row["target_distance"], row["max_range"], row["short_by"]), (3.14, 3, 0.14))
        self.assertIn("3.14 blocks", result_sentence("engage_entity()", payload))

    def test_a_fight_whose_walk_ended_short_says_how_far_the_target_is(self):
        from minebot.app.reflex_question import result_sentence
        body = FakeBody(terminal_reason="target_out_of_reach")
        terminal = body.await_action_terminal
        def short(*args, **kwargs):
            event = terminal(*args, **kwargs)
            event.data.update(target_distance=5.4, max_range=2.0)
            return event
        body.await_action_terminal = short
        result = CombatTransactions(body).engage_entity("nearest_hostile", timeout_s=5)
        self.assertEqual(result_sentence("engage_entity()", result.to_payload()),
                         "engage_entity() has ended. It reported failure: target_out_of_reach. "
                         "The target is 5.4 blocks away; the call allowed 2.")

    def test_reaching_the_target_breaks_no_block_unless_the_call_allows_it(self):
        from minebot.app.phase1_runtime import _engage_tool
        body = FakeBody(terminal_reason="killed", terminal_attacks=5)
        CombatTransactions(body).engage_entity("nearest_hostile", timeout_s=5)
        self.assertIs(body.actions[0].params["allow_break"], False)
        self.assertIs(body.actions[0].params["allow_place"], False)
        for params, expected in (({"target": "nearest_hostile"}, False),
                                 ({"target": "nearest_hostile", "allow_break": True}, True)):
            body = FakeBody(terminal_reason="killed", terminal_attacks=5)
            tool = _engage_tool(CombatTransactions(body))
            self.assertIn("allow_break", tool.input_schema["properties"])
            tool.callable(params)
            self.assertIs(body.actions[0].params["allow_break"], expected)
            self.assertIs(body.actions[0].params["allow_place"], False)
        body = FakeBody(terminal_reason="killed", terminal_attacks=5)
        tool = _engage_tool(CombatTransactions(body))
        self.assertFalse(tool.input_schema["properties"]["allow_place"]["default"])
        tool.callable({"target": "nearest_hostile", "allow_place": True})
        self.assertIs(body.actions[0].params["allow_place"], True)
        self.assertIs(body.actions[0].params["allow_break"], False)

    def test_a_walled_off_target_says_how_many_blocks_stand_between(self):
        from minebot.app.reflex_question import result_sentence
        body = FakeBody(terminal_reason="not_reachable_without_breaking")
        terminal = body.await_action_terminal
        def walled(*args, **kwargs):
            event = terminal(*args, **kwargs)
            event.data.update(target_distance=1.4, max_range=3.0, blocks_to_break=1, allow_break=False)
            return event
        body.await_action_terminal = walled
        result = CombatTransactions(body).engage_entity("nearest_hostile", timeout_s=5)
        self.assertFalse(result.success)
        self.assertEqual(result.metrics["blocks_to_break"], 1)
        self.assertIn("check_walk=True", result.next_suggestion)
        self.assertEqual(result_sentence("engage_entity()", result.to_payload()),
                         "engage_entity() has ended. It reported failure: not_reachable_without_breaking. "
                         "The target is 1.4 blocks away; the call allowed 3. "
                         "No way reaches it without breaking 1 blocks; the call did not allow breaking.")

    def test_engage_entity_killed(self):
        body = FakeBody(terminal_reason="killed", terminal_attacks=5)
        runtime = CombatTransactions(body)

        result = runtime.engage_entity("nearest_hostile", attack_range=2.0, timeout_s=5.0)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "killed")
        self.assertEqual(len(body.actions), 1)
        self.assertEqual(body.actions[0].name, "engageEntity")
        self.assertEqual(body.actions[0].params["target_uuid"], TARGET_UUID)
        self.assertEqual(body.actions[0].params["attack_range"], 2.0)
        self.assertEqual(body.actions[0].params["disengage_health"], 0.0)

    def test_registered_tool_keeps_an_explicit_zero_disengage_health(self):
        from minebot.app.phase1_runtime import _engage_tool
        for params, expected in (({"target": "nearest_hostile", "disengage_health": 0}, 0.0),
                                 ({"target": "nearest_hostile"}, 0.0)):
            body = FakeBody(terminal_reason="killed", terminal_attacks=5)
            _engage_tool(CombatTransactions(body)).callable(params)
            self.assertEqual(body.actions[0].params["disengage_health"], expected)

    def test_pointing_out_an_individual_preserves_first_target_before_sweeping(self):
        for spec, near, focus in [(TARGET_UUID, None, True), ("zombie", (1, 64, 0), True),
                                  ("zombie", None, False), ("nearest_hostile", None, False)]:
            body = FakeBody()
            CombatTransactions(body).engage_entity(spec, near=near)
            self.assertEqual(body.actions[0].params.get("focus_target", False), focus)

    def test_engage_entity_target_lost(self):
        body = FakeBody(terminal_reason="target_lost", terminal_attacks=0)
        result = CombatTransactions(body).engage_entity("Ghost", timeout_s=5.0)
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "target_lost")
        self.assertTrue(result.can_retry)

    def test_engage_entity_timeout(self):
        body = FakeBody(terminal_reason="timeout", terminal_attacks=2)
        result = CombatTransactions(body).engage_entity("Runner", timeout_s=5.0)
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "timeout")

    def test_engage_entity_disengaged_low_health(self):
        body = FakeBody(terminal_reason="disengaged_low_health", terminal_attacks=1)
        result = CombatTransactions(body).engage_entity("Brute", timeout_s=5.0)
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "disengaged_low_health")
        self.assertTrue(result.can_retry)

    def test_engage_entity_body_rejected(self):
        body = FakeBody(accept=False)
        result = CombatTransactions(body).engage_entity("X", timeout_s=5.0)
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "body_rejected")

    def test_engage_entity_rejects_bad_params(self):
        runtime = CombatTransactions(FakeBody())
        with self.assertRaises(ValueError):
            runtime.engage_entity("", timeout_s=5.0)
        with self.assertRaises(ValueError):
            runtime.engage_entity("X", timeout_s=0)
        with self.assertRaises(ValueError):
            runtime.engage_entity("X", attack_range=1.0, timeout_s=5.0)
        with self.assertRaises(ValueError):
            runtime.engage_entity("X", disengage_health=-1, timeout_s=5.0)

    def test_engage_entity_metrics_carry_target_and_attacks(self):
        body = FakeBody(terminal_reason="killed", terminal_attacks=7)
        result = CombatTransactions(body).engage_entity("Zombie", timeout_s=5.0)
        self.assertEqual(result.metrics["requested_target"], "Zombie")
        self.assertEqual(result.metrics["target_uuid"], TARGET_UUID)
        self.assertEqual(result.metrics["event"], "engageDone")
        self.assertEqual(result.metrics["attacks"], 7)
        self.assertEqual(result.metrics["target_id"], TARGET_UUID)
        self.assertTrue(result.metrics["damage_observed"])
        self.assertEqual(result.metrics["target_initial_health"], 20.0)
        self.assertEqual(result.metrics["action_id"], body.actions[0].id)
        self.assertEqual(result.metrics["min_attack_interval_ticks"], 10)

    def test_a_confirmed_blow_before_losing_reach_reaches_the_program_and_decision(self):
        from minebot.app.body_program import Result as ProgramResult
        from minebot.app.reflex_question import result_sentence
        from minebot.app.runner import _model_tool_payload
        from minebot.brain.progress import combat_progress_evidence

        class Behind(FakeBody):
            def await_action_terminal(self, *args, **kwargs):
                end = super().await_action_terminal(*args, **kwargs)
                end.data.update(attacks=2, target_health=13.0, target_distance=6.36, max_range=3.0,
                                target_across=6.52, target_rise=-2.0, damage_observed=True)
                return end

        result = CombatTransactions(Behind(terminal_reason="target_out_of_reach")).engage_entity("Zombie")
        self.assertFalse(result.success)
        raw = result.to_payload()
        self.assertEqual(combat_progress_evidence(raw), ("observed_target_damage",))
        payload = _model_tool_payload("engage_entity", raw, trace_ref="hit-outside")
        step = ProgramResult.from_payload("engage_entity", payload)
        self.assertEqual((step.ok, step.reason), (False, "target_out_of_reach"))
        self.assertEqual((step.got["target_across"], step.got["target_rise"]), (6.52, -2.0))
        for words in (step.got["deciding_fact"], result_sentence("engage_entity()", raw),
                      result_sentence("engage_entity()", payload)):
            self.assertIn("20 to 13", words)
            self.assertIn("6.52", words)
            self.assertIn("2 blocks below", words)

    def test_engage_entity_awaits_engage_done_terminal(self):
        body = FakeBody(terminal_reason="killed")
        CombatTransactions(body).engage_entity("X", timeout_s=5.0)
        self.assertEqual(body.await_timeouts, [10.0])  # timeout_s + 5.0

    def test_engage_entity_does_not_invalidate_outer_generation_when_shared(self):
        from minebot.brain.progress import ProgressAuthority

        progress = ProgressAuthority()
        outer_generation = progress.next_generation()
        body = FakeBody(terminal_reason="killed")

        result = CombatTransactions(body, progress=progress).engage_entity("nearest_hostile", timeout_s=5.0)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "killed")
        self.assertTrue(progress.generation_current(outer_generation))

    def test_engage_entity_returns_preempted_when_generation_stale(self):
        from minebot.brain.progress import ProgressAuthority

        progress = ProgressAuthority()

        class PreemptingBody(FakeBody):
            def await_action_terminal(self, action_id: str, timeout_s: float = 15.0, **kwargs) -> Event:
                progress.invalidate_generation("test_preempt")
                return super().await_action_terminal(action_id, timeout_s=timeout_s, **kwargs)

        result = CombatTransactions(PreemptingBody(terminal_reason="killed"), progress=progress).engage_entity(
            "nearest_hostile", timeout_s=5.0
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "preempted")
        self.assertEqual(result.metrics["attacks"], 5)
        self.assertTrue(result.metrics["damage_observed"])
        self.assertEqual(result.metrics["target_health"], 0.0)
        self.assertEqual(result.metrics["terminal_reason"], "killed")

    def test_melee_position_belongs_to_this_terminal_even_after_a_handoff(self):
        from minebot.app.body_encounter import EncounterController
        from minebot.brain.progress import ProgressAuthority

        for preempted in (False, True):
            progress = ProgressAuthority()

            class MovingBody(FakeBody):
                def await_action_terminal(self, action_id, **kwargs):
                    event = super().await_action_terminal(action_id, **kwargs)
                    event.data.update(position=[-3.7, 65, 2.2], shots_sent_back=1, target_distance=3.14, max_range=3.0)
                    if preempted:
                        progress.invalidate_generation("new_owner")
                    return event

            result = CombatTransactions(MovingBody(terminal_reason="target_lost"), progress=progress).engage_entity(
                "nearest_hostile", timeout_s=5.0)
            self.assertEqual(result.metrics["pos"], [0, 64, 0])
            self.assertEqual(result.metrics["position"], [-3.7, 65, 2.2])
            self.assertEqual(result.metrics["shots_sent_back"], 1)
            self.assertEqual(result.metrics["short_by"], 0.14)
            ctrl = EncounterController()
            owner = ctrl.start({}, mode="fight")
            ctrl.action_result(result.to_payload(), tool="engage_entity")
            words = owner.last_melee({TARGET_UUID: "H1"})
            self.assertIn("at 3.14 blocks (reach 3)", words)
            self.assertIn("Body then at [-4, 65, 2]", words)
            self.assertNotIn("[0, 64, 0]", words)
            owner.melee_results.clear()
            owner.note_melee(TARGET_UUID, "lost", {"pos": [0, 64, 0], "attacks": 0})
            words = owner.last_melee({TARGET_UUID: "H1"})
            self.assertIn("Body started at [0, 64, 0]", words)
            self.assertNotIn("Body then at", words)

    def test_ranged_release_before_handoff_survives_without_claiming_a_hit(self):
        from minebot.brain.progress import ProgressAuthority
        from minebot.app.body_loop import first_effect

        for same, target in [(True, TARGET_UUID), (False, TARGET_UUID), (True, "different")]:
            progress = ProgressAuthority()

            class PreemptingBody(FakeBody):
                def await_action_terminal(self, action_id, **kwargs):
                    progress.invalidate_generation("new_owner")
                    return Event(seq=1, tick=1, bot="Bot1", name="rangedDone", data={
                        "action_id": action_id, "success": True, "stopped_reason": "arrow_released",
                        "target_id": target, "shots": 1, "last_shot": {
                            "shot_id": action_id if same else "previous", "target_id": target,
                            "outcome": "in_flight" if same else "hit",
                        }, "inventory": {"arrow": 22},
                    })

            body = PreemptingBody()
            result = CombatTransactions(body, progress=progress).ranged_attack(TARGET_UUID)
            self.assertFalse(result.success)
            self.assertEqual(result.reason, "preempted")
            self.assertNotIn("inventory", result.metrics)
            self.assertNotIn("target_gone", result.metrics)
            if target != TARGET_UUID:
                self.assertNotIn("shots", result.metrics)
                continue
            self.assertEqual(result.metrics["shots"], 1)
            self.assertEqual(result.metrics["terminal_reason"], "arrow_released")
            self.assertEqual("last_shot" in result.metrics, same)
            self.assertEqual(first_effect({}, {}, result.to_payload()), "unproven")


class FarHostileBody:
    """One pillager 16.4 blocks off; a read keeps only what lies within the radius asked."""
    bot_name = "Bot1"

    def get_state(self):
        return state_at((0, 64, 0))

    def perceive(self, scope, params):
        radius = float(params["radius"])
        entities = [e for e in ({"id": TARGET_UUID, "type": "minecraft:pillager", "name": "Pillager",
                                 "pos": [16.4, 64.0, 0.0], "dist2": 16.4 ** 2, "hostile": True},)
                    if e["dist2"] <= radius * radius]
        return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                data={"count": len(entities), "entities": entities}, uncertainty=[])


class NearestHostileOutOfReachTests(unittest.TestCase):
    def test_not_found_names_the_hostile_the_body_holds_past_its_reach(self):
        from minebot.app.reflex_question import result_sentence
        from minebot.app.runner import _model_tool_payload
        result = CombatTransactions(FarHostileBody(), **no_wait()).engage_entity("nearest_hostile", timeout_s=5)
        self.assertEqual(result.reason, "target_not_found")
        self.assertEqual(result.metrics["nearest_hostile"]["id"], TARGET_UUID)
        self.assertEqual(result.metrics["searched"], {"radius": 16, "reads": 1, "seconds": 0})
        self.assertFalse(result.can_retry)
        expected = ("engage_entity() has ended. It reported failure: target_not_found. The tool observed 0 hostiles "
                    "within 16 blocks. The nearest hostile mob, Pillager, is 16.4 blocks away.")
        self.assertEqual(result_sentence("engage_entity()", result.to_payload()), expected)
        projected = _model_tool_payload("engage_entity", result.to_payload(), trace_ref="far")
        self.assertEqual(result_sentence("engage_entity()", projected), expected)



if __name__ == "__main__":
    unittest.main()


class NearTargetTest(unittest.TestCase):
    """The Agent copied a 36-character crystal id wrongly and
    the shot found no target. A target is named by kind and where it was seen."""

    def _body(self):
        class Seen:
            def perceive(self, scope, params=None):
                return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True, data={
                    "entities": [
                        {"id": "11111111-1111-4111-8111-111111111111", "type": "minecraft:end_crystal",
                         "pos": [42.5, 77.0, 0.5], "dist2": 100.0},
                        {"id": "22222222-2222-4222-8222-222222222222", "type": "minecraft:end_crystal",
                         "pos": [-41.5, 98.0, -0.5], "dist2": 4000.0},
                    ]}, uncertainty=[])
        return Seen()

    def test_near_picks_the_one_seen_there_not_the_nearest(self):
        from minebot.body.combat import resolve_entity_target
        resolved = resolve_entity_target(self._body(), "end_crystal", radius=64, near=(-41.0, 97.0, 0.0))
        self.assertEqual(resolved.target_uuid, "22222222-2222-4222-8222-222222222222")
        nearest = resolve_entity_target(self._body(), "end_crystal", radius=64)
        self.assertEqual(nearest.target_uuid, "11111111-1111-4111-8111-111111111111")

    def test_a_creature_that_walked_a_few_blocks_from_where_it_was_seen_is_still_found(self):
        # A cow a few blocks from the named position was "not found".
        from minebot.body.combat import resolve_entity_target
        resolved = resolve_entity_target(self._body(), "end_crystal", radius=64, near=(34.0, 77.0, 0.5))
        self.assertEqual(resolved.target_uuid, "11111111-1111-4111-8111-111111111111")

    def test_nothing_of_the_kind_near_the_named_position_says_where_one_is(self):
        from minebot.body.combat import resolve_entity_target
        result = resolve_entity_target(self._body(), "end_crystal", radius=64, near=(0.0, 70.0, 40.0))
        self.assertEqual(result.reason, "target_not_found")
        self.assertEqual(result.metrics["near"], [0.0, 70.0, 40.0])
        self.assertIn(result.metrics["nearest_of_kind_at"], ([42.5, 77.0, 0.5], [-41.5, 98.0, -0.5]))


def test_nearest_hostile_is_one_at_hand_and_never_a_creeper():
    # An Agent rule sent the Body at low health after a distant spider.
    from minebot.body.combat import NEAREST_HOSTILE_RADIUS, resolve_entity_target
    body = CreeperFirstBody()
    resolved = resolve_entity_target(body, "nearest_hostile", radius=64)
    assert resolved.target_uuid == TARGET_UUID
    assert body.radii == [NEAREST_HOSTILE_RADIUS]



class WithinTests(unittest.TestCase):
    """A call "the skeleton within 4 blocks is dead" walked the Body at low health
    toward a skeleton far off; within ends such a call before a step is taken."""

    class SkeletonsBody(FakeBody):
        def perceive(self, scope, params):
            entities = [
                {"id": "22222222-2222-4222-8222-222222222222", "type": "minecraft:skeleton", "name": "Skeleton",
                 "pos": [18.0, 64.0, 0.0], "dist2": 324.0},
                {"id": TARGET_UUID, "type": "minecraft:skeleton", "name": "Skeleton",
                 "pos": [3.0, 64.0, 0.0], "dist2": 9.0},
            ][: self.shown]
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                    data={"count": len(entities), "entities": entities}, uncertainty=[])

    def test_none_within_says_how_far_the_nearest_is_after_its_search(self):
        from minebot.app.reflex_question import result_sentence
        from minebot.app.runner import _model_tool_payload
        body = self.SkeletonsBody()
        body.shown = 1
        result = CombatTransactions(body, **no_wait()).engage_entity("skeleton", within=4, timeout_s=5)
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "none_within")
        self.assertEqual(body.actions, [])
        expected = ("engage_entity() has ended. It reported failure: none_within. "
                    "The target is 18 blocks away; the call allowed 4.")
        self.assertEqual(result_sentence("engage_entity()", result.to_payload()), expected)
        projected = _model_tool_payload("engage_entity", result.to_payload(), trace_ref="far")
        self.assertEqual(projected["summary"]["target_distance"], 18.0)
        self.assertEqual(projected["summary"]["max_range"], 4)

    def test_within_picks_the_one_inside(self):
        body = self.SkeletonsBody()
        body.shown = 2
        CombatTransactions(body).engage_entity("skeleton", within=4, timeout_s=5)
        self.assertEqual(body.actions[0].params["target_uuid"], TARGET_UUID)

    def test_the_tool_takes_within(self):
        from minebot.app.phase1_runtime import _engage_tool
        tool = _engage_tool(CombatTransactions(self.SkeletonsBody()))
        self.assertIn("within", tool.input_schema["properties"])
        self.assertIn("within", tool.description)
        self.assertIn("initial", tool.description)
        self.assertNotIn("stops early only", tool.description)



def test_explicit_single_target_flag_reaches_the_body():
    from minebot.app.phase1_runtime import _engage_tool

    body = FakeBody(terminal_reason="killed", terminal_attacks=5)
    _engage_tool(CombatTransactions(body)).callable({"target": "nearest_hostile", "sweep": False})
    assert body.actions[0].params["sweep"] is False


def test_holding_position_prevents_approach_and_follow_up_pickup():
    from unittest.mock import Mock

    from minebot.app.phase1_runtime import _engage_tool

    body = FakeBody(terminal_reason="killed", terminal_attacks=5)
    pickup = Mock()
    result = _engage_tool(CombatTransactions(body, pickup=pickup)).callable({
        "target": "nearest_hostile", "hold_position": True, "sweep": True,
        "pick_up_drops": True, "allow_break": True, "allow_place": True})
    assert result.success and len(body.actions) == 1 and not pickup.mock_calls
    args = body.actions[0].params
    assert args["hold_position"] and args["focus_target"]
    assert not (args["sweep"] or args["allow_break"] or args["allow_place"])


def test_cell_adjustment_and_fixed_stand_keep_the_target_and_exclude_a_borrowed_walk():
    from unittest.mock import Mock
    from minebot.app.body_constraints import moves
    from minebot.app.phase1_runtime import _engage_tool
    from minebot.game.real_client_body import WALK_FROM, _wire_action_for

    for fixed in (False, True):
        body = FakeBody(terminal_reason="killed", terminal_attacks=1)
        pickup = Mock()
        params = {"target": "nearest_hostile", "stay_in_cell": True, "hold_position": fixed,
                  "sweep": True, "pick_up_drops": True, "allow_break": True, "allow_place": True}
        result = _engage_tool(CombatTransactions(body, pickup=pickup)).callable(params)
        assert result.success and len(body.actions) == 1 and not pickup.mock_calls
        assert moves("engage_entity", params, None) is (not fixed)
        token = WALK_FROM.set("earlier-walk")
        try:
            args = _wire_action_for(body.actions[0])["params"]
        finally:
            WALK_FROM.reset(token)
        assert args["focus_target"] and "walk_from" not in args
        assert not (args["sweep"] or args["allow_break"] or args["allow_place"])
        assert bool(args.get("hold_position")) is fixed
        assert bool(args.get("stay_in_cell")) is (not fixed)


def test_no_route_reports_last_target_and_a_local_walk_check():
    body = FakeBody(terminal_reason="no_route_found")
    terminal = body.await_action_terminal

    def blocked(*args, **kwargs):
        event = terminal(*args, **kwargs)
        event.data["target_last_pos"] = [4, 70, 1]
        return event

    body.await_action_terminal = blocked
    result = CombatTransactions(body).engage_entity("nearest_hostile", timeout_s=5)
    assert not result.success and result.reason == "no_route_found"
    assert "[4, 70, 1]" in result.next_suggestion and "check_walk=True" in result.next_suggestion


def test_bounded_type_prefers_visible_hitbox_in_reach_without_overriding_identity_or_scope():
    visible = "22222222-2222-4222-8222-222222222222"

    extra = {}

    class Pair(FakeBody):
        def perceive(self, scope, params):
            rows = [dict(id=TARGET_UUID, type="zombie", pos=[1,64,0], in_sight=False, dist2=1, nearest_dist=.7),
                    dict(id=visible, type="zombie", pos=[3,64,0], in_sight=True, dist2=9, nearest_dist=2.7)]
            rows[1].update(extra)
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                    data={"entities": rows}, uncertainty=[])

    def chosen(target="zombie", **params):
        body = Pair()
        CombatTransactions(body).engage_entity(target, **params)
        return body.actions[0].params["target_uuid"]

    assert chosen(hold_position=True) == chosen(stay_in_cell=True) == visible
    assert chosen() == TARGET_UUID
    assert chosen(TARGET_UUID, stay_in_cell=True) == TARGET_UUID
    assert chosen(hold_position=True, within=2) == TARGET_UUID
    assert chosen(hold_position=True, attack_range=2) == TARGET_UUID
    assert chosen(hold_position=True, near=(1,64,0)) == TARGET_UUID
    extra.update(in_sight=False, melee_visible=True)
    assert chosen(stay_in_cell=True) == visible
