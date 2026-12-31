"""The kind-branch ratchet: program code may not gain places that branch on a named mob or hazard."""
import json
from textwrap import dedent

from tools.levers import special_cases as sc


def sites(source, language="python"):
    return dict(sc.count_source(dedent(source), language)[0])


def mentions(source, language="python"):
    return dict(sc.count_source(dedent(source), language)[1])


def test_python_branch_on_a_kind_counts_and_comments_docstrings_prose_do_not():
    source = '''
        def f(mob):
            """A creeper blows up near a zombie."""
            # if mob == "skeleton": handled elsewhere
            if mob.type == "creeper":
                return "the creeper is swelling"
            label = "zombie"
            return {"spider": 1}
    '''
    assert sites(source) == {"creeper": 1}
    assert mentions(source) == {"creeper": 1, "zombie": 1, "spider": 1}


def test_set_tests_and_ternaries_count_but_a_loop_over_kinds_does_not():
    assert sites('ok = kind in ("zombie", "skeleton")\n') == {"zombie": 1, "skeleton": 1}
    assert sites('pick = 1 if mob == "ghast" else 2\n') == {"ghast": 1}
    assert sites('for kind in ("zombie", "skeleton"):\n    pass\n') == {}


def test_a_condition_continued_over_lines_counts_each_line_naming_a_kind():
    source = '''
        if (health < 4
                and block == "lava"
                and not shielded):
            flee()
        else:
            wait("lava")
    '''
    assert sites(source) == {"lava": 1}


def test_identifiers_in_any_case_are_one_token_and_task_nouns_are_not_kinds():
    assert sites("if isinstance(mob, EnderDragon) or ENDER_DRAGON or enderDragon: pass\n") == {"ender_dragon": 1}
    assert sites("if bed or portal or obsidian or blaze_rod or lava_bucket or fire_charge: pass\n") == {}
    assert sites("if soul_fire or wither_rose or WitherBoss: pass\n") == {"soul_fire": 1, "wither_rose": 1, "wither": 1}
    assert sites("if AreaEffectCloud and sweet_berry_bush: pass\n") == {"area_effect_cloud": 1, "sweet_berry_bush": 1}


def test_java_branches_comments_and_strings():
    source = '''
        // if (creeper) boom();
        /* if (zombie) { } */
        String note = "if the zombie comes";
        if (e instanceof EnderDragon d
                && e.getType().equals("minecraft:enderman")) {
            run();
        }
        switch (block) {
            case LAVA -> leave();
            default -> {}
        }
        int r = near ? KITE_CREEPER : 0;
        Mob m = new Zombie();
    '''
    assert sites(source, "java") == {"ender_dragon": 1, "enderman": 1, "lava": 1, "creeper": 1}
    assert mentions(source, "java")["zombie"] == 1


def test_scan_reads_program_code_only(tmp_path):
    body = tmp_path / sc.JAVA_ROOT / "dev"
    body.mkdir(parents=True)
    (body / "Body.java").write_text("class B { void f() { if (x instanceof Creeper) {} } }\n")
    app = tmp_path / "minebot" / "app"
    app.mkdir(parents=True)
    (app / "a.py").write_text('if kind == "lava":\n    pass\n')
    catalog = tmp_path / "minebot" / "skills" / "catalog" / "x"
    catalog.mkdir(parents=True)
    (catalog / "tool.py").write_text('if kind == "lava":\n    pass\n')
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "t.py").write_text('if kind == "lava":\n    pass\n')
    found, _ = sc.scan(tmp_path)
    assert found == {f"{sc.JAVA_ROOT}/dev/Body.java": {"creeper": 1}, "minebot/app/a.py": {"lava": 1}}


def test_exempt_files_are_not_counted(tmp_path, monkeypatch):
    app = tmp_path / "minebot"
    app.mkdir()
    (app / "hazards.py").write_text('if kind == "lava":\n    pass\n')
    monkeypatch.setattr(sc, "EXEMPT_FILES", frozenset({"minebot/hazards.py"}))
    assert sc.scan(tmp_path)[0] == {}


def test_ratchet_flags_a_rise_and_a_new_file_and_update_only_lowers(tmp_path):
    baseline = {"a.py": {"lava": 2}, "b.py": {"fire": 3}}
    assert sc.above_baseline({"a.py": {"lava": 2}, "b.py": {"fire": 2}}, baseline) == []
    rose = sc.above_baseline({"a.py": {"lava": 3}, "c.py": {"zombie": 1}}, baseline)
    assert [line.split(":")[0] for line in rose] == ["a.py", "c.py"]
    now = {"a.py": {"lava": 3}, "b.py": {"fire": 1}, "c.py": {"zombie": 1}}
    assert sc.lowered(now, baseline) == {"a.py": {"lava": 2}, "b.py": {"fire": 1}}

    root = tmp_path / "root"
    (root / "minebot").mkdir(parents=True)
    source = root / "minebot" / "m.py"
    path = tmp_path / "baseline.json"
    source.write_text('if k == "lava" or k == "fire":\n    pass\nif k == "cactus":\n    pass\n')
    assert sc.main(["--root", str(root), "--baseline", str(path), "--update", "--allow-raise"]) == 0
    assert json.loads(path.read_text())["sites"] == {"minebot/m.py": {"cactus": 1, "fire": 1, "lava": 1}}
    source.write_text('if k == "lava" or k == "fire":\n    pass\nif k == "cactus":\n    pass\nif k == "ghast":\n    pass\n')
    assert sc.main(["--root", str(root), "--baseline", str(path)]) == 1
    assert sc.main(["--root", str(root), "--baseline", str(path), "--update"]) == 0
    assert json.loads(path.read_text())["sites"]["minebot/m.py"] == {"cactus": 1, "fire": 1, "lava": 1}
    source.write_text('if k == "lava":\n    pass\n')
    assert sc.main(["--root", str(root), "--baseline", str(path), "--update"]) == 0
    assert json.loads(path.read_text())["sites"] == {"minebot/m.py": {"lava": 1}}


def test_program_code_has_no_more_kind_branches_than_the_baseline():
    current, mentioned = sc.scan()
    baseline = sc.load_baseline()
    print("\n" + sc.format_report(current, mentioned, baseline))
    rose = sc.above_baseline(current, baseline.get("sites", {}))
    assert not rose, (
        "Program code gained places that branch on a named mob or hazard kind. Name the general "
        "capability instead (a hazard table row, a rate, a fact), or lower the count elsewhere in the "
        "same file.\n" + "\n".join(rose)
    )
