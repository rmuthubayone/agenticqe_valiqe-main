"""NEW-205: a clashing name is resolved with a word or a time, never a counter."""
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent" / "src"))
sys.path.insert(0, str(ROOT / "agent" / "intelligence"))

import name_words  # noqa: E402
from crawl_store import History  # noqa: E402


class WordNames(unittest.TestCase):
    def test_each_clash_adds_a_word_and_no_digit(self):
        taken = {"Orders"}
        seen = []
        for _ in range(4):
            name = name_words.with_word("Orders", taken.__contains__, lead=("imported",))
            taken.add(name)
            seen.append(name)
        self.assertEqual(seen[0], "Orders imported")
        self.assertEqual(len(set(seen)), 4)
        self.assertFalse(any(re.search(r"\d", n) for n in seen), seen)

    def test_free_name_is_kept_and_the_limit_holds(self):
        self.assertEqual(name_words.with_word("Orders", lambda c: False), "Orders")
        name = name_words.with_word("x" * 40, lambda c: c == "x" * 40, sep="-", limit=40)
        self.assertLessEqual(len(name), 40)

    def test_words_used_up_fall_back_on_the_time(self):
        name = name_words.with_word("a", lambda c: not re.search(r"\d", c), sep="-")
        self.assertRegex(name, r"\d{17}")


class LimitHoldsAfterTheWordsRunOut(unittest.TestCase):
    """NEW-228: every result fits its limit, also for the 12th and 30th clash on a long base."""

    def clashes(self, base, count, limit, sep="-", lead=()):
        taken, made = {base}, []
        for _ in range(count):
            name = name_words.with_word(base, taken.__contains__, sep=sep, lead=lead, limit=limit)
            self.assertNotIn(name, taken)
            taken.add(name)
            made.append(name)
        return made

    def test_project_id_clashes_fit_forty_and_stay_valid(self):
        valid = re.compile(r"[a-z0-9][a-z0-9_-]{1,39}")
        for lead in ((), (name_words.IMPORTED,)):
            made = self.clashes("a" * 40, 30, 40, lead=lead)
            self.assertTrue(all(valid.fullmatch(n) for n in made), [n for n in made if not valid.fullmatch(n)])
            self.assertEqual(len(set(made)), 30)

    def test_project_name_clashes_fit_sixty(self):
        made = self.clashes("Quarterly settlement and reconciliation of overnight orders", 30, 60, sep=" ",
                            lead=(name_words.IMPORTED,))
        self.assertTrue(all(len(n) <= 60 for n in made), [len(n) for n in made])

    def test_the_head_is_never_empty_and_digits_come_only_as_a_time(self):
        made = self.clashes("b" * 40, 15, 40)
        self.assertTrue(all(n[0].isalnum() for n in made), made)
        for n in made[:5]:
            self.assertFalse(re.search(r"\d", n), n)

    def test_group_and_role_id_clashes_get_word_names(self):
        import tempfile as tf
        from types import SimpleNamespace
        from qeip.groups import Groups
        from qeip.projects import Projects
        from qeip.roles import Roles
        from qeip.store import Store
        with tf.TemporaryDirectory() as tmp:
            data = Path(tmp)
            store = Store(data / "access.sqlite")
            paths = SimpleNamespace(data=data)
            roles, projects = Roles(paths, store), Projects(paths, store)
            groups = Groups(paths, store, roles, projects)
            gids = [groups.create("ops" + "-" * k + "team")["id"] for k in range(1, 14)]
            rids = [roles.create("ops" + "-" * k + "team", "", ["asb.view"])["id"] for k in range(1, 14)]
            self.assertEqual(len(set(gids)), 13)
            self.assertEqual(len(set(rids)), 13)
            self.assertEqual(gids[0], "ops_team")
            self.assertTrue(gids[1].startswith("ops_team_"), gids[1])
            self.assertFalse(any(re.search(r"\d", g) for g in gids[:8]), gids)
            self.assertFalse(any(re.search(r"\d", r) for r in rids[:8]), rids)
            store.close()

    def test_a_project_import_with_a_forty_character_id_clashing_many_times_is_valid(self):
        import tempfile as tf
        from types import SimpleNamespace
        from qeip.projects import ID, Projects
        from qeip.store import Store
        with tf.TemporaryDirectory() as tmp:
            data = Path(tmp)
            store = Store(data / "access.sqlite")
            projects = Projects(SimpleNamespace(data=data), store)
            base = "c" * 40
            ids = []
            for k in range(30):
                pid, _ = projects.put_imported(base, {"name": "Imported project " + "x" * 40}, own_workspace=False)
                ids.append(pid)
            self.assertTrue(all(ID.fullmatch(i) for i in ids), ids)
            self.assertEqual(len(set(ids)), 30)
            self.assertTrue(all(len(p["name"]) <= 60 for p in projects._all().values()))
            store.close()


class PageVersions(unittest.TestCase):
    def test_versions_in_one_second_are_distinct_in_time_order_without_a_counter(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = History(tmp)
            made = []
            for _ in range(3):
                folder = store.next_version("page", stamp="20261201-101010")
                folder.mkdir(parents=True)
                made.append(folder.name)
            self.assertEqual(len(set(made)), 3)
            self.assertEqual(made, sorted(made))
            self.assertFalse(any(re.search(r"-0\d$", n) for n in made), made)
            (Path(tmp) / "page" / "20261201-101010-02").mkdir()      # an older numbered folder is still listed
            self.assertIn("20261201-101010-02", [p.name for p in store.versions("page")])


if __name__ == "__main__":
    unittest.main()
