"""The private-judgment ratchet: harm judgments (how close is dangerous, how far is safe) may not gain a new
private copy outside the exposure query and the mechanics table."""
import json
from textwrap import dedent

from tools.levers import private_judgments as pj


def py(source, rel="minebot/x.py"):
    return [(s.cls, s.key.split("::", 2)[2]) for s in pj.scan_python(dedent(source), rel)]


def java(source, rel="x/Body.java"):
    return [(s.cls, s.key.split("::", 2)[2]) for s in pj.scan_java(dedent(source), rel)]


def test_python_constants_named_for_danger_are_class_a_and_other_names_are_not():
    source = '''
        CLOSE_ANY_BLOCKS = 4.0
        FLEE_CAP: float = 24.0
        RETRY_LIMIT = 5
        THREAT_NAMES = ("a", "b")
        SAFE_FLAG = True
        class Config:
            blast_radius = 6
        def f(min_distance=6.0, retries=3, radius=0):
            keep = 0
    '''
    assert py(source) == [("a", "CLOSE_ANY_BLOCKS"), ("a", "FLEE_CAP"), ("a", "Config:blast_radius"),
                          ("a", "f:min_distance")]


def test_python_distance_comparisons_against_numbers_or_constants():
    source = '''
        def g(mob, here):
            if mob["dist"] <= FIGHT_RADIUS:
                pass
            if mob.distance < 3.0 or reach > 2 * DODGE_STEP_REACH:
                pass
            if mob["dist"] < 0 or mob["dist"] < other:
                pass
            if 16 <= max_distance <= 2048:
                pass
            return abs(a - b) < 3
    '''
    found = py(source)
    assert ("b", "g:dist vs FIGHT_RADIUS") in found
    assert ("b", "g:distance vs 3.0") in found
    assert ("b", "g:reach vs 2 * DODGE_STEP_REACH") in found
    assert [c for c in found if "max_distance" in c[1]] == [("b", "g:max_distance vs 16")]
    assert not any("vs 0" in c[1] or "other" in c[1] for c in found)


def test_python_calls_that_carry_a_danger_distance_and_per_mob_tables():
    source = '''
        def h(body):
            body.move_away(min_distance=6)
            body.move_away()
            body.walk(radius=5)
        REACH = {"creeper": 3, "zombie": 2}
        COLOURS = {"creeper": "green"}
        CREEPER_MEMORY_S = 5.0
        LAVA_COST = {"lava": 9}
    '''
    found = py(source)
    assert ("b", "h:call move_away") in found
    assert ("c", "REACH") in found
    assert ("c", "CREEPER_MEMORY_S") in found
    assert not any(name == "COLOURS" or name == "LAVA_COST" for _, name in found)
    assert sum(1 for c in found if c[1] == "h:call move_away") == 1


def test_comments_docstrings_and_prose_strings_are_not_sites():
    source = '''
        def f(dist):
            """A creeper within 3 blocks: dist < 3."""
            # if dist < FIGHT_RADIUS: flee
            message = "dist < 3 means danger"
            return message
    '''
    assert py(source) == []


def test_java_constants_comparisons_calls_and_tables():
    source = '''
        class Body {
            private static final double FIGHT_RADIUS = 10.0;
            private static final int LIMIT = 5;
            static final double KEEP_ROOM = 0.9;
            void tick(Entity mob) {
                if (client.player.distanceTo(mob) > 3.0) return;
                if (strikerAt < DANGER_ROOM || mob.distance <= 0) return;
                if (player.fallDistance > 1.0E-6) return;
                runFrom(client, mob.position(), hissingAt, 7.5);
                level.getEntities(player, player.getBoundingBox().inflate(8.0), t);
                double reach = (7.5 - at) / PACE;
                int n = isCreeper ? 3 : 5;
                switch (kind) { case CREEPER -> 3; default -> 0; }
            }
        }
    '''
    found = java(source)
    assert ("a", "FIGHT_RADIUS") in found and ("a", "KEEP_ROOM") in found
    assert ("a", "LIMIT") not in found
    assert ("b", "tick:distanceTo() vs 3.0") in found
    assert ("b", "tick:strikerAt vs DANGER_ROOM") in found
    assert ("b", "tick:call runFrom") in found
    assert ("b", "tick:inflate 8.0") in found
    assert ("b", "tick:at against 7.5") in found
    assert not any("vs 0" in n or "1.0E-6" in n or "fallDistance" in n for _, n in found)
    assert sum(1 for c, _ in found if c == "c") == 2


def test_java_comments_and_strings_are_not_sites():
    source = '''
        // if (distanceTo(mob) > 3.0) flee();
        /* private static final double FIGHT_RADIUS = 10.0; */
        String s = "distanceTo(mob) > 3.0";
    '''
    assert java(source) == []


def test_homes_are_never_scanned(tmp_path):
    body = tmp_path / pj.JAVA_ROOT / "dev"
    body.mkdir(parents=True)
    line = "class A { static final double BLAST_RADIUS = 3.0; }\n"
    for name in ("Mobs.java", "Hazards.java", "ExposureQuery.java", "Other.java"):
        (body / name).write_text(line)
    app = tmp_path / "minebot" / "app"
    app.mkdir(parents=True)
    (tmp_path / "minebot" / "contract").mkdir(parents=True)
    (tmp_path / "minebot" / "contract" / "exposure.py").write_text("BLAST_RADIUS = 3.0\n")
    (app / "exposure.py").write_text("BLAST_RADIUS = 3.0\n")
    (app / "other.py").write_text("BLAST_RADIUS = 3.0\n")
    catalog = tmp_path / "minebot" / "skills" / "catalog" / "x"
    catalog.mkdir(parents=True)
    (catalog / "tool.py").write_text("BLAST_RADIUS = 3.0\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "t.py").write_text("BLAST_RADIUS = 3.0\n")
    assert sorted(s.path for s in pj.scan(tmp_path)) == ["minebot/app/exposure.py", "minebot/app/other.py", f"{pj.JAVA_ROOT}/dev/Other.java"]


def test_allow_list_parsing_and_harm_split(tmp_path):
    allow = tmp_path / "allow.txt"
    allow.write_text("# comment\n\nminebot/a.py::a::SEARCH_RADIUS | scan radius for a target\n")
    assert pj.load_allow(allow) == {"minebot/a.py::a::SEARCH_RADIUS": "scan radius for a target"}
    sites = pj.scan_python("SEARCH_RADIUS = 8\nBLAST_RADIUS = 3\n", "minebot/a.py")
    assert [s.key for s in pj.harm_sites(sites, pj.load_allow(allow))] == ["minebot/a.py::a::BLAST_RADIUS"]


def test_ratchet_flags_a_new_site_even_when_another_disappeared_and_update_only_lowers(tmp_path):
    root = tmp_path / "root"
    (root / "minebot").mkdir(parents=True)
    source = root / "minebot" / "m.py"
    allow = tmp_path / "allow.txt"
    allow.write_text("")
    path = tmp_path / "baseline.json"
    args = ["--root", str(root), "--baseline", str(path), "--allow", str(allow)]

    source.write_text("BLAST_RADIUS = 3\nFLEE_CAP = 9\n")
    assert pj.main([*args]) == 1                      # no baseline yet: both are new
    assert pj.main([*args, "--update", "--allow-raise"]) == 0
    assert json.loads(path.read_text()) == {"minebot/m.py": ["minebot/m.py::a::BLAST_RADIUS", "minebot/m.py::a::FLEE_CAP"]}
    assert pj.main([*args]) == 0

    source.write_text("BLAST_RADIUS = 3\nDANGER_ROOM = 1\n")   # one gone, one new: the count is equal, the ratchet is not
    assert pj.main([*args]) == 1
    assert pj.main([*args, "--update"]) == 0
    assert json.loads(path.read_text()) == {"minebot/m.py": ["minebot/m.py::a::BLAST_RADIUS"]}
    assert pj.main([*args]) == 1                      # the new one is still new

    source.write_text("BLAST_RADIUS = 3\nBLAST_RADIUS = 4\n")  # a second copy of a key is new too
    assert pj.main([*args]) == 1

    source.write_text("x = 1\n")
    assert pj.main([*args, "--update"]) == 0
    assert json.loads(path.read_text()) == {}


def test_allowing_a_site_removes_it_from_the_count(tmp_path):
    root = tmp_path / "root"
    (root / "minebot").mkdir(parents=True)
    (root / "minebot" / "m.py").write_text("SEARCH_RADIUS = 3\n")
    allow = tmp_path / "allow.txt"
    allow.write_text("minebot/m.py::a::SEARCH_RADIUS | scan radius\n")
    args = ["--root", str(root), "--baseline", str(tmp_path / "b.json"), "--allow", str(allow)]
    assert pj.main(args) == 0


def test_program_code_has_no_harm_judgment_beyond_the_allow_list_and_baseline():
    sites = pj.scan()
    allow = pj.load_allow()
    baseline = pj.load_baseline()
    print("\n" + pj.format_report(sites, allow, baseline))
    fresh = pj.new_sites(pj.harm_sites(sites, allow), baseline)
    assert not fresh, (
        "A new place judges harm (how close is dangerous, how far is safe) outside the exposure query and the "
        "mechanics table. Ask the exposure query or read the mechanics field instead. If it is not a harm "
        "judgment (an interaction reach, a search radius, a timer), list its key in "
        "tools/levers/private_judgments_allow.txt with a reason.\n" + "\n".join(map(repr, fresh))
    )
    harm = len(pj.harm_sites(sites, allow))
    assert harm <= sum(len(v) for v in baseline.values())


def test_every_allow_line_states_a_reason():
    for key, reason in pj.load_allow().items():
        assert reason, key
        assert key.count("::") >= 2, key

def test_indented_call_in_multiline_condition_keeps_the_enclosing_method():
    code = """
    void fight() {
        if (ready &&
                delay(stack.getItem(), ticks)) {
            if (distance < 4.0) stop();
        }
    }
    """
    assert java(code) == [("b", "fight:distance vs 4.0")]
