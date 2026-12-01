import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "searchfix"))
import staleids  # noqa: E402


def row(sid, name, tag=None, typ="items", **kw):
    s = {"Id": sid, "Name": name, "SectionType": typ, **kw}
    if tag:
        s["Query"] = {"TagIds": [tag]}
    return s


TODAY = [row("a2", "My Media", typ="userviews"), row("b2", "Continue Watching", typ="resume"),
         row("c2", "Christmas", "476437", CustomName="Christmas"),
         row("d2", "Wes Anderson", "312690", CustomName="Wes Anderson")]


class Match(unittest.TestCase):
    def test_same_row_new_id(self):
        old = staleids.signature(row("c1", "Christmas", "476437", CustomName="Christmas"))
        self.assertEqual(staleids.match(old, TODAY), "c2")

    def test_renamed_row_matched_by_query(self):
        old = staleids.signature(row("c1", "[INACTIVE] Christmas", "476437", CustomName="[INACTIVE] Christmas"))
        self.assertEqual(staleids.match(old, TODAY), "c2")

    def test_builtin_row_matched_by_name(self):
        self.assertEqual(staleids.match(staleids.signature(row("b1", "Continue Watching", typ="resume")), TODAY), "b2")

    def test_row_gone(self):
        old = staleids.signature(row("x1", "Seth Rogen", "999", CustomName="Seth Rogen"))
        self.assertIsNone(staleids.match(old, TODAY))

    def test_ambiguous_is_none(self):
        twins = [row("e1", "Latest", typ="latest"), row("e2", "Latest", typ="latest")]
        self.assertIsNone(staleids.match(staleids.signature(row("e0", "Latest", typ="latest")), twins))


class Memory(unittest.TestCase):
    def test_resolve_survives_restart_and_is_per_user(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ids.json")
            m = staleids.SectionMemory(path)
            m.remember("u1", [row("c1", "Christmas", "476437", CustomName="Christmas")])
            m.maybe_save(force=True)
            m2 = staleids.SectionMemory(path)
            self.assertEqual(m2.resolve("u1", "c1", TODAY), "c2")
            self.assertIsNone(m2.resolve("u2", "c1", TODAY))   # someone else's id
            self.assertIsNone(m2.resolve("u1", "zz", TODAY))   # never seen

    def test_old_entries_pruned(self):
        m = staleids.SectionMemory("", keep_days=1)
        m.remember("u1", [row("c1", "Christmas", "476437")])
        m._d["c1"][2] -= 2 * 86400
        m._dirty = True
        m.maybe_save(force=True)
        self.assertEqual(len(m), 0)


if __name__ == "__main__":
    unittest.main()
