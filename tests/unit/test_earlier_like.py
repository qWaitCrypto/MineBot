from minebot.app.life_profile import LifeStore
from minebot.app.runtime_state import RuntimeScope


def store_at(tmp_path):
    return LifeStore(tmp_path, RuntimeScope("127.0.0.1:25569", "world-a", "LikeBot"))


def upsert(store, item):
    rev = store.read()["revision"]
    return store.update_project("upsert", item, expected_revision=rev, reason="t")


def test_a_new_numbered_id_hears_of_the_earlier_ones(tmp_path):
    store = store_at(tmp_path)
    upsert(store, {"id": "dawn-out-1", "intent": "At dawn open the cell and go back to the iron cave."})
    upsert(store, {"id": "wood", "intent": "Cut oak logs near home."})
    like = store.earlier_like("dawn-out-2", "Leave the shelter at sunrise.")
    assert [row["id"] for row in like] == ["dawn-out-1"]
    assert like[0]["where"].startswith("on your ladder now")


def test_shared_words_find_an_item_under_another_name(tmp_path):
    store = store_at(tmp_path)
    upsert(store, {"id": "food", "intent": "Find cows or sheep and kill them for raw beef and mutton."})
    like = store.earlier_like("hunt", "Find cows and sheep for beef and mutton.")
    assert [row["id"] for row in like] == ["food"]
    assert store.earlier_like("mine", "Dig down to diamond level with torches.") == []


def test_an_existing_id_is_not_told_about_itself(tmp_path):
    store = store_at(tmp_path)
    upsert(store, {"id": "dawn-out-1", "intent": "At dawn open the cell."})
    upsert(store, {"id": "dawn-out-2", "intent": "At dawn open the cell."})
    assert store.earlier_like("dawn-out-2", "At dawn open the cell.") == []
