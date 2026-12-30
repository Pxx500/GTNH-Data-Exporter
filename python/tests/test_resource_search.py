import sqlite3
import tempfile
import unittest
from contextlib import closing
from itertools import product
from pathlib import Path
from unittest.mock import patch

from gtnh_data import Dataset
from gtnh_data.resource_search import ResourceSearch, _one_edit
from .artifacts import resource, snapshot


class ResourceSearchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        records = []
        for id, display, registry in (
            ("a-broad", "Iron Plate Dust", "test:broad"),
            ("z-exact", "Iron Plate", "test:iron_plate"),
            ("z-variant", "Iron Plate", "test:iron_plate"),
            ("registry-only", None, "gregtech:metaitem_iron_plate"),
            ("resource:iron-plate", "Unnamed material", "test:other"),
            ("noise", "Iron Dust", "test:dust"),
            ("fluid", "Iron Plasma", "iron_plasma"),
        ):
            row = resource(id, registry_name=registry)
            row["display_name"] = display
            if id == "z-variant":
                row["metadata"] = 4
                row["nbt"] = {"type": "compound", "value": {"mode": {"type": "int", "value": 2}}}
            if id == "fluid":
                row.update(kind="fluid", metadata=None)
            records.append(row)
        self.dataset = Dataset.import_snapshot(snapshot(self.root / "snapshot", resources=records), self.root / "db.sqlite")

    def test_typo_index_matches_exhaustive_one_edit_scan(self):
        words = {"".join(chars) for length in range(3, 7) for chars in product("ab", repeat=length)}
        words.update({"a" * 63, "a" * 64, "a" * 31 + "b" + "a" * 32, "a" * 32 + "b" + "a" * 31})
        search = ResourceSearch()
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute("CREATE VIRTUAL TABLE search USING fts5(text)")
            connection.executemany("INSERT INTO search VALUES(?)", ((word,) for word in words))
            for token in words | {"abc", "cabba", "abacba"}:
                expected = {token} | {word for word in words if _one_edit(token, word)}
                self.assertEqual(search._alternatives(connection, token), expected, token)

    def test_all_shared_typo_candidates_survive_a_numeric_first_query(self):
        rows = [resource(word) for word in ('stone', 'stony', 'stoke', 'store', '123')]
        dataset = Dataset.import_snapshot(snapshot(self.root / "other", resources=rows), self.root / "other.sqlite")
        self.assertEqual(dataset.find_resources(q="123")['total'], 1)
        for q in ('stole', 'stoen', 'stne'):
            result = dataset.find_resources(q=q, include_acquisition=False)
            expected = {'stone', 'stoke', 'store'} if q == 'stole' else {'stone'}
            self.assertEqual({row['id'] for row in result['items']}, expected)

    def test_browse_and_ranked_pages_filter_before_counting_and_pagination(self):
        scope = {'excluded_resource_ids': ['noise'], 'excluded_namespaces': ['gregtech']}
        for q in ('', 'iron'):
            with self.subTest(q=q):
                options = dict(q=q, kind='item', scope=scope, include_acquisition=False)
                result = self.dataset.find_resources(**options)
                self.assertEqual(result['total'], 4)
                self.assertEqual({row['id'] for row in result['items']},
                                 {'a-broad', 'z-exact', 'z-variant', 'resource:iron-plate'})
                page = self.dataset.find_resources(**options, offset=1, limit=2)
                self.assertEqual(page['items'], result['items'][1:3])
                empty = self.dataset.find_resources(**options, offset=4)
                self.assertEqual((empty['items'], empty['total']), ([], 4))
        fluid = self.dataset.find_resources(kind='fluid', scope=scope, include_acquisition=False)
        self.assertEqual([row['id'] for row in fluid['items']], ['fluid'])

    def test_adjacent_pages_reuse_ranked_ids_but_not_mutable_payloads(self):
        search = self.dataset._cache.resources
        with patch.object(search, '_select', wraps=search._select) as select:
            first = self.dataset.find_resources(q='Iron', limit=1, include_acquisition=False)
            first['items'][0]['display_name'] = 'edited'
            second = self.dataset.find_resources(q=' IRON ', offset=1, limit=2)
            both = self.dataset.find_resources(q='iron', limit=3)
            self.assertEqual(second['items'], both['items'][1:])
            self.assertNotEqual(both['items'][0]['display_name'], 'edited')
            self.assertEqual(select.call_count, 1)
            only_fluid = self.dataset.find_resources(q='Iron', kind='fluid')
            self.assertEqual([r['id'] for r in only_fluid['items']], ['fluid'])
            excluded = self.dataset.find_resources(q='Iron', scope={'excluded_resource_ids': ['fluid']})
            self.assertEqual(excluded['total'], first['total'] - 1)
            self.assertEqual(select.call_count, 3)

    def test_window_boundaries_eviction_and_cache_reset(self):
        def page(q='iron', **kwargs):
            return self.dataset.find_resources(q=q, include_acquisition=False, **kwargs)

        reference = page()
        self.dataset._discard_query_cache()
        with patch('gtnh_data.resource_search._WINDOW_SIZE', 3), patch('gtnh_data.resource_search._MAX_WINDOWS', 2):
            first = page(limit=2)
            self.assertEqual(first['items'], reference['items'][:2])
            self.assertEqual(page(offset=2, limit=2)['items'], reference['items'][2:4])
            self.assertEqual(page(offset=1, limit=3)['items'], reference['items'][1:4])
            self.assertEqual(page(offset=reference['total'])['items'], [])
            page('plasma', limit=2)
            page('noise', limit=2)
            self.assertEqual(len(self.dataset._cache.resources._windows), 2)
            self.assertEqual(page(limit=2), first)
        self.dataset._discard_query_cache()
        self.assertEqual(page(), reference)

    def test_indexed_and_catalog_ranks_preserve_the_same_order(self):
        selective = self.dataset.find_resources(q='Iron', include_acquisition=False)
        self.dataset._discard_query_cache()
        with patch('gtnh_data.resource_search._MAX_SELECTIVE_RANKS', 1):
            catalog = self.dataset.find_resources(q='Iron', include_acquisition=False)
        self.assertEqual(selective, catalog)

    def test_profile_edits_change_membership_even_on_a_warm_search(self):
        profile = self.dataset.save_boundary_profile('scope', name='Scope', base_resource_ids=[])
        before = self.dataset.find_resources(q='Iron', profile_id='scope')
        self.dataset.save_boundary_profile('scope', name='Scope', base_resource_ids=[],
            expected_revision=profile['item']['revision'], scope={'excluded_resource_ids': ['z-exact']})
        after = self.dataset.find_resources(q='Iron', profile_id='scope')
        self.assertEqual(after['total'], before['total'] - 1)
        self.assertNotIn('z-exact', [r['id'] for r in after['items']])

    def test_tolerant_autocomplete_preserves_ranked_pagination_and_variants(self):
        expected = {"a-broad", "z-exact", "z-variant", "registry-only", "resource:iron-plate"}
        typo = self.dataset.find_resources(q="iron pltae", limit=8)
        self.assertEqual({item["id"] for item in typo["items"]}, expected)
        exact = self.dataset.find_resources(q="iron plate", limit=8)
        self.assertEqual([item["id"] for item in exact["items"][:2]], ["z-exact", "z-variant"])
        self.assertEqual({item["id"] for item in exact["items"]}, expected)
        reversed_words = self.dataset.find_resources(q="plate iron", limit=8)
        self.assertEqual({item["id"] for item in reversed_words["items"]}, expected)
        partial = self.dataset.find_resources(q="ir pla", kind="item", limit=8)
        self.assertEqual({item["id"] for item in partial["items"]}, expected)
        self.assertEqual(self.dataset.find_resources(q="ir pla", kind="fluid")["items"][0]["id"], "fluid")
        self.assertEqual(exact["total"], len(expected))
        page = self.dataset.find_resources(q="iron plate", offset=1, limit=1)
        self.assertEqual(page["total"], exact["total"])
        self.assertEqual(page["items"], exact["items"][1:2])
        self.assertEqual(self.dataset.find_resources(q="gregtech:metaitem_iron_plate")["items"][0]["id"], "registry-only")
        self.assertEqual(self.dataset.find_resources(q="resource:iron-plate")["items"][0]["id"], "resource:iron-plate")
        self.assertNotEqual(exact["items"][0]["metadata"], exact["items"][1]["metadata"])
        self.assertEqual(self.dataset.find_resources(q="no_such_material")["total"], 0)


if __name__ == "__main__":
    unittest.main()
