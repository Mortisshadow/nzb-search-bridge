"""Focused stdlib tests for media normalization and Newznab search planning."""

import unittest

from nzb_search.search import Media, Release, merge_releases, parse_media, plan_queries


class ParseMediaTests(unittest.TestCase):
    def test_normalizes_aliases_and_is_hashable(self):
        media = parse_media({
            "id": "  tt123  ", "kind": "movie", "titles": ["Film", "Film", " Film (Alt) "],
            "year": "2020", "imdbId": "tt123",
        })
        self.assertEqual(media.titles, ("Film", "Film (Alt)"))
        self.assertEqual(media.year, 2020)
        self.assertEqual(media.imdbId, "tt123")
        self.assertEqual(len({media}), 1)

    def test_rejects_bad_shape_and_inconsistent_episode(self):
        with self.assertRaises(ValueError):
            parse_media([])
        with self.assertRaises(ValueError):
            parse_media({"id": "1", "kind": "show", "titles": ["Name"]})
        with self.assertRaises(ValueError):
            parse_media({"id": "1", "kind": "series", "titles": ["Name"], "episode": 2})


class PlanQueriesTests(unittest.TestCase):
    def test_episode_and_pack_queries_are_adjacent_for_structured_and_text_search(self):
        media = parse_media({
            "id": "tvdb:42:2:7", "kind": "series", "titles": ["Example Show"],
            "tvdbId": 42, "tvdbSeason": 2, "tvdbEpisode": 7,
        })
        queries = plan_queries(media)
        self.assertEqual(queries[0]["tvdbid"], "42")
        self.assertEqual((queries[0]["season"], queries[0]["ep"]), ("2", "7"))
        self.assertEqual((queries[1]["season"], "ep" in queries[1]), ("2", False))
        self.assertEqual(queries[2]["q"], "Example Show S02E07")
        self.assertEqual(queries[3]["q"], "Example Show S02")

    def test_movie_and_anime_query_variants(self):
        movie = parse_media({"id": "imdb:tt9", "kind": "movie", "titles": ["Example"], "year": 2021})
        self.assertTrue(any(q.get("t") == "movie" and q.get("imdbid") == "9" for q in plan_queries(movie)))
        self.assertTrue(any(q.get("q") == "Example 2021" for q in plan_queries(movie)))
        anime = parse_media({
            "id": "x", "kind": "series", "titles": ["Show"], "season": 1,
            "episode": 3, "anime": True, "absoluteEpisode": 15,
        })
        self.assertTrue(any(q.get("q") == "Show 15" for q in plan_queries(anime)))


class MergeReleasesTests(unittest.TestCase):
    def setUp(self):
        self.media = parse_media({
            "id": "x", "kind": "series", "titles": ["Example Show"],
            "season": 2, "episode": 7,
        })

    def release(self, **overrides):
        args = dict(
            indexer_id=1, indexer="one", guid="guid-1", download_url="https://one/nzb",
            title="Example.Show.S02E07.1080p.WEB-DL", size=1000,
        )
        args.update(overrides)
        return Release(**args)

    def test_keeps_applicable_pack_and_dedupes_representations(self):
        exact = self.release()
        copied = self.release(indexer_id=2, indexer="two", guid="other-guid", download_url="https://two/nzb")
        alternate = self.release(guid="alt-guid", download_url="https://one/alt", title="Example.Show.S02E07.2160p.WEB-DL", size=2000)
        pack = self.release(guid="pack", download_url="https://one/pack", title="Example.Show.S02.COMPLETE", size=5000)
        unrelated = self.release(guid="wrong", title="Example.Show.S03E01.1080p", download_url="https://one/wrong")
        merged = merge_releases(self.media, [[pack, unrelated], [copied, alternate, exact]])
        self.assertEqual({r.guid for r in merged}, {"guid-1", "alt-guid", "pack"})
        self.assertNotIn(unrelated, merged)

    def test_same_indexer_guid_is_removed_but_different_cut_survives(self):
        one = self.release()
        duplicate = self.release(indexer_id=1, indexer="one", guid="guid-1", download_url="https://one/copy")
        different = self.release(guid="director", title="Example.Show.S02E07.Directors.Cut", size=3000, download_url="https://one/director")
        merged = merge_releases(self.media, [[one, duplicate, different]])
        self.assertEqual(len(merged), 2)


if __name__ == "__main__":
    unittest.main()
